"""Print requests: who may ask, who sees what, the board's actions, following
the linked queue job, files, and who gets told."""

import io
import json

import pytest

import auth
import features
import http_handler
import job_queue
import notify
import print_requests
from notify import push
import users


@pytest.fixture(autouse=True)
def login_on(monkeypatch):
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)
    monkeypatch.setattr(http_handler, "AUTH_ENABLED", True, raising=False)
    auth._sessions.clear()
    users.ensure_initialised()
    features.set_enabled("print_requests", True)
    yield
    auth._sessions.clear()


@pytest.fixture
def told(monkeypatch):
    """What would have been sent: ("all", Notification) and ("user", name, Notification)."""
    out = []
    monkeypatch.setattr(notify, "notify", lambda n: out.append(("all", n)) or True)
    monkeypatch.setattr(notify, "notify_user", lambda u, n: out.append(("user", u, n)) or True)
    return out


@pytest.fixture
def people():
    users.create_user("polly", "secret1", "admin")
    users.create_user("kid", "secret1", "family")
    users.create_user("cousin", "secret1", "family")
    users.create_user("gran", "secret1", "viewer")
    return {u: auth._create_session(u) for u in ("polly", "kid", "cousin", "gran")}


def _call(method, path, cookie=None, body=None, raw=None):
    h = object.__new__(http_handler.SPHandler)
    h.command, h.path, h.request_version, h.requestline = method, path, "HTTP/1.1", f"{method} {path} HTTP/1.1"
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
    hdrs = {"Content-Length": str(len(data))}
    if cookie:
        hdrs["Cookie"] = f"{auth.SESSION_COOKIE}={cookie}"
    h.headers = type("H", (dict,), {"get": lambda self, k, d=None: dict.get(self, k, d)})(hdrs)
    h.client_address = ("10.0.0.9", 1234)
    h.rfile, h.wfile = io.BytesIO(data), io.BytesIO()
    h.server = type("S", (), {})()
    getattr(h, f"do_{method}")()
    out = h.wfile.getvalue()
    head, _, payload = out.partition(b"\r\n\r\n")
    status = int(out.split(b" ")[1]) if out else 0
    try:
        return status, json.loads(payload)
    except Exception:
        return status, (head, payload)


def _ask(cookie, **body):
    body.setdefault("title", "Cutlery box")
    return _call("POST", "/api/requests", cookie, body)


def _job(tmp_path, name="box.gcode", quantity=1):
    f = tmp_path / name
    f.write_text("; generated\nG28\n")
    return job_queue.add_job(f, name, {"quantity": quantity})


# ── who may ask, who sees what ───────────────────────────────────────────────

def test_family_role_exists_with_view_and_request():
    users.create_user("kid", "secret1", "family")
    assert users.permissions_for("kid") == {"view", "print.request"}


def test_family_role_is_added_once_to_an_existing_setup():
    data = users._load()
    data["roles"].pop("family")
    data.pop("family_role_added")
    users._save(data)
    users.ensure_initialised()
    assert "family" in users._load()["roles"]
    # deleted again by the admin: stays deleted
    data = users._load()
    data["roles"].pop("family")
    users._save(data)
    users.ensure_initialised()
    assert "family" not in users._load()["roles"]


def test_family_asks_and_sees_only_their_own(people, told):
    status, data = _ask(people["kid"], link="https://www.printables.com/model/1", note="red please",
                        colour="Red", quantity=2, notify=True)
    assert status == 200
    req = data["request"]
    assert req["owner"] == "kid" and req["stage"] == "new" and req["quantity"] == 2
    _ask(people["cousin"], title="Dragon")

    status, data = _call("GET", "/api/requests", people["kid"])
    assert status == 200 and data["manage"] is False
    assert [r["title"] for r in data["requests"]] == ["Cutlery box"]

    status, data = _call("GET", "/api/requests", people["polly"])
    assert data["manage"] is True and {r["title"] for r in data["requests"]} == {"Cutlery box", "Dragon"}


def test_without_the_permission_you_cant_ask_or_look(people, told):
    assert _ask(people["gran"])[0] == 403
    assert _call("GET", "/api/requests", people["gran"])[0] == 403


def test_someone_elses_request_looks_missing(people, told):
    rid = _ask(people["kid"])[1]["request"]["id"]
    assert _call("PATCH", f"/api/requests/{rid}", people["cousin"], {"note": "mine now"})[0] == 404
    assert _call("DELETE", f"/api/requests/{rid}", people["cousin"])[0] == 404


def test_feature_off_means_no_requests(people, told):
    features.set_enabled("print_requests", False)
    assert _ask(people["kid"])[0] == 403


def test_bad_input_is_refused(people, told):
    assert _ask(people["kid"], title="")[0] == 400
    assert _ask(people["kid"], link="javascript:alert(1)")[0] == 400
    assert _ask(people["kid"], quantity=0)[0] == 400
    assert _ask(people["kid"], note="x" * 5000)[0] == 400


# ── the board ────────────────────────────────────────────────────────────────

