"""
Print requests: someone who can't (or shouldn't) slice and queue g-code asks
for a print instead -- a link (Printables, Thingiverse ...) and/or a model
file or picture, a note, colour and how many.

Who does what
-------------
- "print.request": ask for prints and follow your own requests to the end.
- "requests.manage": see everyone's requests on the board, approve or decline
  them (with a short reply), and link an approved request to a queue job once
  it's sliced. From then on the request follows that job by itself.

Where a request is ("stage") is worked out, not stored by hand, once a job is
linked: the job (and the copies split off it for quantity > 1, "run_of") says
whether it's waiting in the queue, printing or done. A linked job that failed,
was cancelled or was removed puts the request back to "approved", so it shows
up again as something that still needs doing. sync() runs every few seconds,
records stage changes in the request's history, and tells the requester when
they asked to be told.

Layout: DATA_DIR/requests/requests.json (the list) and
DATA_DIR/requests/<request id>/<file> (the files sent with a request).
"""

import asyncio
import json
import logging
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import job_queue
import persistence
from features import is_enabled
from persistence import _atomic_write

log = logging.getLogger(__name__)

STAGES = ("new", "approved", "queued", "printing", "done", "declined")
# Kinds of file that make sense to send with a request: models and pictures.
FILE_EXTENSIONS = {".stl", ".3mf", ".step", ".stp", ".obj", ".zip", ".png", ".jpg", ".jpeg", ".webp"}
MAX_FILE_BYTES = 100 * 1024 * 1024
MAX_FILES = 5
MAX_TITLE = 120
MAX_NOTE = 2000
MAX_SHORT = 60
MAX_LINK = 500
MAX_REPLY = 500
MAX_QUANTITY = 100
MAX_OPEN_PER_USER = 50       # requests not yet done or declined, per requester
SYNC_INTERVAL_S = 15

_lock = threading.RLock()


class RequestError(Exception):
    pass


def _dir() -> Path:
    return persistence.DATA_DIR / "requests"


def _file() -> Path:
    return _dir() / "requests.json"


def _load() -> list:
    try:
        data = json.loads(_file().read_text())
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save(reqs: list) -> None:
    _dir().mkdir(parents=True, exist_ok=True)
    _atomic_write(_file(), json.dumps(reqs, indent=1))


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


# ── input cleaning ───────────────────────────────────────────────────────────

def _text(value, limit: int, what: str) -> str:
    text = str(value or "").strip()
    if len(text) > limit:
        raise RequestError(f"{what} is too long (at most {limit} characters).")
    return text


def _link(value) -> str:
    link = _text(value, MAX_LINK, "The link")
    if link and not re.match(r"https?://[^\s/]+", link, re.I):
        raise RequestError("The link must start with http:// or https://.")
    if any(c.isspace() for c in link):
        raise RequestError("The link can't contain spaces.")
    return link


def _quantity(value) -> int:
    try:
        n = 1 if value in (None, "") else int(value)
    except (TypeError, ValueError):
        raise RequestError("Quantity must be a number.")
    if not 1 <= n <= MAX_QUANTITY:
        raise RequestError(f"Quantity must be between 1 and {MAX_QUANTITY}.")
    return n


def clean_filename(name: str) -> str:
    """A safe file name for a request's file, with an allowed extension."""
    name = Path(str(name or "")).name.strip()
    name = re.sub(r"[^\w.\- ()]", "_", name)[:120].strip(" .")
    if not name or Path(name).suffix.lower() not in FILE_EXTENSIONS:
        raise RequestError("Unsupported file type. Allowed: " + ", ".join(sorted(FILE_EXTENSIONS)) + ".")
    return name


def _fields(body: dict) -> dict:
    out: dict[str, Any] = {}
    if "title" in body:
        out["title"] = _text(body.get("title"), MAX_TITLE, "The title")
    if "link" in body:
        out["link"] = _link(body.get("link"))
    if "note" in body:
        out["note"] = _text(body.get("note"), MAX_NOTE, "The note")
    if "colour" in body:
        out["colour"] = _text(body.get("colour"), MAX_SHORT, "The colour")
    if "material" in body:
        out["material"] = _text(body.get("material"), MAX_SHORT, "The material")
    if "quantity" in body:
        out["quantity"] = _quantity(body.get("quantity"))
    if "notify" in body:
        out["notify"] = bool(body.get("notify"))
    return out


# ── reading ──────────────────────────────────────────────────────────────────

