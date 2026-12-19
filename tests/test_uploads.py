import io
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import features
import uploads
import users

PERMS = frozenset(users.PERMISSION_KEYS)


@pytest.fixture(autouse=True)
def upload_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads, "UPLOAD_DIR", tmp_path / "uploads")


def test_sanitize_strips_paths_and_keeps_nordic():
    assert uploads.sanitize_filename("../../etc/Bjørn åpen.GCODE") == "Bjørn åpen.GCODE"
    assert uploads.sanitize_filename("C:\\x\\a.gcode") == "a.gcode"


@pytest.mark.parametrize("bad", ["", "..", "a.exe", "noext", "a.gcode.txt", "   .gcode"])
def test_sanitize_rejects(bad):
    with pytest.raises(uploads.UploadError):
        uploads.sanitize_filename(bad)


def test_sanitize_limits_length_keeps_extension():
    out = uploads.sanitize_filename("a" * 300 + ".gcode")
    assert len(out) <= uploads.MAX_NAME_LEN and out.endswith(".gcode")


def test_save_stream_writes_exact_length_in_chunks(monkeypatch):
    monkeypatch.setattr(uploads, "CHUNK", 7)
    data = b"G1 X1\n" * 50
    stream = io.BytesIO(data + b"EXTRA")
    p = uploads.save_stream(stream, len(data), "a.gcode", max_bytes=10_000)
    assert p.read_bytes() == data
    assert stream.read() == b"EXTRA"  # never reads past Content-Length


def test_save_stream_rejects_too_large_and_empty():
    with pytest.raises(uploads.UploadError, match="too large"):
        uploads.save_stream(io.BytesIO(b"x" * 10), 10, "a.gcode", max_bytes=5)
    with pytest.raises(uploads.UploadError):
        uploads.save_stream(io.BytesIO(b""), 0, "a.gcode")


def test_save_stream_cleans_up_interrupted_upload():
    with pytest.raises(uploads.UploadError, match="interrupted"):
        uploads.save_stream(io.BytesIO(b"abc"), 10, "a.gcode", max_bytes=100)
    assert list(uploads.UPLOAD_DIR.iterdir()) == []


def test_max_upload_env(monkeypatch):
    monkeypatch.setenv("SPOOLER_MAX_UPLOAD_MB", "2")
    assert uploads.max_upload_bytes() == 2 * 1024 * 1024
    monkeypatch.setenv("SPOOLER_MAX_UPLOAD_MB", "junk")
    assert uploads.max_upload_bytes() == 500 * 1024 * 1024


def test_remove_stale_uploads(monkeypatch):
    import os, time
    uploads.UPLOAD_DIR.mkdir(parents=True)
    old, new = uploads.UPLOAD_DIR / "old.gcode", uploads.UPLOAD_DIR / "new.gcode"
    old.write_bytes(b"1"); new.write_bytes(b"1")
    t = time.time() - 48 * 3600
    os.utime(old, (t, t))
    assert uploads.remove_stale_uploads() == 1
    assert not old.exists() and new.exists()


def test_forward_timeout_scales_with_size():
    assert uploads.forward_timeout(0) == 60
    assert uploads.forward_timeout(100 * 1024 * 1024) == 160


class _Capture(BaseHTTPRequestHandler):
    seen = {}

    def _record(self):
        n = int(self.headers.get("Content-Length", 0))
        _Capture.seen = {"method": self.command, "path": self.path,
                         "headers": dict(self.headers), "body": self.rfile.read(n)}
        self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers()
        self.wfile.write(b"ok")

    do_POST = do_PUT = _record

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    srv = HTTPServer(("127.0.0.1", 0), _Capture)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()


def test_post_multipart_streams_fields_then_file(tmp_path, server):
    f = tmp_path / "a.gcode"; f.write_bytes(b"G28\n")
    status, body = uploads.post_multipart_file(
        "127.0.0.1", server, "/up", {"root": "gcodes", "print": "true"}, "file", "a.gcode", f)
    seen = _Capture.seen
    assert (status, body) == (200, b"ok")
    assert seen["headers"]["Content-Type"].startswith("multipart/form-data; boundary=")
    assert int(seen["headers"]["Content-Length"]) == len(seen["body"])
    b = seen["body"]
    assert b.index(b'name="root"') < b.index(b'name="print"') < b.index(b'name="file"; filename="a.gcode"')
    assert b"G28\n" in b


