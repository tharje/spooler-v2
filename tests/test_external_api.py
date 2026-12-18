"""The external API: API keys, the read/write scopes, and what it exposes."""

import io
import json

import pytest

import api_tokens
import features
import http_handler
import http_external
import persistence

JPEG = b"\xff\xd8" + b"x" * 40 + b"\xff\xd9"
A, B, C = "a" * 32, "b" * 32, "c" * 32


@pytest.fixture(autouse=True)
def fresh():
    api_tokens.reset_failures()
    yield
    api_tokens.reset_failures()


@pytest.fixture
def history():
    persistence.append_history({"id": A, "timestamp": "2026-10-06T21:00:00", "printer_id": "p1", "printer_name": "CC2",
                                "filename": "benchy.gcode", "filament_mm": 4000, "filament_g": 12.4, "print_time_s": 3000,
                                "end_state": "complete", "snapshot": True, "reference": "042", "material": "PETG"})
    persistence.append_history({"id": B, "timestamp": "2026-10-05T10:00:00", "printer_id": "p2", "printer_name": "CC1",
                                "filename": "cube.gcode", "filament_mm": 900, "filament_g": 2.7, "print_time_s": 600,
                                "end_state": "error", "error_message": "Hotend isn't heating", "error_code": "103",
                                "initiated_by": "printer"})
    persistence.save_snapshot(A, JPEG)


def call(method, path, key=None, body=None, client="10.0.0.9"):
    """Run one request through the real SPHandler without opening a socket."""
    h = object.__new__(http_handler.SPHandler)
    h.command, h.path, h.request_version, h.requestline = method, path, "HTTP/1.1", f"{method} {path} HTTP/1.1"
    raw = json.dumps(body).encode() if body is not None else b""
    h.headers = {"Authorization": f"Bearer {key}" if key else "", "Content-Length": str(len(raw))}
    h.headers = type("H", (dict,), {"get": lambda self, k, d=None: dict.get(self, k, d)})(h.headers)
    h.client_address = (client, 1234)
    h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
    h.server = type("S", (), {})()
    getattr(h, f"do_{method}")()
    out = h.wfile.getvalue()
    head, _, payload = out.partition(b"\r\n\r\n")
    status = int(head.split(b" ")[1])
    hdrs = {l.split(b": ", 1)[0].decode().lower(): l.split(b": ", 1)[1].decode() for l in head.split(b"\r\n")[1:]}
    return status, hdrs, payload


def jcall(*a, **k):
    status, hdrs, payload = call(*a, **k)
    return status, json.loads(payload) if payload else None


def enable():
    features.set_enabled("external_api", True)


# ── keys ─────────────────────────────────────────────────────────────────────

def test_key_is_shown_once_and_only_its_hash_is_stored(tmp_path):
    key, rec = api_tokens.create("Home dashboard", "read")
    assert key.startswith("spl_") and len(key) > 40
    stored = (tmp_path / "api_tokens.json").read_text()
    assert key not in stored and api_tokens._hash(key) in stored
    assert (tmp_path / "api_tokens.json").stat().st_mode & 0o077 == 0        # owner only
    assert rec["name"] == "Home dashboard" and "hash" not in rec
    assert key[:20] not in json.dumps(api_tokens.list_tokens())


def test_verify_revoke_and_garbage():
    key, rec = api_tokens.create("x", "write")
    assert api_tokens.verify(key)["id"] == rec["id"]
    for bad in ("", "spl_nope", "nothing", None, 5, "spl_" + "x" * 500):
        assert api_tokens.verify(bad) is None
    assert api_tokens.revoke(rec["id"]) and api_tokens.verify(key) is None
    assert not api_tokens.revoke("deadbeef")


def test_create_validation_and_limit():
    for name, scope in [("", "read"), ("   ", "read"), ("ok", "admin")]:
        with pytest.raises(ValueError):
            api_tokens.create(name, scope)
    for i in range(api_tokens.MAX_TOKENS):
        api_tokens.create(f"k{i}", "read")
    with pytest.raises(ValueError):
        api_tokens.create("one too many", "read")


