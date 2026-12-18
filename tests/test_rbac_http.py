"""HTTP-level checks for RBAC: the permission gate, the users/roles admin API,
auth-status exposing the caller's role, and job-cancel ownership."""

import io
import json

import pytest

import auth
import http_admin
import http_handler
import job_queue
import users


@pytest.fixture(autouse=True)
def login_on(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", True, raising=False)
    auth._sessions.clear()
    users.ensure_initialised()
    yield
    auth._sessions.clear()


def _session(username: str) -> str:
    return auth._create_session(username)


def _call(method, path, cookie=None, body=None):
    h = object.__new__(http_handler.SPHandler)
    h.command, h.path, h.request_version, h.requestline = method, path, "HTTP/1.1", f"{method} {path} HTTP/1.1"
    raw = json.dumps(body).encode() if body is not None else b""
    hdrs = {"Content-Length": str(len(raw))}
    if cookie:
        hdrs["Cookie"] = f"{auth.SESSION_COOKIE}={cookie}"
    h.headers = type("H", (dict,), {"get": lambda self, k, d=None: dict.get(self, k, d)})(hdrs)
    h.client_address = ("10.0.0.9", 1234)
    h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
    h.server = type("S", (), {})()
    getattr(h, f"do_{method}")()
    out = h.wfile.getvalue()
    _, _, payload = out.partition(b"\r\n\r\n")
    status = int(out.split(b" ")[1]) if out else 0
    try:
        data = json.loads(payload)
    except Exception:
        data = None
    return status, data


@pytest.fixture
def people():
    users.create_user("boss", "secret1", "admin")
    users.create_user("kid", "secret1", "operator")
    users.create_user("gran", "secret1", "viewer")
    return {"boss": _session("boss"), "kid": _session("kid"), "gran": _session("gran")}


# ── the permission gate ──────────────────────────────────────────────────────

def test_users_endpoint_requires_users_manage(people):
    status, data = _call("GET", "/api/users", people["boss"])
    assert status == 200 and any(u["username"] == "kid" for u in data["users"])

    status, data = _call("GET", "/api/users", people["kid"])
    assert status == 403 and data["need"] == "users.manage"

    status, _ = _call("GET", "/api/users", people["gran"])
    assert status == 403


def test_no_cookie_is_unauthorized():
    status, _ = _call("GET", "/api/users")
    assert status == 401


def test_auth_status_reports_role_and_permissions(people):
    import asyncio
    import httpx
    import transport
    async def go():
        app = transport.create_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as c:
            return await c.get("/api/auth-status",
                               headers={"Cookie": f"{auth.SESSION_COOKIE}={people['kid']}"})
    r = asyncio.run(go())
    data = r.json()
    assert r.status_code == 200
    assert data["user"] == "kid" and data["role"] == "operator"
    assert "print.start" in data["permissions"] and "users.manage" not in data["permissions"]


# ── users admin API ──────────────────────────────────────────────────────────

def test_admin_can_create_update_delete_user(people):
    status, data = _call("POST", "/api/users", people["boss"],
                         {"username": "newkid", "password": "secret1", "role": "viewer"})
    assert status == 200 and data["user"]["role"] == "viewer"

    status, _ = _call("PATCH", "/api/users/newkid", people["boss"], {"role": "operator"})
    assert status == 200 and users.get_user("newkid")["role"] == "operator"

    status, _ = _call("DELETE", "/api/users/newkid", people["boss"])
    assert status == 200 and users.get_user("newkid") is None


def test_non_admin_cannot_create_user(people):
    status, _ = _call("POST", "/api/users", people["kid"],
                      {"username": "x", "password": "secret1", "role": "viewer"})
    assert status == 403
    assert users.get_user("x") is None


def test_create_user_bad_input_is_400(people):
    status, data = _call("POST", "/api/users", people["boss"],
                         {"username": "ok", "password": "short", "role": "viewer"})
    assert status == 400 and "error" in data


# ── roles admin API ──────────────────────────────────────────────────────────

def test_admin_can_create_and_edit_roles(people):
    status, data = _call("GET", "/api/roles", people["boss"])
    assert status == 200
    keys = {p["key"] for p in data["permissions"]}
    assert "job.cancel_any" in keys and "users.manage" in keys

    status, _ = _call("POST", "/api/roles", people["boss"],
                      {"name": "printonly", "label": "Print only",
                       "permissions": ["view", "print.queue", "print.start"]})
    assert status == 200
    role = next(r for r in users.list_roles() if r["name"] == "printonly")
    assert set(role["permissions"]) == {"view", "print.queue", "print.start"}

    status, _ = _call("PATCH", "/api/roles/printonly", people["boss"], {"permissions": ["view"]})
    assert status == 200
    role = next(r for r in users.list_roles() if r["name"] == "printonly")
    assert role["permissions"] == ["view"]


def test_viewer_cannot_touch_roles(people):
    status, _ = _call("POST", "/api/roles", people["gran"],
                      {"name": "sneaky", "permissions": ["users.manage"]})
    assert status == 403
    assert all(r["name"] != "sneaky" for r in users.list_roles())


# ── job cancel ownership ─────────────────────────────────────────────────────

def _fake_job(owner):
    return {"id": "job1", "owner": owner, "status": "queued"}


def test_operator_can_cancel_own_job_only(people, monkeypatch):
    import features
    monkeypatch.setattr(http_admin, "job_queue", job_queue)
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)

    deleted = []
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _fake_job("kid"))
    monkeypatch.setattr(job_queue, "delete_job", lambda jid: deleted.append(jid))

    status, _ = _call("DELETE", "/api/queue/job1", people["kid"])
    assert status == 200 and deleted == ["job1"]


