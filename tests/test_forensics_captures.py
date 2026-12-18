"""Opt-in diagnostic captures for open bugs (#371)."""

import io
import json
import time
import zipfile

import forensics


def _bundle(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n) for n in z.namelist()}


def _call(monkeypatch, method, path, body=None, *, allowed=True, visible=None):
    import http_handler
    import http_forensics

    monkeypatch.setattr(http_handler.SPHandler, "_check_auth", lambda self: True)
    monkeypatch.setattr(http_handler.SPHandler, "_visible_printer_ids", lambda self: set(visible or set()))
    monkeypatch.setattr(http_forensics, "has_permission", lambda self, perm: allowed and perm == "maintenance")
    h = object.__new__(http_handler.SPHandler)
    h.command, h.path = method, path
    raw = json.dumps(body).encode() if body is not None else b""
    h.headers = {"Content-Length": str(len(raw))}
    h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
    h.send_response = lambda code: setattr(h, "status", code)
    h.send_header = lambda *args: None
    h.end_headers = lambda: None
    getattr(h, f"do_{method}")()
    return getattr(h, "status", 200), h.wfile.getvalue()


def test_probe_registry_is_valid_and_has_open_issue_references():
    probes = forensics.capture_probes()
    assert {p["id"] for p in probes} == {"eta_jump", "pause_unknown"}
    assert len(probes) <= forensics.CAPTURE_MAX_ACTIVE_PROBES
    assert len({p["id"] for p in probes}) == len(probes)
    for p in probes:
        assert p["issue"] > 0 and str(p["issue"]) in p["issue_url"]
        assert p["description"].strip() and p["trigger"].strip()
        assert p["fields"]
        assert 0 < p["max_bytes"] <= forensics.CAPTURE_MAX_BYTES
    assert forensics.CAPTURE_KEEP_DAYS == 30
    assert forensics.CAPTURE_TOTAL_BYTES == 2 * 1024 * 1024


def test_captures_are_off_by_default_and_only_keep_allowlisted_fields(monkeypatch):
    assert forensics.captures_enabled() is False
    assert forensics.capture("eta_jump", {"layer": 3}) is None

    forensics.set_captures_enabled(True)
    rec = forensics.capture("eta_jump", {
        "layer": 3, "elapsed_s": 120, "remaining_s": 500,
        "filename": "/secret/benchy.gcode", "access_code": "hunter2",
    }, printer_id="p1", printer_type="cc2", firmware_version="02.02.00.03")

    assert rec and rec["probe"] == "eta_jump" and rec["issue"] == 372
    full = forensics.read_capture(rec["id"])
    assert full["fields"] == {"layer": 3, "elapsed_s": 120, "remaining_s": 500}
    assert "filename" not in json.dumps(full) and "hunter2" not in json.dumps(full)
    assert full["printer_type"] == "cc2" and full["firmware_version"] == "02.02.00.03"


def test_a_large_capture_is_refused_and_old_or_expired_ones_are_pruned(monkeypatch):
    forensics.set_captures_enabled(True)
    monkeypatch.setitem(forensics.PROBES["eta_jump"], "max_bytes", 100)
    assert forensics.capture("eta_jump", {"remaining_s": "x" * 500}) is None
    monkeypatch.setitem(forensics.PROBES["eta_jump"], "max_bytes", 4096)

    old = forensics.capture("eta_jump", {"layer": 1})
    new = forensics.capture("eta_jump", {"layer": 2})
    assert forensics.list_captures()
    # Age the first capture past the 30-day window.
    path = forensics._capture_path(old["id"])
    data = json.loads(path.read_text())
    data["captured_at_ts"] = time.time() - forensics.CAPTURE_KEEP_DAYS * 86400 - 10
    path.write_text(json.dumps(data))
    assert [c["id"] for c in forensics.list_captures()] == [new["id"]]

    monkeypatch.setattr(forensics, "CAPTURE_TOTAL_BYTES", 500)
    kept = forensics.capture("eta_jump", {"layer": 3, "elapsed_s": "y" * 100})
    assert kept is not None
    assert len(forensics.list_captures()) <= 1