def test_last_used_is_recorded():
    key, rec = api_tokens.create("x", "read")
    assert api_tokens.list_tokens()[0]["last_used"] is None
    api_tokens.verify(key)
    assert api_tokens.list_tokens()[0]["last_used"]


# ── access rules ─────────────────────────────────────────────────────────────

def test_off_by_default_even_with_a_valid_key(history):
    key, _ = api_tokens.create("x", "read")
    assert not features.is_enabled("external_api")
    assert jcall("GET", "/api/external/v1/history", key)[0] == 403


def test_requires_a_valid_key(history):
    enable()
    assert jcall("GET", "/api/external/v1/history")[0] == 401
    status, hdrs, _ = call("GET", "/api/external/v1/history", "spl_wrong")
    assert status == 401 and "bearer" in hdrs["www-authenticate"].lower()


def test_repeated_failures_lock_the_address_out(history):
    enable()
    key, _ = api_tokens.create("x", "read")
    for _ in range(api_tokens.MAX_FAILURES):
        call("GET", "/api/external/v1/history", "spl_wrong", client="6.6.6.6")
    assert call("GET", "/api/external/v1/history", key, client="6.6.6.6")[0] == 429
    assert call("GET", "/api/external/v1/history", key, client="7.7.7.7")[0] == 200   # others unaffected


def test_a_key_does_not_open_the_rest_of_spooler(history):
    enable()
    key, _ = api_tokens.create("x", "write")
    for path in ("/api/printers", "/api/history", "/api/history/export", "/api/integrations",
                 "/api/api-tokens", "/api/features"):
        status, _, _ = call("GET", path, key)
        assert status in (401, 302), path


# ── reading ──────────────────────────────────────────────────────────────────

def test_history_export_is_the_old_history_file(history, monkeypatch):
    monkeypatch.setattr("auth.AUTH_ENABLED", False)
    status, hdrs, payload = call("GET", "/api/history/export")
    assert status == 200
    assert hdrs["content-type"] == "application/json; charset=utf-8"
    assert hdrs["content-disposition"] == 'attachment; filename="history.json"'
    exported = json.loads(payload)
    assert [e["id"] for e in exported] == [B, A]          # oldest first by print time
    assert exported[0]["filename"] == "cube.gcode" and exported[0]["end_state"] == "error"
    assert exported[1]["filename"] == "benchy.gcode" and exported[1]["end_state"] == "complete"
    assert "seq" not in exported[0] and "state" not in exported[0]


def test_history_list_filters_and_shape(history):
    enable()
    key, _ = api_tokens.create("x", "read")
    s, d = jcall("GET", "/api/external/v1/history", key)
    assert s == 200 and d["total"] == 2 and [i["id"] for i in d["items"]] == [A, B]          # newest first
    first = d["items"][0]
    assert first["file"] == "benchy.gcode" and first["result"] == "complete" and first["reference"] == "042"
    assert first["filament_g"] == 12.4 and first["filament_m"] == 4.0 and first["has_picture"] is True
    assert first["picture_url"] == f"/api/external/v1/history/{A}/picture" and first["cause"] is None
    failed = d["items"][1]
    assert failed["result"] == "error" and failed["cause"]["code"] == "103" and failed["picture_url"] is None
    assert "snapshot" not in first and "completed" not in first          # no internals leak

    assert jcall("GET", "/api/external/v1/history?reference=042", key)[1]["total"] == 1
    assert jcall("GET", "/api/external/v1/history?q=CUBE", key)[1]["items"][0]["id"] == B
    assert jcall("GET", "/api/external/v1/history?result=error", key)[1]["total"] == 1
    assert jcall("GET", "/api/external/v1/history?printer=p1", key)[1]["total"] == 1
    assert jcall("GET", "/api/external/v1/history?from=2026-10-06&to=2026-10-06", key)[1]["total"] == 1
    page = jcall("GET", "/api/external/v1/history?limit=1&offset=1", key)[1]
    assert page["total"] == 2 and [i["id"] for i in page["items"]] == [B]
    assert jcall("GET", "/api/external/v1/history?result=bogus", key)[0] == 400
    assert jcall("GET", "/api/external/v1/history?limit=x", key)[0] == 400