def test_operator_cannot_cancel_someone_elses_job(people, monkeypatch):
    import features
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _fake_job("boss"))
    monkeypatch.setattr(job_queue, "delete_job", lambda jid: (_ for _ in ()).throw(AssertionError("deleted")))

    status, data = _call("DELETE", "/api/queue/job1", people["kid"])
    assert status == 403 and data["need"] == "job.cancel_any"


def test_admin_can_cancel_anyones_job(people, monkeypatch):
    import features
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    deleted = []
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _fake_job("kid"))
    monkeypatch.setattr(job_queue, "delete_job", lambda jid: deleted.append(jid))

    status, _ = _call("DELETE", "/api/queue/job1", people["boss"])
    assert status == 200 and deleted == ["job1"]


def test_moving_a_job_in_the_queue_needs_queue_manage(people, monkeypatch):
    import features
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    moved = []
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _fake_job("kid"))
    monkeypatch.setattr(job_queue, "update_job", lambda jid, ch: moved.append((jid, ch)) or _fake_job("kid"))

    status, data = _call("PATCH", "/api/queue/job1", people["kid"], {"move": "up"})
    assert status == 403 and data["need"] == "queue.manage" and moved == []
    status, _ = _call("PATCH", "/api/queue/job1", people["boss"], {"move": "up"})
    assert status == 200 and moved == [("job1", {"move": "up"})]


def test_a_role_given_queue_manage_can_move_jobs(people, monkeypatch):
    import features
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _fake_job("kid"))
    monkeypatch.setattr(job_queue, "update_job", lambda jid, ch: _fake_job("kid"))
    users.create_role("lead", ["view", "queue.manage"], "Lead")
    users.create_user("lead1", "secret1", "lead")
    status, _ = _call("PATCH", "/api/queue/job1", _session("lead1"), {"move": "down"})
    assert status == 200


def test_the_owner_may_write_their_jobs_note_but_not_someone_elses(people, monkeypatch):
    import features
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    written = []
    owner = {"job1": "kid"}
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _fake_job(owner["job1"]))
    monkeypatch.setattr(job_queue, "update_job", lambda jid, ch: written.append(ch) or _fake_job("kid"))

    status, _ = _call("PATCH", "/api/queue/job1", people["kid"], {"note": "start after the flow test"})
    assert status == 200 and written == [{"note": "start after the flow test"}]
    owner["job1"] = "boss"
    status, _ = _call("PATCH", "/api/queue/job1", people["kid"], {"note": "mine now"})
    assert status == 403 and len(written) == 1
    status, _ = _call("PATCH", "/api/queue/job1", people["boss"], {"note": "fine"})
    assert status == 200


def test_the_owner_may_set_their_jobs_time_bounds_but_not_someone_elses(people, monkeypatch):
    import features
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    written = []
    owner = {"job1": "kid"}
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _fake_job(owner["job1"]))
    monkeypatch.setattr(job_queue, "update_job", lambda jid, ch: written.append(ch) or _fake_job("kid"))

    bounds = {"not_before": 2000000000, "finish_by": 2000003600}
    status, _ = _call("PATCH", "/api/queue/job1", people["kid"], bounds)
    assert status == 200 and written == [bounds]
    owner["job1"] = "boss"
    status, _ = _call("PATCH", "/api/queue/job1", people["kid"], {"finish_by": 2000007200})
    assert status == 403 and len(written) == 1
    status, _ = _call("PATCH", "/api/queue/job1", people["boss"], {"finish_by": 2000007200})
    assert status == 200


