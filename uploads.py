"""
File upload helpers: filename/extension validation, streaming request bodies
to disk (never the whole file in memory), housekeeping of the temp directory,
and a streaming multipart/form-data sender for protocols that need one.
"""

import asyncio
import hashlib
import http.client
import logging
import os
import re
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from persistence import DATA_DIR
import plugins.checks as plugin_checks
import state

log = logging.getLogger(__name__)

UPLOAD_DIR = DATA_DIR / "uploads"
CHUNK = 256 * 1024
# The Centauri Carbon resets the connection on a single multipart POST of a few MB
# (8.5 MB, 29.11.2026); 1 MB pieces go through.
CC1_UPLOAD_CHUNK = 1024 * 1024
MAX_NAME_LEN = 100
ALLOWED_EXTENSIONS = {".gcode", ".gco", ".bgcode"}
STALE_AFTER_S = 24 * 3600


class UploadError(Exception):
    """Raised with a human-readable message that is safe to show in the UI."""


def max_upload_bytes() -> int:
    try:
        mb = float(os.getenv("SPOOLER_MAX_UPLOAD_MB", "500"))
    except ValueError:
        mb = 500.0
    return int(max(mb, 1) * 1024 * 1024)


def sanitize_filename(name: str) -> str:
    """Strip any path, control characters and shell-ish punctuation; keep
    letters (incl. æøå), digits, space and ._-()+ . Raises UploadError if
    nothing usable is left or the extension isn't allowed."""
    name = (name or "").replace("\\", "/").split("/")[-1]
    name = "".join(c for c in name if c.isprintable())
    name = re.sub(r"[^\w .\-()+]", "_", name, flags=re.UNICODE).strip(" .")
    if not name:
        raise UploadError("Invalid file name.")
    stem, dot, ext = name.rpartition(".")
    if not dot or f".{ext.lower()}" not in ALLOWED_EXTENSIONS:
        raise UploadError(
            "Unsupported file type. Allowed: " + ", ".join(sorted(ALLOWED_EXTENSIONS)) + "."
        )
    if len(name) > MAX_NAME_LEN:
        keep = MAX_NAME_LEN - len(ext) - 1
        name = f"{stem[:keep]}.{ext}"
    return name