def test_only_managers_move_requests(people, told):
    rid = _ask(people["kid"])[1]["request"]["id"]
    status, data = _call("PATCH", f"/api/requests/{rid}", people["kid"], {"action": "approve"})
    assert status == 403 and data["need"] == "requests.manage"
    status, data = _call("PATCH", f"/api/requests/{rid}", people["polly"],
                         {"action": "approve", "reply": "Tomorrow!"})
    assert status == 200 and data["request"]["stage"] == "approved" and data["request"]["reply"] == "Tomorrow!"


def test_owner_can_edit_while_new_then_only_the_notify_choice(people, told):
    rid = _ask(people["kid"])[1]["request"]["id"]
    assert _call("PATCH", f"/api/requests/{rid}", people["kid"], {"note": "blue after all"})[0] == 200
    _call("PATCH", f"/api/requests/{rid}", people["polly"], {"action": "approve"})
    assert _call("PATCH", f"/api/requests/{rid}", people["kid"], {"note": "green?"})[0] == 400
    status, data = _call("PATCH", f"/api/requests/{rid}", people["kid"], {"notify": True})
    assert status == 200 and data["request"]["notify"] is True


def test_owner_withdraws_only_while_new_or_declined(people, told):
    rid = _ask(people["kid"])[1]["request"]["id"]
    _call("PATCH", f"/api/requests/{rid}", people["polly"], {"action": "approve"})
    assert _call("DELETE", f"/api/requests/{rid}", people["kid"])[0] == 400
    _call("PATCH", f"/api/requests/{rid}", people["polly"], {"action": "decline", "reply": "Too big"})
    assert _call("DELETE", f"/api/requests/{rid}", people["kid"])[0] == 200
    assert print_requests.get_request(rid) is None


def test_decline_and_reopen(people, told):
    rid = _ask(people["kid"])[1]["request"]["id"]
    data = _call("PATCH", f"/api/requests/{rid}", people["polly"], {"action": "decline", "reply": "No"})[1]
    assert data["request"]["stage"] == "declined"
    data = _call("PATCH", f"/api/requests/{rid}", people["polly"], {"action": "reopen"})[1]
    assert data["request"]["stage"] == "new"
    assert [h["stage"] for h in data["request"]["history"]] == ["new", "declined", "new"]


def test_unknown_action(people, told):
    rid = _ask(people["kid"])[1]["request"]["id"]
    assert _call("PATCH", f"/api/requests/{rid}", people["polly"], {"action": "explode"})[0] == 400


# ── following the queue job ──────────────────────────────────────────────────

def test_linked_request_follows_its_job(people, told, tmp_path):
    rid = _ask(people["kid"], notify=True)[1]["request"]["id"]
    job = _job(tmp_path)
    data = _call("PATCH", f"/api/requests/{rid}", people["polly"], {"action": "link", "job_id": job["id"]})[1]
    assert data["request"]["stage"] == "queued" and data["request"]["job"]["filename"] == "box.gcode"

    jobs = job_queue._load()
    jobs[0].update(status="printing", assigned_printer_id="p1")
    job_queue._save(jobs)
    print_requests.sync()
    assert print_requests.get_request(rid)["stage"] == "printing"

    jobs[0]["status"] = "done"
    job_queue._save(jobs)
    print_requests.sync()
    req = print_requests.get_request(rid)
    assert req["stage"] == "done"
    assert [h["stage"] for h in req["history"]] == ["new", "queued", "printing", "done"]
    assert [n[2].extra["stage"] for n in told if n[0] == "user"] == ["queued", "printing", "done"]
    assert all(n[1] == "kid" for n in told if n[0] == "user")


def test_copies_keep_the_request_printing_until_the_last_is_done(people, told, tmp_path):
    rid = _ask(people["kid"])[1]["request"]["id"]
    job = _job(tmp_path, quantity=2)
    _call("PATCH", f"/api/requests/{rid}", people["polly"], {"action": "link", "job_id": job["id"]})
    jobs = job_queue._load()
    jobs[0]["quantity"] = 1                   # one copy split off and finished, one left waiting
    jobs.insert(0, dict(jobs[0], id="run1", run_of=job["id"], status="done"))
    job_queue._save(jobs)
    print_requests.sync()
    assert print_requests.get_request(rid)["stage"] == "queued"


def test_a_failed_or_removed_job_puts_it_back_to_approved(people, told, tmp_path):
    rid = _ask(people["kid"])[1]["request"]["id"]
    job = _job(tmp_path)
    _call("PATCH", f"/api/requests/{rid}", people["polly"], {"action": "link", "job_id": job["id"]})
    jobs = job_queue._load()
    jobs[0]["status"] = "error"
    job_queue._save(jobs)
    print_requests.sync()
    req = print_requests.get_request(rid)
    assert req["stage"] == "approved" and req["history"][-1]["note"] == "The print failed."
    job_queue.delete_job(job["id"])
    view = print_requests.list_requests()[0]
    assert view["stage"] == "approved" and view["problem"] == "The queue job was removed."