def test_the_owner_may_set_their_jobs_project_and_note_together(people, monkeypatch):
    import features
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    written = []
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _fake_job("kid"))
    monkeypatch.setattr(job_queue, "update_job", lambda jid, ch: written.append(ch) or _fake_job("kid"))
    status, _ = _call("PATCH", "/api/queue/job1", people["kid"], {"project": "Lego", "note": "blue"})
    assert status == 200 and written == [{"project": "Lego", "note": "blue"}]


@pytest.mark.parametrize("change", [{"move_to": 0}, {"printer_id": "p1"}])
def test_placing_a_job_or_tying_it_to_a_printer_needs_queue_manage(people, monkeypatch, change):
    import features
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _fake_job("kid"))
    monkeypatch.setattr(job_queue, "update_job", lambda jid, ch: _fake_job("kid"))
    status, data = _call("PATCH", "/api/queue/job1", people["kid"], change)
    assert status == 403 and data["need"] == "queue.manage"
    status, _ = _call("PATCH", "/api/queue/job1", people["boss"], change)
    assert status == 200


def test_a_note_does_not_sneak_a_move_past_the_permission_check(people, monkeypatch):
    import features
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _fake_job("kid"))
    monkeypatch.setattr(job_queue, "update_job", lambda jid, ch: (_ for _ in ()).throw(AssertionError("updated")))

    status, data = _call("PATCH", "/api/queue/job1", people["kid"], {"note": "x", "move": "up"})
    assert status == 403 and data["need"] == "queue.manage"


# ── the queue card edits the print once the print started (#240 step 2) ─────

def _linked_job(**over):
    job = {"id": "job1", "owner": "kid", "status": "done", "history_id": "h1",
           "assigned_printer_id": "p1"}
    job.update(over)
    return job


def test_a_linked_jobs_labels_are_edited_through_the_print(people, monkeypatch):
    import features
    import prints
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    monkeypatch.setattr(http_admin, "is_enabled", lambda *_: True)
    job = _linked_job()
    monkeypatch.setattr(job_queue, "get_job", lambda jid: job)
    monkeypatch.setattr(prints, "get", lambda pid: {"print_id": pid, "printer_id": "p1"})
    edited = []
    monkeypatch.setattr(prints, "edit",
                        lambda pid, fields: edited.append((pid, fields)) or {"print_id": pid,
                                                                             "printer_id": "p1"})
    monkeypatch.setattr(job_queue, "update_job",
                        lambda jid, ch: (_ for _ in ()).throw(AssertionError("queue write")))

    status, _ = _call("PATCH", "/api/queue/job1", people["kid"], {"result": "ok"})

    assert status == 200 and edited == [("h1", {"verdict": "ok"})]


def test_a_linked_job_edits_the_real_print(people, monkeypatch, tmp_path):
    import persistence
    import features
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    monkeypatch.setattr(http_admin, "is_enabled", lambda *_: True)
    path = tmp_path / "b.gcode"
    path.write_bytes(b"x" * 100)
    job = job_queue.add_job(path, "b.gcode", {"note": "old"})
    persistence.append_history({"id": "h1", "printer_id": "p1", "filename": "b.gcode",
                                "end_state": "complete", "queue_job_id": job["id"]})
    job_queue.link_print("h1", job["id"])

    status, _ = _call("PATCH", f"/api/queue/{job['id']}", people["boss"], {"result": "ok"})

    assert status == 200
    assert persistence.get_history_entry("h1")["verdict"] == "ok"
    assert job_queue.get_job(job["id"])["result"] == "ok"


def test_a_printing_job_is_edited_through_its_running_record(people, monkeypatch):
    import features
    import prints
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    monkeypatch.setattr(http_admin, "is_enabled", lambda *_: True)
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _linked_job(status="printing", history_id=None))
    monkeypatch.setattr(prints, "current", lambda pid: {"print_id": "h9", "job_id": "job1"})
    monkeypatch.setattr(prints, "get", lambda pid: {"print_id": pid, "printer_id": "p1"})
    edited = []
    monkeypatch.setattr(prints, "edit", lambda pid, fields: edited.append((pid, fields)))

    status, _ = _call("PATCH", "/api/queue/job1", people["kid"], {"note": "x"})

    assert status == 200 and edited == [("h9", {"note": "x"})]