class _CC1Printer(BaseHTTPRequestHandler):
    """Records each multipart piece; answers like a Centauri Carbon."""
    pieces = []
    reply = b'{"code":"000000","messages":null,"data":{},"success":true}'

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        _CC1Printer.pieces.append(self.rfile.read(n))
        self.send_response(200); self.send_header("Content-Length", str(len(self.reply))); self.end_headers()
        self.wfile.write(self.reply)

    def log_message(self, *a):
        pass


@pytest.fixture
def cc1_server():
    _CC1Printer.pieces = []
    _CC1Printer.reply = b'{"code":"000000","messages":null,"data":{},"success":true}'
    srv = HTTPServer(("127.0.0.1", 0), _CC1Printer)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()


def _field(body, name):
    m = re.search(rb'name="' + name.encode() + rb'"\r\n\r\n([^\r]*)\r\n', body)
    return m.group(1).decode()


def _file_part(body):
    start = body.index(b"Content-Type: application/octet-stream\r\n\r\n") + len(b"Content-Type: application/octet-stream\r\n\r\n")
    return body[start:body.rindex(b"\r\n--")]


def test_post_multipart_chunked_sends_the_file_in_pieces_with_offsets(tmp_path, cc1_server):
    data = bytes(range(256)) * 40  # 10240 bytes
    f = tmp_path / "a.gcode"; f.write_bytes(data)
    uploads.post_multipart_chunked("127.0.0.1", cc1_server, "/uploadFile/upload", f, "a.gcode", chunk_size=4096)
    pieces = _CC1Printer.pieces
    assert [_field(p, "Offset") for p in pieces] == ["0", "4096", "8192"]
    assert {_field(p, "TotalSize") for p in pieces} == {"10240"}
    assert {_field(p, "S-File-MD5") for p in pieces} == {uploads.file_md5(f)}
    assert len({_field(p, "Uuid") for p in pieces}) == 1
    assert b"".join(_file_part(p) for p in pieces) == data


def test_post_multipart_chunked_raises_when_a_piece_is_refused(tmp_path, cc1_server):
    _CC1Printer.reply = b'{"code":"111111","messages":["md5 mismatch"],"success":false}'
    f = tmp_path / "a.gcode"; f.write_bytes(b"G28\n")
    with pytest.raises(uploads.UploadError, match="md5 mismatch"):
        uploads.post_multipart_chunked("127.0.0.1", cc1_server, "/uploadFile/upload", f, "a.gcode")


def test_put_file_sends_raw_body_and_headers(tmp_path, server):
    f = tmp_path / "a.gcode"; f.write_bytes(b"G28\n")
    uploads.put_file("127.0.0.1", server, "/api/v1/files/usb/a.gcode", f, {"Print-After-Upload": "?1"})
    seen = _Capture.seen
    assert seen["method"] == "PUT" and seen["body"] == b"G28\n"
    assert seen["headers"]["Print-After-Upload"] == "?1"


def test_file_upload_feature_registered_and_gates_handler():
    assert features.FEATURES["file_upload"].default is True
    import http_handler
    assert http_handler.SPHandler._handle_upload._feature_gate == "file_upload"


def test_supports_upload_flags():
    from printers.cc1 import CC1Connection
    from printers.cc2 import CC2Connection
    from printers.moonraker import MoonrakerConnection
    from printers.prusa import PrusaConnection
    assert "upload" in CC1Connection.capabilities and "upload" in MoonrakerConnection.capabilities
    assert "upload" in PrusaConnection.capabilities
    assert "upload" in CC2Connection.capabilities  # follows Elegoo's SDK; unverified on hardware
    from printers.base import PrinterConnection
    assert "upload" not in PrinterConnection.capabilities
    assert CC2Connection("id", "1.2.3.4", "n").to_dict()["supports_upload"] is True


def test_unsupported_printer_upload_raises_readable_error():
    import asyncio
    from printers.base import PrinterConnection
    with pytest.raises(uploads.UploadError, match="not supported"):
        asyncio.run(PrinterConnection("id", "1.2.3.4", "n").upload_file(None, "a.gcode"))