def save_stream(rfile, length: int, filename: str, max_bytes: int | None = None) -> Path:
    """Copy exactly `length` bytes from rfile into UPLOAD_DIR in chunks.
    Returns the saved path. The partial file is removed on any failure."""
    limit = max_bytes if max_bytes is not None else max_upload_bytes()
    if length <= 0:
        raise UploadError("Empty upload.")
    if length > limit:
        raise UploadError(f"File too large (limit {limit // (1024 * 1024)} MB).")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest = UPLOAD_DIR / f"{uuid.uuid4().hex}-{filename}"
    remaining = length
    try:
        with open(dest, "wb") as f:
            while remaining > 0:
                chunk = rfile.read(min(CHUNK, remaining))
                if not chunk:
                    raise UploadError("Upload interrupted.")
                f.write(chunk)
                remaining -= len(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return dest


def remove_stale_uploads(max_age_s: int = STALE_AFTER_S) -> int:
    if not UPLOAD_DIR.is_dir():
        return 0
    cutoff = time.time() - max_age_s
    removed = 0
    for p in UPLOAD_DIR.iterdir():
        try:
            if p.is_file() and p.stat().st_mtime < cutoff:
                p.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def file_md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def forward_timeout(size: int) -> float:
    """Seconds allowed for the printer-side transfer: 60 s base plus 1 s per
    MB (assumes >= 1 MB/s, conservative for Wi-Fi printers)."""
    return 60.0 + size / (1024 * 1024)


def refusal(printer, start_after: bool) -> tuple[int, str] | None:
    """Why a file can't be sent to this printer right now, as (status, message),
    or None when it can. One check for every way a file reaches a printer
    directly: the printer card and a slicer's Moonraker key (#145)."""
    if not printer.supports_upload:
        return 400, printer.upload_unsupported_reason
    if not printer.connected:
        return 409, "Printer is offline"
    if start_after and printer.to_dict().get("state") not in ("idle", "complete", "cancelled"):
        return 409, "Printer is busy; upload without starting the print."
    return None


_active_lock = threading.Lock()
_active: set[str] = set()          # printer ids with an upload in flight


@contextmanager
def reserved(printer_id: str) -> Iterator[bool]:
    """One upload to a printer at a time, whichever way it comes (the printer
    card, a slicer's Moonraker key). Yields False when another is in flight;
    the reservation ends with the block."""
    with _active_lock:
        got = printer_id not in _active
        if got:
            _active.add(printer_id)
    try:
        yield got
    finally:
        if got:
            with _active_lock:
                _active.discard(printer_id)


def send(printer, local_path: Path, name: str, start: bool, owner: str | None, loop, *,
         via: str | None = None, source: str = "upload", job_id: str | None = None,
         print_id: str | None = None, permissions: set[str] | frozenset[str]) -> bool:
    """Upload a file to the printer on the event loop, and start it when
    `start`. A started print is attributed to `owner` (and `via`, the API key's
    name, when one sent it) in the history; a send that does not start
    (refused, failed, timed out or raised) clears that again, so the next print
    on the printer is never taken for this one's."""
    if start:
        reason = plugin_checks.check_print_start_sync(
            loop, printer_id=printer.id, source=source, job_id=job_id,
            print_id=print_id, permissions=permissions)
        if reason is not None:
            raise plugin_checks.PrintStartBlocked(reason)
        # sent directly, not a queue job
        if via is not None:
            printer.set_pending_print(owner=owner, via=via)
        else:
            printer.set_pending_print(owner=owner)
    ok = False
    fut = asyncio.run_coroutine_threadsafe(printer.upload_file(local_path, name, start), loop)
    try:
        ok = bool(fut.result(timeout=forward_timeout(local_path.stat().st_size) + 30))
        if ok and not start:
            # The printer has a new file on it: a print planned there (#313) can no
            # longer count on the plate it was planned for.
            state.publish("file_sent", printer_id=printer.id, data={"filename": name})
        return ok
    except TimeoutError:
        fut.cancel()
        raise
    finally:
        if start and not ok:
            printer.clear_pending_print()


def on_file_uploaded(printer_id: str, local_path: Path, filename: str) -> None:
    """Hook called after the file is safely on disk and before it is sent to
    the printer. Parses the g-code metadata while Spooler can still see the
    file: the planned-filament figure is read back by filename once the print
    starts, and a file forwarded straight to the printer is never looked at
    again. A parse failure must not fail the upload."""
    try:
        import gcode
        gcode.meta_for_file(local_path, filename)
    except Exception as e:
        log.warning(f"[Upload] g-code metadata skipped ({e})")


def post_multipart_file(host: str, port: int, path: str, fields: dict, file_field: str,
                        filename: str, local_path: Path, headers: dict | None = None,
                        timeout: float = 60.0, offset: int = 0,
                        length: int | None = None) -> tuple[int, bytes]:
    """POST multipart/form-data, streaming the file (or `length` bytes of it
    from `offset`) from disk. `fields` are sent before the file part.
    Returns (status, response body)."""
    boundary = uuid.uuid4().hex
    head = b""
    for k, v in fields.items():
        head += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n").encode()
    safe_name = filename.replace('"', "_")
    head += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; "
             f"filename=\"{safe_name}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    size = local_path.stat().st_size - offset if length is None else length
    hdrs = {
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(head) + size + len(tail)),
        **(headers or {}),
    }
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.putrequest("POST", path)
        for k, v in hdrs.items():
            conn.putheader(k, v)
        conn.endheaders()
        conn.send(head)
        with open(local_path, "rb") as f:
            f.seek(offset)
            left = size
            while left > 0:
                chunk = f.read(min(CHUNK, left))
                if not chunk:
                    break
                conn.send(chunk)
                left -= len(chunk)
        conn.send(tail)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def post_multipart_chunked(host: str, port: int, path: str, local_path: Path, remote_name: str,
                           chunk_size: int = CC1_UPLOAD_CHUNK, timeout: float = 60.0) -> None:
    """Upload to a Centauri Carbon (SDCP v3) the way it takes big files: one
    multipart POST per <= 1 MB piece, each with the whole file's S-File-MD5,
    TotalSize and a shared Uuid, and the piece's Offset. A file of a few MB
    sent as one piece makes the printer reset the connection. Each reply is
    JSON like {"code": "000000", "success": true}; raises UploadError if a
    piece is refused."""
    import json
    size = local_path.stat().st_size
    if size <= 0:
        raise UploadError("Empty upload.")
    md5 = file_md5(local_path)
    upload_id = uuid.uuid4().hex
    for offset in range(0, size, chunk_size):
        length = min(chunk_size, size - offset)
        fields = {"S-File-MD5": md5, "Check": 1, "Offset": offset, "Uuid": upload_id, "TotalSize": size}
        status, body = post_multipart_file(host, port, path, fields, "File", remote_name, local_path,
                                           timeout=timeout, offset=offset, length=length)
        text = body.decode("utf-8", errors="replace")[:300]
        if status != 200:
            raise UploadError(f"Printer rejected the upload (HTTP {status}): {text}")
        try:
            reply = json.loads(body)
        except ValueError:
            reply = None
        if isinstance(reply, dict) and reply.get("success") is False:
            raise UploadError(f"Printer rejected the upload at {offset} of {size} bytes: {text}")