def _stage_from_jobs(req: dict, jobs: list) -> tuple[str, str | None]:
    """(stage, problem) for a request with a linked job. problem is a short
    text when the job ended without the print being done."""
    jid = req.get("job_id")
    related = [j for j in jobs if j.get("id") == jid or j.get("run_of") == jid]
    if not related:
        return "approved", "The queue job was removed."
    if any(j["status"] == "printing" for j in related):
        return "printing", None
    if any(j["status"] in ("queued", "assigned") for j in related):
        return "queued", None
    parent = next((j for j in related if j.get("id") == jid), None)
    if parent is not None and parent["status"] == "done":
        return "done", None
    status = parent["status"] if parent is not None else "stopped"
    return "approved", {"error": "The print failed.", "cancelled": "The queue job was cancelled.",
                        }.get(status, "The print was stopped.")


def stage_of(req: dict, jobs: list | None = None) -> tuple[str, str | None]:
    if req.get("status") in ("declined", "done") or not req.get("job_id"):
        return req.get("status", "new"), None
    return _stage_from_jobs(req, job_queue.list_jobs() if jobs is None else jobs)


def _view(req: dict, jobs: list) -> dict:
    stage, problem = stage_of(req, jobs)
    out = dict(req, stage=stage, problem=problem)
    job = next((j for j in jobs if j.get("id") == req.get("job_id")), None)
    if job is not None:
        printing = next((j for j in jobs if j["status"] == "printing"
                         and (j.get("id") == job["id"] or j.get("run_of") == job["id"])), None)
        out["job"] = {"id": job["id"], "filename": job.get("filename"), "status": job["status"],
                      "printer_id": (printing or job).get("assigned_printer_id")}
    return out


def list_requests(owner: str | None = None) -> list:
    """All requests (owner None) or one requester's, newest first, each with its
    current stage."""
    jobs = job_queue.list_jobs()
    with _lock:
        reqs = _load()
    if owner is not None:
        reqs = [r for r in reqs if r.get("owner") == owner]
    reqs.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return [_view(r, jobs) for r in reqs]


def get_request(req_id: str) -> dict | None:
    with _lock:
        return next((r for r in _load() if r.get("id") == req_id), None)


def file_path(req_id: str, name: str) -> Path | None:
    req = get_request(req_id)
    if req is None or name not in [f["name"] for f in req.get("files", [])]:
        return None
    path = _dir() / req_id / name
    return path if path.is_file() else None


# ── changing ─────────────────────────────────────────────────────────────────

def _history(req: dict, stage: str, by: str | None, note: str | None = None) -> None:
    entry = {"at": _now(), "stage": stage}
    if by:
        entry["by"] = by
    if note:
        entry["note"] = note
    req.setdefault("history", []).append(entry)


def create(owner: str, body: dict) -> dict:
    fields = _fields(body)
    if not fields.get("title"):
        raise RequestError("Give the request a title.")
    req = {
        "id": uuid.uuid4().hex,
        "owner": owner or None,
        "created_at": _now(),
        "title": fields["title"],
        "link": fields.get("link", ""),
        "note": fields.get("note", ""),
        "colour": fields.get("colour", ""),
        "material": fields.get("material", ""),
        "quantity": fields.get("quantity", 1),
        "notify": fields.get("notify", False),
        "files": [],
        "status": "new",
        "stage": "new",
        "reply": "",
        "job_id": None,
    }
    _history(req, "new", owner)
    with _lock:
        reqs = _load()
        if owner and sum(1 for r in reqs if r.get("owner") == owner
                         and r.get("stage") not in ("done", "declined")) >= MAX_OPEN_PER_USER:
            raise RequestError("You have too many open requests. Wait until some are done.")
        reqs.append(req)
        _save(reqs)
    _announce_new(req)
    return req


def _find(reqs: list, req_id: str) -> dict:
    req = next((r for r in reqs if r.get("id") == req_id), None)
    if req is None:
        raise RequestError("Request not found.")
    return req


def edit(req_id: str, body: dict, as_owner: bool) -> dict:
    """Change the request's own fields. The requester may change everything
    while it's new, and whether to be told about it any time; a manager may
    change the fields any time."""
    fields = _fields(body)
    with _lock:
        reqs = _load()
        req = _find(reqs, req_id)
        if as_owner and set(fields) - {"notify"} and req.get("stage") != "new":
            raise RequestError("This request has already been looked at, so it can't be changed.")
        if "title" in fields and not fields["title"]:
            raise RequestError("Give the request a title.")
        req.update(fields)
        _save(reqs)
        return req