def test_contribution_bundle_has_issue_probe_metadata_and_no_identifiers():
    forensics.set_captures_enabled(True)
    rec = forensics.capture("pause_unknown", {
        "print_status_state": "paused", "machine_status_sub_status": 1234,
        "exception_status": None, "error_code": None,
        "recent_status": [{"state": "printing", "progress": 50}],
    }, printer_id="p1", printer_type="cc2", firmware_version="02.02.00.03")
    files = _bundle(forensics.export_capture_bundle(rec["id"], printer_ids={"p1"}))
    manifest = json.loads(files["manifest.json"])
    assert manifest["kind"] == "diagnostic_capture"
    assert manifest["probe"]["id"] == "pause_unknown"
    assert manifest["probe"]["issue"] == 373 and manifest["probe"]["issue_url"].endswith("/issues/373")
    assert manifest["capture"]["printer_type"] == "cc2"
    assert manifest["capture"]["firmware_version"] == "02.02.00.03"
    assert manifest["capture"]["fields"]["print_status_state"] == "paused"
    text = files["manifest.json"].decode() + files["capture.json"].decode()
    assert "p1" not in text and "raw" not in text and "filename" not in text


def test_eta_jump_probe_captures_context_without_filename(monkeypatch):
    from printers.cc2 import CC2Connection

    forensics.set_captures_enabled(True)
    p = CC2Connection("p1", "192.0.2.10", "Printer", access_code="hunter2code")
    p.status = {"PrintInfo": {"PrintTime": 100, "CurrentLayer": 4, "Filename": "secret.gcode"}}
    p._note_remaining_estimate(100, 3)
    p._note_remaining_estimate(700, 4)
    [cap] = forensics.list_captures()
    rec = forensics.read_capture(cap["id"])
    assert rec["probe"] == "eta_jump"
    assert rec["fields"]["previous_remaining_s"] == 100
    assert rec["fields"]["remaining_s"] == 700
    assert rec["fields"]["delta_s"] == 600
    assert rec["fields"]["layer"] == 4
    assert "filename" not in json.dumps(rec) and "secret.gcode" not in json.dumps(rec)


def test_unknown_pause_probe_records_cc2_context_and_recent_status():
    from printers.cc2 import CC2Connection

    forensics.set_captures_enabled(True)
    p = CC2Connection("p1", "192.0.2.10", "Printer", access_code="hunter2code")
    p._cc2_state = {"print_status": {"state": "paused"}, "machine_status": {"status": 2, "sub_status": 1234}}
    p.status = {}
    forensics.note_status("p1", {"state": "printing", "progress": 40})
    p._update_state_reason("paused")
    [cap] = forensics.list_captures()
    rec = forensics.read_capture(cap["id"])
    assert rec["probe"] == "pause_unknown"
    assert rec["fields"]["print_status_state"] == "paused"
    assert rec["fields"]["machine_status_status"] == 2
    assert rec["fields"]["machine_status_sub_status"] == 1234
    assert rec["fields"]["recent_status"][0]["state"] == "printing"


def test_forensics_capture_http_routes(monkeypatch):
    forensics.reset()
    status, body = _call(monkeypatch, "GET", "/api/forensics", allowed=False)
    assert status == 403 and json.loads(body)["need"] == "maintenance"

    status, body = _call(monkeypatch, "GET", "/api/forensics")
    data = json.loads(body)
    assert status == 200 and data["captures_enabled"] is False
    assert len(data["probes"]) == 2 and data["captures"] == []

    status, body = _call(monkeypatch, "POST", "/api/forensics/captures/enabled", {"enabled": True})
    assert status == 200 and json.loads(body)["enabled"] is True
    status, _ = _call(monkeypatch, "POST", "/api/forensics/captures/enabled", {"enabled": "yes"})
    assert status == 400

    rec = forensics.capture("eta_jump", {"layer": 2}, printer_id="p1")
    hidden = forensics.capture("eta_jump", {"layer": 3}, printer_id="p2")
    status, body = _call(monkeypatch, "GET", "/api/forensics", visible={"p1"})
    items = json.loads(body)["captures"]
    assert [c["id"] for c in items] == [rec["id"]]

    status, body = _call(monkeypatch, "GET", f"/api/forensics/captures/{rec['id']}", visible={"p1"})
    assert status == 200 and json.loads(body)["capture"]["fields"]["layer"] == 2
    status, _ = _call(monkeypatch, "GET", f"/api/forensics/captures/{hidden['id']}", visible={"p1"})
    assert status == 404
    status, body = _call(monkeypatch, "GET", f"/api/forensics/captures/{rec['id']}/download", visible={"p1"})
    assert status == 200 and "manifest.json" in _bundle(body)
    status, _ = _call(monkeypatch, "DELETE", f"/api/forensics/captures/{hidden['id']}", visible={"p1"})
    assert status == 404
    status, _ = _call(monkeypatch, "DELETE", f"/api/forensics/captures/{rec['id']}", visible={"p1"})
    assert status == 200
    assert [c["id"] for c in forensics.list_captures()] == [hidden["id"]]