def put_file(host: str, port: int, path: str, local_path: Path, headers: dict | None = None,
             timeout: float = 60.0) -> tuple[int, bytes]:
    """PUT the raw file body, streamed from disk."""
    size = local_path.stat().st_size
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.putrequest("PUT", path)
        conn.putheader("Content-Type", "application/octet-stream")
        conn.putheader("Content-Length", str(size))
        for k, v in (headers or {}).items():
            conn.putheader(k, v)
        conn.endheaders()
        with open(local_path, "rb") as f:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                conn.send(chunk)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


CC2_UPLOAD_CHUNK = 1024 * 1024  # Elegoo's SDK sends at most 1 MB per request


def put_file_chunked(host: str, port: int, path: str, local_path: Path, remote_name: str,
                     token: str, chunk_size: int = CC2_UPLOAD_CHUNK,
                     timeout: float = 60.0) -> dict:
    """Upload the way Elegoo's elegoo-link SDK does for the Centauri Carbon 2:
    repeated PUTs of <= 1 MB with a Content-Range, X-File-Name, X-File-MD5 and
    X-Token header, over one kept-alive connection. Each reply is JSON like
    {"error_code": 0, "offset": N}. Returns the last reply; raises UploadError
    if the printer reports a non-zero error_code or a non-200 status."""
    import json
    size = local_path.stat().st_size
    if size <= 0:
        raise UploadError("Empty upload.")
    md5 = file_md5(local_path)
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    last: dict = {}
    try:
        with open(local_path, "rb") as f:
            offset = 0
            while offset < size:
                data = f.read(min(chunk_size, size - offset))
                if not data:
                    raise UploadError("Upload interrupted (file changed while sending).")
                end = offset + len(data) - 1
                conn.request("PUT", path, body=data, headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(len(data)),
                    "Content-Range": f"bytes {offset}-{end}/{size}",
                    "X-File-Name": remote_name,
                    "X-File-MD5": md5,
                    "X-Token": token,
                    "User-Agent": "ElegooLink/1.3.6",
                })
                resp = conn.getresponse()
                body = resp.read()
                text = body.decode("utf-8", errors="replace")[:300]
                if resp.status != 200:
                    raise UploadError(f"Printer rejected the upload (HTTP {resp.status}): {text}")
                try:
                    last = json.loads(body)
                except ValueError:
                    raise UploadError(f"Unexpected reply from the printer: {text}")
                code = last.get("error_code", 0)
                if code not in (0, None):
                    raise UploadError(f"Printer rejected the upload (error {code}).")
                offset += len(data)
        return last
    finally:
        conn.close()


# A read back is a convenience; a print start waits behind it (#156).
READ_BACK_DEADLINE_S = 60.0


def get_file_from_cc2(host: str, port: int, filename: str, token: str, dest: Path,
                      timeout: float = 10.0, max_bytes: int | None = None,
                      deadline: float = READ_BACK_DEADLINE_S) -> int:
    """Read a file back from a Centauri Carbon 2 (#156) into `dest`; returns its size.

    Verified on a real CC2 (stock 02.01.01.13), from the firmware's
    HTTPServer::handle_file_download: GET /download with `file_name` and
    `X-Token` as query parameters, answered with a chunked body and a
    Content-Length. A wrong token, a missing file or a printer that is busy
    get no answer at all, so `timeout` is short and silence is the error.
    `timeout` covers each read; `deadline` the whole file, so a start that
    waits behind a read back never waits for long. Nothing is left at `dest`
    unless the whole file arrived."""
    import time
    import urllib.parse
    limit = max_bytes if max_bytes is not None else max_upload_bytes()
    query = urllib.parse.urlencode({"file_name": filename, "X-Token": token})
    part = dest.with_name(dest.name + ".part")
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    give_up = time.monotonic() + deadline
    try:
        try:
            conn.request("GET", f"/download?{query}")
            resp = conn.getresponse()
        except TimeoutError as e:
            raise UploadError("The printer did not answer (busy, a wrong access code or no such file).") from e
        if resp.status != 200:
            raise UploadError(f"The printer refused to send the file (HTTP {resp.status}).")
        expected = resp.getheader("Content-Length")
        if expected and expected.isdigit() and int(expected) > limit:
            raise UploadError("The file is too large to read back.")
        n = 0
        with open(part, "wb") as f:
            while chunk := resp.read(CHUNK):
                n += len(chunk)
                if n > limit:
                    raise UploadError("The file is too large to read back.")
                if time.monotonic() > give_up:
                    raise UploadError(f"Reading the file back took too long (over {deadline:g} s).")
                f.write(chunk)
        if expected and expected.isdigit() and n != int(expected):
            raise UploadError(f"The file arrived incomplete ({n} of {expected} bytes).")
        part.replace(dest)
        return n
    except (OSError, http.client.HTTPException) as e:
        # HTTPException covers a line that drops mid-file (IncompleteRead).
        raise UploadError(f"Could not read the file from the printer: {e!r}") from e
    finally:
        conn.close()
        part.unlink(missing_ok=True)