def test_single_print_and_picture(history):
    enable()
    key, _ = api_tokens.create("x", "read")
    assert jcall("GET", f"/api/external/v1/history/{A}", key)[1]["id"] == A
    status, hdrs, body = call("GET", f"/api/external/v1/history/{A}/picture", key)
    assert status == 200 and hdrs["content-type"] == "image/jpeg" and body == JPEG
    assert jcall("GET", f"/api/external/v1/history/{B}/picture", key)[0] == 404      # print without a picture
    assert jcall("GET", f"/api/external/v1/history/{C}", key)[0] == 404
    assert jcall("GET", "/api/external/v1/history/../../etc/passwd", key)[0] == 404


def test_stats_and_index(history):
    enable()
    key, _ = api_tokens.create("x", "read")
    s, d = jcall("GET", "/api/external/v1/stats", key)
    assert s == 200 and d["prints"] == 2 and d["results"]["error"] == 1
    s, d = jcall("GET", "/api/external/v1", key)
    assert s == 200 and d["scope"] == "read" and d["version"] == 1


def test_cors_header_for_browser_programs(history):
    enable()
    key, _ = api_tokens.create("x", "read")
    assert call("GET", "/api/external/v1/history", key)[1]["access-control-allow-origin"] == "*"


# ── writing the reference ───────────────────────────────────────────────────

def test_read_key_cannot_change_but_write_key_can(history):
    enable()
    rk, _ = api_tokens.create("reader", "read")
    wk, _ = api_tokens.create("writer", "write")
    assert jcall("PATCH", f"/api/external/v1/history/{A}", rk, {"reference": "9"})[0] == 403
    assert next(e for e in persistence.load_history() if e["id"] == A)["reference"] == "042"
    s, d = jcall("PATCH", f"/api/external/v1/history/{A}", wk, {"reference": " 7-B "})
    assert s == 200 and d["reference"] == "7-B"
    assert jcall("GET", f"/api/external/v1/history/{A}", rk)[1]["reference"] == "7-B"
    assert jcall("PATCH", f"/api/external/v1/history/{A}", wk, {"reference": ""})[1]["reference"] == ""


def test_write_key_can_only_change_the_reference(history):
    enable()
    wk, _ = api_tokens.create("writer", "write")
    assert jcall("PATCH", f"/api/external/v1/history/{A}", wk, {"filename": "x"})[0] == 400
    assert jcall("PATCH", f"/api/external/v1/history/{A}", wk, {"reference": "x" * 41})[0] == 400
    assert jcall("PATCH", f"/api/external/v1/history/{C}", wk, {"reference": "1"})[0] == 404
    assert jcall("PATCH", "/api/external/v1/stats", wk, {"reference": "1"})[0] == 404
    assert next(e for e in persistence.load_history() if e["id"] == A)["filename"] == "benchy.gcode"


def test_picture_cannot_be_edited_or_deleted(history):
    enable()
    wk, _ = api_tokens.create("writer", "write")
    assert jcall("PATCH", f"/api/external/v1/history/{A}/picture", wk, {"reference": "1"})[0] == 404
    assert call("DELETE", f"/api/external/v1/history/{A}", wk)[0] in (401, 302)
    assert persistence.snapshot_path(A).exists()


# ── everything a CRM needs ───────────────────────────────────────────────────