def test_a_printing_job_the_printer_has_not_reported_yet_keeps_the_queue_path(people, monkeypatch):
    import features
    import prints
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    monkeypatch.setattr(http_admin, "is_enabled", lambda *_: True)
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _linked_job(status="printing", history_id=None))
    monkeypatch.setattr(prints, "current", lambda pid: None)
    written = []
    monkeypatch.setattr(job_queue, "update_job",
                        lambda jid, ch: written.append(ch) or _linked_job())

    status, _ = _call("PATCH", "/api/queue/job1", people["kid"], {"note": "x"})

    assert status == 200 and written == [{"note": "x"}]


def test_a_finished_job_is_edited_before_the_link_arrives(people, monkeypatch):
    """The print id from `print_started` closes the gap before `history_id`."""
    import features
    import prints
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    monkeypatch.setattr(http_admin, "is_enabled", lambda *_: True)
    monkeypatch.setattr(job_queue, "get_job",
                        lambda jid: _linked_job(status="done", history_id=None, print_id="h7"))
    monkeypatch.setattr(prints, "get", lambda pid: {"print_id": pid, "printer_id": "p1"})
    edited = []
    monkeypatch.setattr(prints, "edit", lambda pid, fields: edited.append((pid, fields)))

    status, _ = _call("PATCH", "/api/queue/job1", people["kid"], {"result": "ok"})

    assert status == 200 and edited == [("h7", {"verdict": "ok"})]


def test_a_job_without_a_print_yet_keeps_the_queue_permission_with_statistics_off(people, monkeypatch):
    """Ownership is by time: before the start event the queue's rule applies,
    and the print's feature gate is not consulted yet."""
    import features
    import prints
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    monkeypatch.setattr(http_admin, "is_enabled", lambda key: key != "statistics")
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _linked_job(status="printing", history_id=None))
    monkeypatch.setattr(prints, "current", lambda pid: None)
    written = []
    monkeypatch.setattr(job_queue, "update_job",
                        lambda jid, ch: written.append(ch) or _linked_job())
    monkeypatch.setattr(prints, "edit",
                        lambda pid, fields: (_ for _ in ()).throw(AssertionError("print edit")))

    status, _ = _call("PATCH", "/api/queue/job1", people["kid"], {"note": "x"})

    assert status == 200 and written == [{"note": "x"}]


def test_a_mixed_label_and_due_patch_on_a_print_is_a_clear_400(people, monkeypatch, tmp_path):
    import persistence
    import features
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    path = tmp_path / "a.gcode"
    path.write_bytes(b"x" * 100)
    job = job_queue.add_job(path, "a.gcode", {})
    persistence.append_history({"id": "h1", "printer_id": "p1", "filename": "a.gcode",
                                "end_state": "complete", "queue_job_id": job["id"]})
    job_queue.link_print("h1", job["id"])

    status, data = _call("PATCH", f"/api/queue/{job['id']}", people["boss"],
                         {"note": "x", "due": "2026-12-20T10:00"})

    assert status == 400 and "edit the print" in data["error"].lower()


def test_a_mixed_patch_before_the_link_is_also_a_400(people, monkeypatch):
    """`print_id` without `history_id` is still a started print."""
    import features
    import prints
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    monkeypatch.setattr(http_admin, "is_enabled", lambda *_: True)
    monkeypatch.setattr(job_queue, "get_job",
                        lambda jid: _linked_job(status="done", history_id=None, print_id="h7"))
    wrote = []
    monkeypatch.setattr(prints, "edit", lambda pid, fields: wrote.append(("edit", pid, fields)))
    monkeypatch.setattr(job_queue, "update_job", lambda jid, ch: wrote.append(("job", ch)))

    status, data = _call("PATCH", "/api/queue/job1", people["kid"],
                         {"note": "x", "due": "2026-12-20T10:00"})

    assert status == 400 and wrote == []


def test_a_linked_jobs_labels_need_history_edit(people, monkeypatch):
    import features
    import prints
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _linked_job())
    monkeypatch.setattr(prints, "get", lambda pid: {"print_id": pid, "printer_id": "p1"})
    edited = []
    monkeypatch.setattr(prints, "edit", lambda pid, fields: edited.append((pid, fields)))

    status, data = _call("PATCH", "/api/queue/job1", people["gran"], {"note": "x"})

    assert status == 403 and data["need"] == "history.edit" and edited == []