class _CC2Printer(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    requests = []
    reply = b'{"error_code": 0, "offset": 0}'
    status = 200

    def do_PUT(self):
        n = int(self.headers.get("Content-Length", 0))
        _CC2Printer.requests.append({"path": self.path, "headers": dict(self.headers), "body": self.rfile.read(n)})
        self.send_response(_CC2Printer.status)
        self.send_header("Content-Length", str(len(_CC2Printer.reply)))
        self.end_headers()
        self.wfile.write(_CC2Printer.reply)

    def log_message(self, *a):
        pass


@pytest.fixture
def cc2_server():
    _CC2Printer.requests = []
    _CC2Printer.reply, _CC2Printer.status = b'{"error_code": 0, "offset": 0}', 200
    srv = HTTPServer(("127.0.0.1", 0), _CC2Printer)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()


def test_put_file_chunked_splits_with_content_range_and_headers(tmp_path, cc2_server):
    data = bytes(range(256)) * 10  # 2560 bytes
    f = tmp_path / "a.gcode"; f.write_bytes(data)
    uploads.put_file_chunked("127.0.0.1", cc2_server, "/upload", f, "My file.gcode", "1234", chunk_size=1000)
    reqs = _CC2Printer.requests
    assert [r["headers"]["Content-Range"] for r in reqs] == [
        "bytes 0-999/2560", "bytes 1000-1999/2560", "bytes 2000-2559/2560"]
    assert b"".join(r["body"] for r in reqs) == data
    h = reqs[0]["headers"]
    assert h["X-File-Name"] == "My file.gcode" and h["X-Token"] == "1234"
    assert h["X-File-MD5"] == uploads.file_md5(f)
    assert reqs[0]["path"] == "/upload"


def test_put_file_chunked_raises_on_printer_error_code(tmp_path, cc2_server):
    _CC2Printer.reply = b'{"error_code": 9004}'
    f = tmp_path / "a.gcode"; f.write_bytes(b"G28\n")
    with pytest.raises(uploads.UploadError, match="9004"):
        uploads.put_file_chunked("127.0.0.1", cc2_server, "/upload", f, "a.gcode", "123456")


def test_put_file_chunked_raises_on_http_error(tmp_path, cc2_server):
    _CC2Printer.status = 500
    f = tmp_path / "a.gcode"; f.write_bytes(b"G28\n")
    with pytest.raises(uploads.UploadError, match="HTTP 500"):
        uploads.put_file_chunked("127.0.0.1", cc2_server, "/upload", f, "a.gcode", "123456")


@pytest.mark.asyncio
async def test_cc2_upload_uses_port_80_and_default_token_without_access_code(tmp_path, monkeypatch):
    from printers.cc2 import CC2Connection
    seen = {}

    def fake(host, port, path, lp, name, token, **kw):
        seen.update(host=host, port=port, path=path, name=name, token=token)
        return {"error_code": 0}
    monkeypatch.setattr(uploads, "put_file_chunked", fake)
    f = tmp_path / "a.gcode"; f.write_bytes(b"G28\n")
    assert await CC2Connection("pid", "10.0.0.9", "CC2").upload_file(f, "a.gcode") is True
    assert seen == {"host": "10.0.0.9", "port": 80, "path": "/upload", "name": "a.gcode", "token": "123456"}
    seen.clear()
    p = CC2Connection("pid", "10.0.0.9", "CC2", access_code="98765")
    await p.upload_file(f, "a.gcode")
    assert seen["token"] == "98765"


@pytest.mark.asyncio
async def test_cc2_upload_start_reports_why_the_start_was_refused(tmp_path, monkeypatch):
    from printers.cc2 import CC2Connection
    monkeypatch.setattr(uploads, "put_file_chunked", lambda *a, **kw: {"error_code": 0})
    p = CC2Connection("pid", "10.0.0.9", "CC2")

    async def refuse(name, print_opts=None):
        p.start_error = "Choose a Canvas slot for each filament in the Print dialog before starting."
        return False
    monkeypatch.setattr(p, "start_print_file", refuse)
    f = tmp_path / "a.gcode"; f.write_bytes(b"G28\n")
    with pytest.raises(uploads.UploadError, match="Choose a Canvas slot"):
        await p.upload_file(f, "a.gcode", start_after=True)


def test_an_uploaded_file_leaves_its_metadata_for_the_planned_sensor(tmp_path):
    """The planned-filament sensor reads the slicer's total back by filename
    once the print starts; a file forwarded straight to the printer is never
    parsed again, so the upload hook has to do it while the file is local."""
    import gcode
    from printers.base import PrinterConnection

    path = tmp_path / "box.gcode"
    path.write_bytes(b"G28\n" + b"x" * 1000 + b"""
; filament used [mm] = 1234.5
; filament used [g] = 12.3
""")
    uploads.on_file_uploaded("p1", path, "box.gcode")

    assert gcode.cached_meta("box.gcode")["filament_used_g"] == 12.3
    pr = PrinterConnection("p1", "192.0.2.5", "Workshop")
    pr.status = {"PrintInfo": {"Filename": "box.gcode"}}
    assert pr.to_dict()["filament_planned_g"] == 12.3


def test_an_unparseable_upload_still_reaches_the_printer(tmp_path):
    """Metadata is a convenience: a file that can't be read is still uploaded."""
    uploads.on_file_uploaded("p1", tmp_path / "gone.gcode", "gone.gcode")


# ── the send both direct routes share (the printer card, a Moonraker key) ───

import asyncio as _asyncio
import threading as _threading


class _Printer:
    id = "p1"

    def __init__(self, behaviour):
        self.id = "p1"
        self._pending_owner, self._pending_job_id = None, "stale"
        self._behaviour = behaviour

    def set_pending_print(self, owner=None, job_id=None, labels=None, started_by=None,
                          leveling=None, via=None):
        self._pending_started_by = started_by
        self._pending_owner, self._pending_job_id, self._pending_via = owner, job_id, via

    def clear_pending_print(self):
        self._pending_started_by = None
        self._pending_owner = self._pending_job_id = self._pending_via = None

    async def upload_file(self, local_path, remote_name, start_after=False):
        return self._behaviour()


@pytest.fixture
def running_loop():
    lp = _asyncio.new_event_loop()
    t = _threading.Thread(target=lp.run_forever, daemon=True)
    t.start()
    yield lp
    lp.call_soon_threadsafe(lp.stop)
    t.join(2)


def _raise():
    raise OSError("the printer closed the connection")


@pytest.mark.parametrize("behaviour", [lambda: False, _raise])
def test_a_send_that_does_not_start_leaves_no_owner(tmp_path, running_loop, behaviour):
    f = tmp_path / "a.gcode"
    f.write_bytes(b"G28\n")
    p = _Printer(behaviour)

    try:
        uploads.send(p, f, "a.gcode", True, "emma", running_loop, permissions=PERMS)
    except OSError:
        pass

    assert p._pending_owner is None


@pytest.mark.parametrize("behaviour", [lambda: True, lambda: False])
def test_a_direct_send_drops_a_queued_starter_left_behind(tmp_path, running_loop, behaviour):
    f = tmp_path / "a.gcode"
    f.write_bytes(b"G28\n")
    p = _Printer(behaviour)
    p._pending_started_by = "polly"

    uploads.send(p, f, "a.gcode", True, "emma", running_loop, permissions=PERMS)

    assert p._pending_started_by is None


def test_a_started_send_keeps_its_owner_for_the_history(tmp_path, running_loop):
    f = tmp_path / "a.gcode"
    f.write_bytes(b"G28\n")
    p = _Printer(lambda: True)

    assert uploads.send(p, f, "a.gcode", True, "emma", running_loop, permissions=PERMS) is True
    assert p._pending_owner == "emma" and p._pending_job_id is None


def test_a_started_send_keeps_its_via_for_the_history(tmp_path, running_loop):
    f = tmp_path / "a.gcode"
    f.write_bytes(b"G28\n")
    p = _Printer(lambda: True)

    assert uploads.send(p, f, "a.gcode", True, "sam", running_loop, permissions=PERMS,
                        via="Home dashboard") is True
    assert p._pending_owner == "sam" and p._pending_via == "Home dashboard"


def test_one_upload_per_printer_at_a_time():
    with uploads.reserved("p1") as first, uploads.reserved("p1") as second, uploads.reserved("p2") as other:
        assert (first, second, other) == (True, False, True)
    with uploads.reserved("p1") as again:
        assert again


@pytest.mark.parametrize("start,ok,announced", [(False, True, True), (True, True, False), (False, False, False)])
def test_a_file_sent_without_starting_it_is_announced(tmp_path, running_loop, monkeypatch, start, ok, announced):
    # #313: a planned start on that printer can no longer count on its plate.
    import state
    seen = []
    monkeypatch.setattr(state, "publish", lambda event, **kw: seen.append((event, kw.get("printer_id"))))
    f = tmp_path / "a.gcode"
    f.write_bytes(b"G28\n")
    uploads.send(_Printer(lambda: ok), f, "a.gcode", start, "emma", running_loop, permissions=PERMS)
    assert (("file_sent", "p1") in seen) is announced


# ── reading a file back from a CC2 (#156) ────────────────────────────────────
# Measured on a real CC2 (stock 02.01.01.13): GET /download?file_name=&X-Token=
# answers 200, chunked, with Content-Length; a wrong token or a missing file
# gets no answer at all.

class _CC2Download(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    files = {}
    token = "123456"
    seen = []
    released = threading.Event()

    def do_GET(self):
        from urllib.parse import parse_qs, urlparse
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        _CC2Download.seen.append((u.path, q.get("file_name")))
        body = _CC2Download.files.get(q.get("file_name"))
        if u.path != "/download" or q.get("X-Token") != _CC2Download.token or body is None:
            _CC2Download.released.wait(5)      # silence, like the printer
            self.close_connection = True
            return
        self.send_response(200)
        self.send_header("Content-Disposition", f'attachment; filename="{q["file_name"]}"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for i in range(0, len(body), 1000):
            part = body[i:i + 1000]
            self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
        self.wfile.write(b"0\r\n\r\n")

    def log_message(self, *a):
        pass


@pytest.fixture
def cc2_files():
    from socketserver import ThreadingMixIn

    class Srv(ThreadingMixIn, HTTPServer):
        daemon_threads = False
    _CC2Download.files, _CC2Download.seen = {}, []
    _CC2Download.released = threading.Event()
    srv = Srv(("127.0.0.1", 0), _CC2Download)
    srv.block_on_close = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    _CC2Download.released.set()
    srv.shutdown()
    srv.server_close()


def test_a_file_is_read_back_whole_from_the_cc2(tmp_path, cc2_files):
    body = b"; HEADER_BLOCK_START\n" + bytes(range(256)) * 40 + b"\n;LAYER:1\n"
    _CC2Download.files["Benchy plate 1.gcode"] = body
    dest = tmp_path / "x.gcode"
    uploads.get_file_from_cc2("127.0.0.1", cc2_files, "Benchy plate 1.gcode", "123456", dest)
    assert dest.read_bytes() == body
    assert _CC2Download.seen == [("/download", "Benchy plate 1.gcode")]


def test_silence_from_the_cc2_is_a_quick_readable_failure(tmp_path, cc2_files):
    import time
    dest = tmp_path / "x.gcode"
    t = time.monotonic()
    with pytest.raises(uploads.UploadError, match="did not answer"):
        uploads.get_file_from_cc2("127.0.0.1", cc2_files, "gone.gcode", "123456", dest, timeout=0.5)
    assert time.monotonic() - t < 3 and not dest.exists()


def test_a_file_over_the_limit_is_dropped_not_left_half_written(tmp_path, cc2_files):
    _CC2Download.files["big.gcode"] = b"x" * 5000
    dest = tmp_path / "x.gcode"
    with pytest.raises(uploads.UploadError, match="too large"):
        uploads.get_file_from_cc2("127.0.0.1", cc2_files, "big.gcode", "123456", dest, max_bytes=4000)
    assert not dest.exists() and not list(tmp_path.iterdir())


class _CC2Broken(BaseHTTPRequestHandler):
    """A CC2 that goes wrong mid-send: cut off, too slow, or no length."""
    protocol_version = "HTTP/1.1"
    mode = "cut"

    def do_GET(self):
        body = b"x" * 5000
        self.send_response(200)
        if _CC2Broken.mode != "no-length":
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        if _CC2Broken.mode == "cut":
            self.wfile.write(b"3e8\r\n" + body[:1000] + b"\r\n")
            self.wfile.write(b"3e8\r\n" + body[:200])          # then the line drops
            self.wfile.flush()
            self.connection.shutdown(2)
            return
        for i in range(0, len(body), 1000):
            if _CC2Broken.mode == "slow":
                threading.Event().wait(0.3)
            self.wfile.write(b"3e8\r\n" + body[i:i + 1000] + b"\r\n")
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")

    def log_message(self, *a):
        pass


@pytest.fixture
def broken_cc2():
    from socketserver import ThreadingMixIn

    class Srv(ThreadingMixIn, HTTPServer):
        daemon_threads = True
    srv = Srv(("127.0.0.1", 0), _CC2Broken)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


@pytest.mark.parametrize("mode,kw,message", [
    ("cut", {}, "incomplete|could not read"),                          # the line drops mid-file
    ("no-length", {"max_bytes": 3000}, "too large"),                  # the limit while it streams
    ("slow", {"deadline": 0.5}, "too long"),                          # a whole-file time limit
])
def test_a_read_that_goes_wrong_midway_leaves_nothing_behind(tmp_path, broken_cc2, mode, kw, message):
    _CC2Broken.mode = mode
    dest = tmp_path / "x.gcode"
    with pytest.raises(uploads.UploadError, match=f"(?i){message}"):
        uploads.get_file_from_cc2("127.0.0.1", broken_cc2, "a.gcode", "123456", dest, **kw)
    assert not list(tmp_path.iterdir())