def _full_entry():
    return {"id": C, "timestamp": "2026-10-07T09:00:00", "started_at": "2026-10-07T08:00:00", "printer_id": "p1",
            "printer_name": "CC2", "filename": "kunde-ordre.gcode", "filament_mm": 4144.5, "filament_g": 12.4,
            "print_time_s": 3600, "end_state": "cancelled", "stop_reason": "filament_runout", "initiated_by": "printer",
            "material": "PETG", "vendor": "Elegoo", "snapshot": False, "future_field": {"x": 1},
            "spools": [{"id": 2, "g": 8.0}, {"id": 99, "g": 4.4}],
            "pauses": [{"since": "2026-10-07T08:30:00", "until": "2026-10-07T08:33:00", "duration_s": 180,
                        "initiated_by": "spooler", "category": "user"}]}


def test_readable_texts_sit_next_to_the_raw_codes():
    import stats
    e = stats.public_entry(_full_entry())
    assert e["result"] == "cancelled" and e["result_label"] == "Stopped"
    assert e["cause"]["category"] == "filament_runout" and e["cause"]["category_label"] == "Filament runout"
    assert e["cause"]["initiated_by"] == "printer" and e["cause"]["initiated_by_label"] == "The printer itself"
    assert e["cause"]["text"] == "Filament runout"
    p = e["pauses"][0]
    assert p["duration_s"] == 180 and p["category_label"] == "Stopped by the user" and p["initiated_by_label"] == "Spooler"
    assert e["filament_mm"] == 4144.5 and e["filament_m"] == 4.144


def test_a_planned_pause_reads_as_gcode_in_the_external_api():
    import stats
    e = stats.public_entry({"id": A, "timestamp": "2026-12-07T04:00:00", "end_state": "cancelled",
                            "pauses": [{"since": "2026-12-07T01:27:17", "until": "2026-12-07T01:32:27",
                                        "duration_s": 310, "category": "unknown", "initiated_by": "gcode"}]})
    assert e["pauses"][0]["initiated_by"] == "gcode"
    assert e["pauses"][0]["initiated_by_label"] == "Planned in the g-code"


def test_error_cause_text_includes_message_and_code():
    import stats
    e = stats.public_entry({"id": B, "timestamp": "2026-10-05T10:00:00", "end_state": "error",
                            "error_message": "Hotend isn't heating", "error_code": "103"})
    assert e["cause"]["text"] == "Hotend isn't heating (code 103)"
    assert stats.public_entry({"id": B, "timestamp": "x", "end_state": "complete"})["cause"] is None


def test_spool_names_come_from_spoolman_and_missing_ones_are_null(history):
    import stats
    index = {2: {"name": "Elegoo PETG Pro", "material": "PETG", "vendor": "Elegoo", "color_hex": "FF0000"}}
    e = stats.public_entry(_full_entry(), spool_index=index)
    assert e["spools"][0] == {"id": 2, "g": 8.0, "name": "Elegoo PETG Pro", "material": "PETG",
                              "vendor": "Elegoo", "color_hex": "FF0000"}
    assert e["spools"][1]["id"] == 99 and e["spools"][1]["name"] is None and e["spools"][1]["g"] == 4.4


def test_api_looks_up_spool_names(history, monkeypatch):
    enable()
    persistence.update_history_entry(A, {"spools": [{"id": 5, "g": 12.4}]})
    monkeypatch.setattr(http_external, "get_spool_index", lambda: {5: {"name": "Elegoo PETG", "material": "PETG",
                                                                      "vendor": "Elegoo", "color_hex": None}})
    key, _ = api_tokens.create("x", "read")
    item = jcall("GET", f"/api/external/v1/history/{A}", key)[1]
    assert item["spools"][0]["name"] == "Elegoo PETG"


def test_raw_includes_every_stored_field_on_request(history):
    enable()
    persistence.update_history_entry(A, {"future_field": {"x": 1}})
    key, _ = api_tokens.create("x", "read")
    assert "raw" not in jcall("GET", f"/api/external/v1/history/{A}", key)[1]
    raw = jcall("GET", f"/api/external/v1/history/{A}?include=raw", key)[1]["raw"]
    assert raw["future_field"] == {"x": 1} and raw["snapshot"] is True and raw["id"] == A
    items = jcall("GET", "/api/external/v1/history?include=raw", key)[1]["items"]
    assert all("raw" in i for i in items)