def test_an_operator_edits_a_linked_jobs_labels_without_the_statistics_feature(
        people, monkeypatch):
    """`history.edit` replaces the statistics gate on the print side (#185)."""
    import features
    import prints
    job_queue_off = {"statistics"}

    def enabled(key):
        return key not in job_queue_off
    monkeypatch.setattr(features, "is_enabled", enabled)
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _linked_job())
    monkeypatch.setattr(prints, "get", lambda pid: {"print_id": pid, "printer_id": "p1"})
    edited = []
    monkeypatch.setattr(prints, "edit",
                        lambda pid, fields: edited.append((pid, fields)) or {"print_id": pid})

    status, _ = _call("PATCH", "/api/queue/job1", people["kid"], {"note": "x"})

    assert status == 200 and edited == [("h1", {"note": "x"})]


def test_a_linked_job_on_a_hidden_printer_is_404(two_printers, monkeypatch):
    import features
    import prints
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    monkeypatch.setattr(http_admin, "is_enabled", lambda *_: True)
    monkeypatch.setattr(job_queue, "get_job", lambda jid: _linked_job(assigned_printer_id="p2"))
    monkeypatch.setattr(prints, "get", lambda pid: {"print_id": pid, "printer_id": "p2"})
    edited = []
    monkeypatch.setattr(prints, "edit", lambda pid, fields: edited.append((pid, fields)))
    worker = _restricted_user()

    status, _ = _call("PATCH", "/api/queue/job1", worker, {"note": "x"})

    assert status == 404 and edited == []


def test_a_viewer_cannot_edit_a_print_through_the_card(people, monkeypatch, tmp_path):
    """Once linked, the print side's `history.edit` decides (#185); a viewer
    has only `view`."""
    import persistence
    import features
    import prints
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    monkeypatch.setattr(http_admin, "is_enabled", lambda *_: True)
    path = tmp_path / "c.gcode"
    path.write_bytes(b"x" * 100)
    job = job_queue.add_job(path, "c.gcode", {})
    persistence.append_history({"id": "h1", "printer_id": "p1", "filename": "c.gcode",
                                "end_state": "complete", "queue_job_id": job["id"]})
    job_queue.link_print("h1", job["id"])
    edited = []
    monkeypatch.setattr(prints, "edit", lambda pid, fields: edited.append((pid, fields)))

    status, data = _call("PATCH", f"/api/queue/{job['id']}", people["gran"], {"result": "failed"})

    assert status == 403 and edited == [], data
    assert persistence.get_history_entry("h1").get("verdict") is None


def test_a_cancelled_jobs_print_is_still_checked_for_its_own_printer(two_printers, monkeypatch, tmp_path):
    """Cancelling clears the job's printer; the print keeps its own, and that is
    what visibility is checked against."""
    import persistence
    import features
    import prints
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    monkeypatch.setattr(http_admin, "is_enabled", lambda *_: True)
    path = tmp_path / "d.gcode"
    path.write_bytes(b"x" * 100)
    job = job_queue.add_job(path, "d.gcode", {})
    persistence.append_history({"id": "h2", "printer_id": "p2", "filename": "d.gcode",
                                "end_state": "cancelled", "queue_job_id": job["id"]})
    job_queue.link_print("h2", job["id"])
    job_queue.update_job(job["id"], {"status": "cancelled"})
    edited = []
    monkeypatch.setattr(prints, "edit", lambda pid, fields: edited.append((pid, fields)))
    worker = _restricted_user()

    status, data = _call("PATCH", f"/api/queue/{job['id']}", worker, {"note": "x"})

    assert status == 404 and edited == [], data
    assert persistence.get_history_entry("h2").get("note") is None


# ── printer visibility ───────────────────────────────────────────────────────

class _FakePrinter:
    def __init__(self, pid):
        self.id = pid
        self.name = pid
        self.camera_url = ""
        self.ip = f"192.0.2.{pid[-1]}"
        self.access_code = ""
        self.mainboard_id = f"SN-{pid}"
        self.attrs = {}
        self.status = {}

    def to_dict(self):
        return {"id": self.id, "name": self.name, "printer_type": "cc2",
                "connected": True, "state": "idle", "attrs": {}}

    def print_context(self):
        return {"print_id": None, "job_id": None, "started_at": None, "owner": None,
                "current_layer": None, "total_layers": None, "pauses": []}