def act(req_id: str, action: str, by: str | None, reply: str = "", job_id: str | None = None) -> dict:
    """A manager moves a request along: approve, decline, reopen (back to new),
    link (to a queue job), unlink, or done (printed some other way)."""
    reply = _text(reply, MAX_REPLY, "The reply")
    jobs = job_queue.list_jobs()
    with _lock:
        reqs = _load()
        req = _find(reqs, req_id)
        if action == "approve":
            req["status"] = "approved"
        elif action == "decline":
            req.update(status="declined", job_id=None)
        elif action == "reopen":
            req.update(status="new", job_id=None)
        elif action == "done":
            req["status"] = "done"
        elif action == "link":
            job = next((j for j in jobs if j.get("id") == job_id), None)
            if job is None:
                raise RequestError("That queue job doesn't exist.")
            taken = next((r for r in reqs if r.get("job_id") == job_id and r is not req), None)
            if taken is not None:
                raise RequestError(f"That job is already linked to \"{taken.get('title')}\".")
            req.update(status="approved", job_id=job_id)
        elif action == "unlink":
            req.update(status="approved", job_id=None)
        else:
            raise RequestError("Unknown action.")
        if reply or action in ("approve", "decline"):
            req["reply"] = reply
        _advance(req, jobs, by, reply or None)
        _save(reqs)
        return _view(req, jobs)


def delete(req_id: str) -> None:
    with _lock:
        reqs = _load()
        remaining = [r for r in reqs if r.get("id") != req_id]
        if len(remaining) == len(reqs):
            raise RequestError("Request not found.")
        _save(remaining)
    shutil.rmtree(_dir() / req_id, ignore_errors=True)


def add_file(req_id: str, local_path: Path, filename: str) -> dict:
    """Keep an uploaded file with the request (moved, not copied)."""
    name = clean_filename(filename)
    with _lock:
        reqs = _load()
        req = _find(reqs, req_id)
        files = req.setdefault("files", [])
        if len(files) >= MAX_FILES:
            raise RequestError(f"A request can have at most {MAX_FILES} files.")
        base, ext = Path(name).stem, Path(name).suffix
        n = 2
        while name in [f["name"] for f in files]:
            name = f"{base} ({n}){ext}"
            n += 1
        dest = _dir() / req_id / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        size = local_path.stat().st_size
        local_path.replace(dest)
        files.append({"name": name, "size": size})
        _save(reqs)
        return req


# ── following the queue ──────────────────────────────────────────────────────

def _advance(req: dict, jobs: list, by: str | None = None, note: str | None = None) -> bool:
    """Record a new stage in the history and tell the requester. True if it changed."""
    stage, problem = stage_of(req, jobs)
    if stage == req.get("stage"):
        return False
    req["stage"] = stage
    _history(req, stage, by, note or problem)
    if req.get("notify") and req.get("owner"):
        _tell_owner(req, stage, note or problem)
    return True


def sync() -> None:
    """Bring every request's stored stage in line with its linked job."""
    jobs = job_queue.list_jobs()
    with _lock:
        reqs = _load()
        changed = False
        for req in reqs:
            if req.get("job_id") and req.get("status") not in ("declined", "done"):
                changed |= _advance(req, jobs)
        if changed:
            _save(reqs)


async def sync_loop() -> None:
    while True:
        await asyncio.sleep(SYNC_INTERVAL_S)
        if not is_enabled("print_requests"):
            continue
        try:
            sync()
        except Exception as e:
            log.warning(f"[Requests] sync failed: {type(e).__name__}: {e}")


# ── notifications ────────────────────────────────────────────────────────────

_STAGE_TEXT = {
    "new": "is waiting to be looked at",
    "approved": "was approved",
    "queued": "is in the print queue",
    "printing": "is printing now",
    "done": "is done",
    "declined": "was declined",
}


def _announce_new(req: dict) -> None:
    """Tell whoever manages requests that a new one came in."""
    import notify
    who = req.get("owner") or "Someone"
    body = req["title"] + (f" — {req['note']}" if req.get("note") else "")
    notify.notify(notify.Notification("request_new", "", f"New print request from {who}",
                                      body[:300], audience="requests.manage",
                                      extra={"request_id": req["id"], "owner": req.get("owner")}))


def _tell_owner(req: dict, stage: str, note: str | None) -> None:
    """Tell the requester where their request is now, on their own devices and channels."""
    import notify
    title = f"Your print request \"{req['title']}\" {_STAGE_TEXT.get(stage, stage)}"
    notify.notify_user(req["owner"], notify.Notification(
        "request_update", "", title[:200], note or "", extra={"request_id": req["id"], "stage": stage}))