def test_a_job_can_only_be_linked_to_one_request(people, told, tmp_path):
    a = _ask(people["kid"])[1]["request"]["id"]
    b = _ask(people["cousin"], title="Dragon")[1]["request"]["id"]
    job = _job(tmp_path)
    assert _call("PATCH", f"/api/requests/{a}", people["polly"], {"action": "link", "job_id": job["id"]})[0] == 200
    assert _call("PATCH", f"/api/requests/{b}", people["polly"], {"action": "link", "job_id": job["id"]})[0] == 400
    assert _call("PATCH", f"/api/requests/{b}", people["polly"], {"action": "link", "job_id": "nope"})[0] == 400


def test_marked_done_by_hand(people, told):
    rid = _ask(people["kid"])[1]["request"]["id"]
    data = _call("PATCH", f"/api/requests/{rid}", people["polly"], {"action": "done"})[1]
    assert data["request"]["stage"] == "done"


# ── who gets told ────────────────────────────────────────────────────────────

def test_a_new_request_is_announced_to_managers_only(people, told):
    _ask(people["kid"], title="Dragon", note="for my room")
    (kind, n), = told
    assert kind == "all" and n.event == "request_new" and n.audience == "requests.manage"
    assert "kid" in n.title and "Dragon" in n.body


def test_the_requester_is_only_told_when_they_asked(people, told):
    rid = _ask(people["kid"])[1]["request"]["id"]
    _call("PATCH", f"/api/requests/{rid}", people["polly"], {"action": "approve"})
    assert not [n for n in told if n[0] == "user"]
    _call("PATCH", f"/api/requests/{rid}", people["kid"], {"notify": True})
    _call("PATCH", f"/api/requests/{rid}", people["polly"], {"action": "done"})
    (_, who, n), = [n for n in told if n[0] == "user"]
    assert who == "kid" and "is done" in n.title


def test_push_audience_skips_users_without_the_permission(people):
    shared = {"requests": {"enabled": True}}
    assert push._may_receive("polly", "requests", "", shared, "requests.manage") is True
    assert push._may_receive("kid", "requests", "", shared, "requests.manage") is False


# ── files ────────────────────────────────────────────────────────────────────

def test_files_up_and_down(people, told):
    rid = _ask(people["kid"])[1]["request"]["id"]
    status, data = _call("POST", f"/api/requests/{rid}/files?name=box.stl", people["kid"], raw=b"solid box")
    assert status == 200 and data["request"]["files"] == [{"name": "box.stl", "size": 9}]
    status, data = _call("POST", f"/api/requests/{rid}/files?name=box.stl", people["kid"], raw=b"solid two")
    assert data["request"]["files"][1]["name"] == "box (2).stl"

    status, (head, body) = _call("GET", f"/api/requests/{rid}/files/box.stl", people["polly"])
    assert status == 200 and body == b"solid box" and b"attachment" in head
    assert _call("GET", f"/api/requests/{rid}/files/box.stl", people["cousin"])[0] == 404
    assert _call("GET", f"/api/requests/{rid}/files/..%2Frequests.json", people["kid"])[0] == 404


def test_pictures_are_shown_inline(people, told):
    rid = _ask(people["kid"])[1]["request"]["id"]
    _call("POST", f"/api/requests/{rid}/files?name=idea.png", people["kid"], raw=b"\x89PNG fake")
    status, (head, _) = _call("GET", f"/api/requests/{rid}/files/idea.png", people["kid"])
    assert b"image/png" in head and b"inline" in head and b"nosniff" in head


def test_only_model_and_picture_files(people, told):
    rid = _ask(people["kid"])[1]["request"]["id"]
    assert _call("POST", f"/api/requests/{rid}/files?name=evil.html", people["kid"], raw=b"<script>")[0] == 400
    assert _call("POST", f"/api/requests/{rid}/files?name=run.sh", people["kid"], raw=b"rm")[0] == 400


def test_no_files_after_it_was_looked_at_or_past_the_limit(people, told):
    rid = _ask(people["kid"])[1]["request"]["id"]
    for n in range(print_requests.MAX_FILES):
        assert _call("POST", f"/api/requests/{rid}/files?name=p{n}.stl", people["kid"], raw=b"x")[0] == 200
    assert _call("POST", f"/api/requests/{rid}/files?name=more.stl", people["kid"], raw=b"x")[0] == 400
    other = _ask(people["kid"], title="Other")[1]["request"]["id"]
    _call("PATCH", f"/api/requests/{other}", people["polly"], {"action": "approve"})
    assert _call("POST", f"/api/requests/{other}/files?name=late.stl", people["kid"], raw=b"x")[0] == 400


def test_deleting_removes_the_files(people, told, tmp_path):
    rid = _ask(people["kid"])[1]["request"]["id"]
    _call("POST", f"/api/requests/{rid}/files?name=box.stl", people["kid"], raw=b"solid")
    assert (tmp_path / "requests" / rid / "box.stl").exists()
    _call("DELETE", f"/api/requests/{rid}", people["polly"])
    assert not (tmp_path / "requests" / rid).exists()