@pytest.fixture
def two_printers(monkeypatch):
    import state
    monkeypatch.setattr(state, "printers", {"p1": _FakePrinter("p1"), "p2": _FakePrinter("p2")})


def _restricted_user():
    users.create_role("shopa", ["view", "print.start", "history.edit"], printers=["p1"])
    users.create_user("worker", "secret1", "shopa")
    return _session("worker")


def test_printers_list_is_filtered_by_visibility(two_printers):
    worker = _restricted_user()
    status, data = _call("GET", "/api/printers", worker)
    assert status == 200 and {p["id"] for p in data} == {"p1"}


def test_admin_sees_all_printers_over_http(two_printers):
    users.create_user("boss", "secret1", "admin")
    status, data = _call("GET", "/api/printers", _session("boss"))
    assert status == 200 and {p["id"] for p in data} == {"p1", "p2"}


def test_hidden_printer_camera_is_404(two_printers):
    worker = _restricted_user()
    status, _ = _call("GET", "/api/camera/p2", worker)
    assert status == 404


def _diagnostics(cookie, query=""):
    status, _, body = _raw_call("GET", f"/api/diagnostics{query}", cookie)
    return status, body.decode("utf-8")


def test_diagnostics_only_cover_visible_printers(two_printers):
    import diagnostics
    import records

    records.reset()
    diagnostics.record("print", "started", "Visible print", "p1")
    diagnostics.record("print", "started", "Hidden print", "p2")
    worker = _restricted_user()

    status, report = _diagnostics(worker)

    assert status == 200
    assert "Visible print" in report and "Hidden print" not in report
    assert "printer_1" in report and "p2" not in report


def test_diagnostics_for_a_hidden_printer_show_no_printers(two_printers):
    import diagnostics
    import records

    records.reset()
    diagnostics.record("print", "started", "Hidden print", "p2")
    worker = _restricted_user()

    status, report = _diagnostics(worker, "?printer=p2")

    assert status == 200
    assert "Hidden print" not in report
    assert "printer_1" not in report


def test_admin_diagnostics_cover_all_printers(two_printers):
    import diagnostics
    import records

    records.reset()
    diagnostics.record("print", "started", "Hidden print", "p2")
    users.create_user("boss", "secret1", "admin")

    status, report = _diagnostics(_session("boss"))

    assert status == 200
    assert "Hidden print" in report and "printer_2" in report


async def test_admin_diagnostics_include_the_plugin_status(two_printers, monkeypatch, tmp_path):
    from plugins import host as plugin_host

    root = tmp_path / "plugins"
    (root / "half").mkdir(parents=True)
    (root / "half" / "plugin.toml").write_text('id = "half"\n')
    host = plugin_host.PluginHost(root)
    await host.load_all()
    monkeypatch.setattr(plugin_host, "host", host)
    users.create_user("boss", "secret1", "admin")

    status, report = _diagnostics(_session("boss"))

    assert status == 200
    assert "== Plugins ==" in report and '"state": "refused"' in report
    assert "half/plugin.toml" in report and str(root) not in report
    assert "plugin/refused" in report


def test_diagnostics_hide_plugin_status_and_records_without_maintenance(two_printers, monkeypatch):
    import diagnostics
    import records
    from plugins import host as plugin_host

    records.reset()
    diagnostics.record("plugin", "load_failed", "example: could not read secret-part.gcode")
    monkeypatch.setattr(plugin_host.host, "status", lambda: {
        "plugins": [{"id": "example", "state": "disabled",
                     "error": "could not read secret-part.gcode"}],
        "refused": [],
    })
    worker = _restricted_user()

    status, report = _diagnostics(worker)

    assert status == 200
    assert "== Plugins ==" not in report
    assert "secret-part.gcode" not in report and "plugin/load_failed" not in report


def _seed_log_line():
    import diagnostics
    diagnostics._buffer.clear()
    diagnostics._buffer.append("12:00:00 printing secret-part.gcode now")


def test_diagnostics_log_tee_is_omitted_without_maintenance(two_printers):
    _seed_log_line()
    worker = _restricted_user()

    status, report = _diagnostics(worker)

    assert status == 200
    assert "secret-part.gcode" not in report
    assert "log lines omitted" in report


