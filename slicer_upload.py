"""
Upload from a slicer (feature "slicer_upload"): Spooler answers the two
OctoPrint calls a slicer makes, so OrcaSlicer, Elegoo Slicer, PrusaSlicer,
Bambu Studio and Cura can send a file straight into the print queue.

In the slicer, add a physical printer with Host Type "Octo/Klipper"
(OctoPrint), the URL http://<spooler>:8080/octoprint and an API key from
Settings -> API access with the scope "upload". The slicer then calls:

    GET  /octoprint/api/version       the slicer's "Test" button
    POST /octoprint/api/files/local   the file, as multipart/form-data with
                                      the fields "file", "path" and "print"

A file sent with "Upload" goes to the queue's Inbox, to be sorted (project,
due date, priority) before it is given a printer. "Upload and print" puts it
straight in the queue. A folder in the name ("Garmin/stand.gcode", or the
"path" field) becomes the job's project, and the printer type comes from the
printer model the slicer wrote in the file.
"""

import re
import uuid
from pathlib import Path

import uploads

PREFIX = "/octoprint"
# What OctoPrint answers on /api/version; slicers check that "text" starts with "OctoPrint".
VERSION = {"api": "0.1", "server": "1.10.0", "text": "OctoPrint 1.10.0 (Spooler)"}
CHUNK = 1 << 20


class MultipartError(Exception):
    pass


def boundary_of(content_type: str) -> bytes:
    """The boundary of a multipart/form-data body, from its Content-Type."""
    m = re.match(r"\s*multipart/form-data\s*;(.*)", content_type or "", re.I)
    if not m:
        raise MultipartError("Expected multipart/form-data.")
    b = re.search(r'boundary\s*=\s*"?([^";]+)"?', m.group(1), re.I)
    if not b:
        raise MultipartError("No boundary in the Content-Type.")
    return b.group(1).strip().encode("latin-1")


def _header_params(headers: bytes) -> dict:
    """name and filename from a part's Content-Disposition."""
    out = {}
    for line in headers.decode("utf-8", "replace").split("\r\n"):
        if line.lower().startswith("content-disposition:"):
            for key in ("name", "filename"):
                m = re.search(rf'\b{key}="([^"]*)"', line)
                if m:
                    out[key] = m.group(1)
    return out


def split_multipart(src: Path, boundary: bytes, out_dir: Path, max_field: int = 4096) -> tuple[dict, tuple | None]:
    """Read a saved multipart/form-data body from src, in pieces, without
    holding it in memory. Returns (the text fields, (filename, path) of the
    first file part written to out_dir, or None). Fields over max_field bytes
    are refused; the file part goes to disk as it is read."""
    delim = b"\r\n--" + boundary
    fields: dict = {}
    found = None
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(src, "rb") as f:
        start = b"--" + boundary
        buf = b""
        while len(buf) < len(start):
            more = f.read(CHUNK)
            if not more:
                break
            buf += more
        if not buf.startswith(start):
            raise MultipartError("The body does not start with the boundary.")
        buf = buf[len(start):]
        while True:
            while len(buf) < 2:                           # "--" (the end) or "\r\n" (a part)
                more = f.read(CHUNK)
                if not more:
                    raise MultipartError("The body ends early.")
                buf += more
            if buf.startswith(b"--"):                     # closing boundary
                break
            if not buf.startswith(b"\r\n"):
                raise MultipartError("Bad boundary line.")
            buf = buf[2:]
            while b"\r\n\r\n" not in buf:
                more = f.read(CHUNK)
                if not more or len(buf) > 16384:
                    raise MultipartError("Part headers too long or cut off.")
                buf += more
            head, buf = buf.split(b"\r\n\r\n", 1)
            params = _header_params(head)
            is_file = "filename" in params and found is None
            out = None
            if is_file:
                path = out_dir / f"slicer-{uuid.uuid4().hex}.part"
                out = open(path, "wb")  # noqa: SIM115 -- closed in the finally below; it spans the read loop
            value = bytearray()
            try:
                while True:
                    i = buf.find(delim)
                    if i >= 0:
                        piece, buf = buf[:i], buf[i + len(delim):]
                        if out:
                            out.write(piece)
                        else:
                            value += piece
                        break
                    keep = len(delim) - 1                 # a boundary may straddle two pieces
                    piece, buf = buf[:-keep] if len(buf) > keep else b"", buf[-keep:] if len(buf) > keep else buf
                    if out:
                        out.write(piece)
                    else:
                        value += piece
                        if len(value) > max_field:
                            raise MultipartError(f"Field {params.get('name')!r} is too long.")
                    more = f.read(CHUNK)
                    if not more:
                        raise MultipartError("The body ends inside a part.")
                    buf += more
            finally:
                if out:
                    out.close()
            if is_file:
                found = (params["filename"], path)
            elif "filename" not in params and params.get("name"):
                if len(value) > max_field:
                    raise MultipartError(f"Field {params.get('name')!r} is too long.")
                fields[params["name"]] = value.decode("utf-8", "replace")
    return fields, found


def project_and_name(filename: str, path_field: str = "") -> tuple[str | None, str]:
    """("Garmin", "stand.gcode") from "Garmin/stand.gcode" or path "Garmin".
    The folder nearest the file is the project; no folder, no project."""
    parts = [p for p in re.split(r"[\\/]+", f"{path_field or ''}/{filename or ''}") if p and p not in (".", "..")]
    if not parts:
        return None, ""
    name = parts[-1]
    project = parts[-2] if len(parts) > 1 else None
    return project, name


def is_true(value) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def read_upload(handler) -> tuple[dict, str, Path]:
    """The slicer's multipart upload on `handler`: (fields, filename, part),
    where part is the file, saved under uploads/ for the caller to move or
    delete. The whole body is read first, even one that is then refused:
    answering while the slicer is still sending makes it report a broken
    connection instead of the reason. Raises uploads.UploadError (the body;
    a "too large" one leaves the connection unusable) or MultipartError."""
    length = int(handler.headers.get("Content-Length", 0) or 0)
    try:
        body = uploads.save_stream(handler.rfile, length, "slicer-body")
    except uploads.UploadError:
        handler.close_connection = True
        raise
    try:
        fields, found = split_multipart(body, boundary_of(handler.headers.get("Content-Type", "")),
                                        uploads.UPLOAD_DIR)
    finally:
        body.unlink(missing_ok=True)
    if found is None:
        raise MultipartError("No file in the upload")
    filename, part = found
    return fields, filename, part


def refused_status(error: Exception) -> int:
    """The HTTP status for an upload read_upload refused."""
    return 413 if "too large" in str(error) else 400