def test_new_since_last_sync_oldest_first(history):
    enable()
    key, _ = api_tokens.create("x", "read")
    d = jcall("GET", "/api/external/v1/history?ended_after=2026-10-05T10:00:00&order=asc", key)[1]
    assert [i["id"] for i in d["items"]] == [B, A]                 # inclusive: same-second prints are not skipped
    d = jcall("GET", "/api/external/v1/history?order=asc", key)[1]
    assert [i["id"] for i in d["items"]] == [B, A]
    assert jcall("GET", "/api/external/v1/history?ended_after=2026-10-06", key)[1]["total"] == 1
    assert jcall("GET", "/api/external/v1/history?ended_after=banana", key)[0] == 400
    assert jcall("GET", "/api/external/v1/history?order=sideways", key)[0] == 400


def test_restricted_key_rejects_bad_bounds_even_for_a_hidden_printer(history):
    enable()
    key, _ = api_tokens.create("x", "read", printers=["p1"])
    assert jcall("GET", "/api/external/v1/history?printer=p2&from=banana", key)[0] == 400
    assert jcall("GET", "/api/external/v1/stats?printer=p2&from=banana", key)[0] == 400


def test_unreadable_from_and_to_bounds_are_rejected(history, monkeypatch):
    enable()
    key, _ = api_tokens.create("x", "read")
    assert jcall("GET", "/api/external/v1/history?from=banana", key)[0] == 400
    assert jcall("GET", "/api/external/v1/history?to=banana", key)[0] == 400
    assert jcall("GET", "/api/external/v1/stats?from=banana", key)[0] == 400
    monkeypatch.setattr("auth.AUTH_ENABLED", False)
    assert call("GET", "/api/stats?from=banana")[0] == 400
    assert call("GET", "/api/history.csv?to=banana")[0] == 400


def test_two_prints_ending_in_the_same_second_are_both_returned(history):
    enable()
    persistence.append_history({"id": C, "timestamp": "2026-10-05T10:00:00", "printer_id": "p1",
                                "filename": "same-second.gcode", "end_state": "complete"})
    key, _ = api_tokens.create("x", "read")
    d = jcall("GET", "/api/external/v1/history?ended_after=2026-10-05T10:00:00&order=asc", key)[1]
    assert [i["id"] for i in d["items"]] == [B, C, A]              # tie-break is the stable print id


def test_history_page_decodes_only_the_requested_page(history, monkeypatch):
    import store
    seen = []
    real = store._decode_history

    def spy(rows):
        seen.append(len(rows))
        return real(rows)

    monkeypatch.setattr(store, "_decode_history", spy)
    enable()
    key, _ = api_tokens.create("x", "read")
    s, d = jcall("GET", "/api/external/v1/history?limit=1&offset=1", key)
    assert s == 200 and d["total"] == 2 and [i["id"] for i in d["items"]] == [B]
    assert seen == [1]


def test_printers_list_has_no_secrets(history, monkeypatch):
    enable()
    from printers.cc1 import CC1Connection
    p = CC1Connection("pid1", "10.9.9.9", "Bench", access_code="s3cret")
    monkeypatch.setattr(http_handler.state, "printers", {"pid1": p})
    key, _ = api_tokens.create("x", "read")
    s, hdrs, body = call("GET", "/api/external/v1/printers", key)
    d = json.loads(body)
    assert s == 200 and d["items"][0]["id"] == "pid1" and d["items"][0]["name"] == "Bench"
    assert b"s3cret" not in body and b"10.9.9.9" not in body