def test_admin_diagnostics_include_the_log_tee(two_printers):
    _seed_log_line()
    users.create_user("boss", "secret1", "admin")

    status, report = _diagnostics(_session("boss"))

    assert status == 200 and "secret-part.gcode" in report


def test_maintenance_permission_includes_the_log_tee_even_with_restricted_printers(two_printers):
    _seed_log_line()
    users.create_role("tech", ["view", "maintenance"], printers=["p1"])
    users.create_user("fixer", "secret1", "tech")

    status, report = _diagnostics(_session("fixer"))

    assert status == 200 and "secret-part.gcode" in report
    assert "p2" not in report          # printer visibility is still filtered
def _print_history(entry_id, printer_id, filename, owner=None):
    import persistence
    persistence.append_history({
        "id": entry_id, "timestamp": "2026-12-09T10:00:00", "printer_id": printer_id,
        "printer_name": printer_id, "filename": filename, "end_state": "complete",
        "filament_g": 1.0, "print_time_s": 60, "owner": owner,
    })


def test_history_lists_only_visible_printers(two_printers):
    import persistence
    _print_history("a" * 32, "p1", "mine.gcode")
    _print_history("b" * 32, "p2", "theirs.gcode")
    worker = _restricted_user()

    status, data = _call("GET", "/api/history", worker)
    users.create_user("boss", "secret1", "admin")
    admin_status, admin_data = _call("GET", "/api/history", _session("boss"))

    assert status == 200 and [e["filename"] for e in data] == ["mine.gcode"]
    assert admin_status == 200 and len(admin_data) == 2
    assert [e["filename"] for e in persistence.load_history()] == ["mine.gcode", "theirs.gcode"]


def test_the_me_stats_only_count_visible_printers(two_printers):
    _print_history("a" * 32, "p1", "mine.gcode", owner="worker")
    _print_history("b" * 32, "p2", "theirs.gcode", owner="worker")
    worker = _restricted_user()

    status, data = _call("GET", "/api/me", worker)

    assert status == 200 and data["stats"]["prints"] == 1


def test_stats_and_the_csv_only_count_visible_printers(two_printers):
    _print_history("a" * 32, "p1", "mine.gcode")
    _print_history("b" * 32, "p2", "theirs.gcode")
    worker = _restricted_user()

    status, data = _call("GET", "/api/stats?from=2026-01-01&to=2026-12-31", worker)
    status_csv, _, body = _raw_call("GET", "/api/history.csv?from=2026-01-01&to=2026-12-31", worker)
    status_export, _, exported = _raw_call("GET", "/api/history/export", worker)

    assert status == 200 and set(data["by_printer"]) == {"p1"}
    assert status_csv == 200 and b"mine.gcode" in body and b"theirs.gcode" not in body
    assert status_export == 200 and b"mine.gcode" in exported and b"theirs.gcode" not in exported


def test_stats_and_csv_refuse_a_hidden_printer_parameter(two_printers):
    _print_history("a" * 32, "p1", "mine.gcode")
    _print_history("b" * 32, "p2", "theirs.gcode")
    worker = _restricted_user()

    status, data = _call("GET", "/api/stats?from=2026-01-01&to=2026-12-31&printer=p2", worker)
    status_csv, _, body = _raw_call("GET", "/api/history.csv?from=2026-01-01&to=2026-12-31&printer=p2", worker)

    assert status == 200 and data["prints"] == 0 and data["by_printer"] == {}
    assert status_csv == 200 and b"mine.gcode" not in body and b"theirs.gcode" not in body


def test_a_hidden_prints_reference_cannot_be_changed(two_printers):
    import persistence
    _print_history("b" * 32, "p2", "theirs.gcode")
    worker = _restricted_user()

    status, _ = _call("PATCH", f"/api/history/{'b' * 32}", worker, {"reference": "1"})

    assert status == 404 and persistence.load_history()[0].get("reference") is None


def test_history_pictures_need_visibility_of_the_prints_printer(two_printers):
    import persistence
    _print_history("a" * 32, "p1", "mine.gcode")
    _print_history("b" * 32, "p2", "theirs.gcode")
    assert persistence.save_snapshot("a" * 32, b"mine")
    assert persistence.save_snapshot("b" * 32, b"theirs")
    worker = _restricted_user()

    status, _, body = _raw_call("GET", f"/api/snapshot/{'a' * 32}", worker)
    hidden, _, hidden_body = _raw_call("GET", f"/api/snapshot/{'b' * 32}", worker)

    assert status == 200 and body == b"mine"
    assert hidden == 404 and b"theirs" not in hidden_body


def test_the_thumbnail_of_a_hidden_printer_is_not_fetched(two_printers, monkeypatch):
    import http_proxy
    import state

    class _Connection:
        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            class _Response:
                status = 200

                def read(self, *args):
                    return b"png"

                def getheader(self, *args):
                    return "image/png"

            return _Response()

        def close(self):
            pass

    p2 = state.printers["p2"]
    p2.printer_type, p2.ip = "cc1", "192.0.2.20"
    monkeypatch.setattr(http_proxy.http.client, "HTTPConnection", lambda *a, **k: _Connection())
    worker = _restricted_user()

    status, _, _ = _raw_call("GET", "/api/thumbnail/p2/x.gcode", worker)

    assert status == 404


def test_per_user_printer_override_in_api(two_printers):
    users.create_user("boss", "secret1", "admin")
    boss = _session("boss")
    users.create_user("worker", "secret1", "viewer")   # viewer role sees all by default
    _call("PATCH", "/api/users/worker", boss, {"printers": ["p2"]})
    status, data = _call("GET", "/api/printers", _session("worker"))
    assert status == 200 and {p["id"] for p in data} == {"p2"}


# ── the queue's preview pictures ─────────────────────────────────────────────

def _raw_call(method, path, cookie=None):
    h = object.__new__(http_handler.SPHandler)
    h.command, h.path, h.request_version, h.requestline = method, path, "HTTP/1.1", f"{method} {path} HTTP/1.1"
    hdrs = {"Content-Length": "0"}
    if cookie:
        hdrs["Cookie"] = f"{auth.SESSION_COOKIE}={cookie}"
    h.headers = type("H", (dict,), {"get": lambda self, k, d=None: dict.get(self, k, d)})(hdrs)
    h.client_address = ("10.0.0.9", 1234)
    h.rfile, h.wfile = io.BytesIO(b""), io.BytesIO()
    h.server = type("S", (), {})()
    getattr(h, f"do_{method}")()
    head, _, body = h.wfile.getvalue().partition(b"\r\n\r\n")
    return int(head.split(b" ")[1]), head.decode("latin-1"), body


def test_queue_picture_needs_a_login_and_serves_the_png(people, tmp_path):
    import features
    features.set_enabled("job_queue", True)
    features.set_enabled("file_upload", True)
    job_id = "a" * 32
    job_queue.QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
    (job_queue.QUEUE_DIR / f"{job_id}.thumb.png").write_bytes(png)

    assert _raw_call("GET", f"/api/queue/{job_id}/thumbnail")[0] == 401
    status, head, body = _raw_call("GET", f"/api/queue/{job_id}/thumbnail", people["gran"])
    assert status == 200 and body == png and "Content-Type: image/png" in head
    assert _raw_call("GET", f"/api/queue/{'b' * 32}/thumbnail", people["gran"])[0] == 404
    assert _raw_call("GET", "/api/queue/..%2F..%2Fetc/thumbnail", people["gran"])[0] == 404
    features.set_enabled("job_queue", False)
    assert _raw_call("GET", f"/api/queue/{job_id}/thumbnail", people["gran"])[0] == 403


# ── the reference edit is a permission, not the statistics feature (#185) ───

def test_the_reference_edit_needs_history_edit_not_the_statistics_feature(people, monkeypatch):
    import persistence
    import features
    monkeypatch.setattr(features, "is_enabled", lambda *_: False)       # statistics off
    persistence.append_history({"id": "r1", "filename": "a.gcode", "end_state": "complete",
                                "timestamp": "2026-12-09T10:00:00"})

    status, data = _call("PATCH", "/api/history/r1", people["kid"], {"reference": " 42 "})

    assert status == 200 and data["reference"] == "42"
    assert persistence.get_history_entry("r1")["reference"] == "42"


def test_a_viewer_cannot_change_a_reference(people, monkeypatch):
    import persistence
    import features
    monkeypatch.setattr(features, "is_enabled", lambda *_: True)
    persistence.append_history({"id": "r2", "filename": "a.gcode", "end_state": "complete",
                                "timestamp": "2026-12-09T10:00:00", "reference": "1"})

    status, data = _call("PATCH", "/api/history/r2", people["gran"], {"reference": "2"})

    assert status == 403 and data["need"] == "history.edit"
    assert persistence.get_history_entry("r2")["reference"] == "1"