def test_printers_carry_the_tray_spool_inventory(history, monkeypatch):
    enable()
    from printers.cc1 import CC1Connection
    p = CC1Connection("pid1", "10.9.9.9", "Bench")
    monkeypatch.setattr(http_handler.state, "printers", {"pid1": p})
    monkeypatch.setattr(http_handler.state, "tray_spools", {"pid1": [{
        "tray_id": 0, "spool_id": 7, "name": "Elegoo PETG Pro", "vendor": "Elegoo",
        "material": "PETG", "color_hex": "#FF0000", "remaining_g": 250.0,
        "total_g": 1000.0, "remaining_pct": 25, "archived": False,
        "link_status": "ok", "stale": False,
    }]})
    key, _ = api_tokens.create("x", "read")

    d = jcall("GET", "/api/external/v1/printers", key)[1]

    tray = d["items"][0]["trays"][0]
    assert tray["tray_id"] == 0 and tray["spool_id"] == 7
    assert tray["name"] == "Elegoo PETG Pro"
    assert tray["material"] == "PETG" and tray["vendor"] == "Elegoo"
    assert tray["color_hex"] == "#FF0000"
    assert tray["remaining_g"] == 250.0 and tray["total_g"] == 1000.0
    assert tray["remaining_pct"] == 25
    assert tray["archived"] is False and tray["stale"] is False
    assert tray["status"] == "ok"


def test_printers_carry_the_offline_reason(history, monkeypatch):
    enable()
    from printers.cc1 import CC1Connection
    p = CC1Connection("pid1", "10.9.9.9", "Bench")
    p.offline_reason = "refused"
    p.offline_since = 1_760_000_000.0
    p.connected = True
    monkeypatch.setattr(http_handler.state, "printers", {"pid1": p})
    key, _ = api_tokens.create("x", "read")

    item = jcall("GET", "/api/external/v1/printers", key)[1]["items"][0]
    assert item["offline_reason"] is None and item["offline_since"] is None

    p.connected = False
    item = jcall("GET", "/api/external/v1/printers", key)[1]["items"][0]
    assert item["offline_reason"] == "refused" and item["offline_since"] == 1_760_000_000.0


def test_printers_carry_the_slicers_pauses(history, monkeypatch):
    enable()
    from printers.cc1 import CC1Connection
    import gcode
    p = CC1Connection("pid1", "10.9.9.9", "Bench")
    p.status = {"PrintInfo": {"Filename": "box.gcode"}}
    monkeypatch.setattr(http_handler.state, "printers", {"pid1": p})
    monkeypatch.setattr(gcode, "cached_meta", lambda name: {
        "layers": 40, "pauses": [{"line": 10, "layer": 26, "z": "5.2", "pct": 29.0}]})
    key, _ = api_tokens.create("x", "read")

    item = jcall("GET", "/api/external/v1/printers", key)[1]["items"][0]

    assert item["gcode_pauses"] == [{"layer": 26, "z": "5.2", "pct": 29.0}]
    assert item["gcode_layers"] == 40


def test_printers_have_no_pauses_without_slicer_metadata(history, monkeypatch):
    enable()
    from printers.cc1 import CC1Connection
    import gcode
    p = CC1Connection("pid1", "10.9.9.9", "Bench")
    p.status = {"PrintInfo": {"Filename": "slicer-direct.gcode"}}
    monkeypatch.setattr(http_handler.state, "printers", {"pid1": p})
    monkeypatch.setattr(gcode, "cached_meta", lambda name: {})
    key, _ = api_tokens.create("x", "read")

    item = jcall("GET", "/api/external/v1/printers", key)[1]["items"][0]

    assert item["gcode_pauses"] == [] and item["gcode_layers"] is None


def test_list_and_single_have_the_same_shape(history):
    enable()
    key, _ = api_tokens.create("x", "read")
    listed = jcall("GET", "/api/external/v1/history", key)[1]["items"][0]
    single = jcall("GET", f"/api/external/v1/history/{listed['id']}", key)[1]
    assert listed == single


# ── scopes are the permission keys (#185) ───────────────────────────────────

A_KEY = "spl_" + "k" * 43


def _stored_key(tmp_path, **record):
    """Write one key record straight into api_tokens.json: a key made before
    3.0 (scope name only) or one with a custom scope set."""
    base = {"id": "custom", "name": "custom", "hash": api_tokens._hash(A_KEY),
            "hint": "spl_kkkk…", "created": "2026-12-14T10:00:00", "last_used": None}
    base.update(record)
    (tmp_path / "api_tokens.json").write_text(json.dumps([base]))
    return A_KEY


def test_a_key_made_before_scopes_expands_on_read_and_is_not_rewritten(tmp_path):
    _stored_key(tmp_path, scope="write")
    before = (tmp_path / "api_tokens.json").read_text()

    token = api_tokens.list_tokens()[0]

    assert token["scopes"] == ["view", "history.edit", "print.request"]
    assert token["scope"] == "write"
    assert (tmp_path / "api_tokens.json").read_text() == before


def test_a_new_key_stores_the_permission_keys(tmp_path):
    _, rec = api_tokens.create("writer", "write")

    stored = json.loads((tmp_path / "api_tokens.json").read_text())[0]
    assert stored["scopes"] == ["view", "history.edit", "print.request"]
    assert "scope" not in stored                    # the name is derived for display
    assert rec["scope"] == "write" and rec["scopes"] == stored["scopes"]


def test_an_unknown_stored_scope_opens_nothing(history, tmp_path):
    enable()
    key = _stored_key(tmp_path, scope="superuser")

    assert api_tokens.list_tokens()[0]["scopes"] == []
    assert jcall("GET", "/api/external/v1/history", key)[0] == 403
    assert jcall("PATCH", f"/api/external/v1/history/{A}", key, {"reference": "9"})[0] == 403


def test_a_key_with_only_history_edit_changes_the_reference_but_cannot_read(history, tmp_path):
    enable()
    key = _stored_key(tmp_path, scopes=["history.edit"])

    assert jcall("PATCH", f"/api/external/v1/history/{A}", key, {"reference": "9"})[0] == 200
    assert persistence.get_history_entry(A)["reference"] == "9"
    assert jcall("GET", "/api/external/v1/history", key)[0] == 403
    assert jcall("GET", "/api/external/v1", key)[0] == 403


def test_a_key_with_only_view_reads_but_cannot_change(history, tmp_path):
    enable()
    key = _stored_key(tmp_path, scopes=["view"])

    assert jcall("GET", "/api/external/v1/history", key)[0] == 200
    assert jcall("PATCH", f"/api/external/v1/history/{A}", key, {"reference": "9"})[0] == 403


def test_a_moonraker_keys_scope_expands_to_upload_and_start(tmp_path):
    # #287 (2.5 line) stores "print.start"; the expansion must survive dev -> v3.
    serial = _stored_key(tmp_path, scope="print.start")

    token = api_tokens.list_tokens()[0]
    assert token["scopes"] == ["print.queue", "print.start"]
    assert token["scope"] == "print.start"
    assert api_tokens.has_scope(token, "print.queue") and api_tokens.has_scope(token, "print.start")
    assert not api_tokens.has_scope(token, "view")


def test_the_key_scope_still_reads_as_the_name_it_was_made_with(history):
    enable()
    key, _ = api_tokens.create("dashboard", "read")
    assert jcall("GET", "/api/external/v1", key)[1]["scope"] == "read"


def test_a_one_job_key_keeps_its_message_on_every_method(history):
    enable()
    asker, _ = api_tokens.create("asker", "requests")
    slicer, _ = api_tokens.create("slicer", "upload")
    cases = ((asker, "This key can only ask for prints"),
             (slicer, "This key can only send files to the queue"))
    for key, message in cases:
        for method, path, body in (("GET", "/api/external/v1/history", None),
                                   ("POST", "/api/external/v1/history", None),
                                   ("PATCH", f"/api/external/v1/history/{A}", {"reference": "9"})):
            status, data = jcall(method, path, key, body)
            assert (status, data["error"]) == (403, message), (method, path)
