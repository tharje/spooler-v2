"""
T20: a simple print queue.

A job is either a newly uploaded g-code file (source "upload") with
requirements (printer type, optionally a specific printer, material,
colour), or a file already sitting on one specific printer's own storage,
picked from its file browser (source "printer_file", add_existing_job()) --
that one is always tied to that printer, since the file only exists there.
Either way a job also has a quantity. assign_ready_jobs() matches queued
jobs to idle printers, preferring a printer whose currently linked spool
(persistence.load_tray_map(), via Spoolman) matches the job's material, but
it never uploads or starts anything by itself -- a job only moves past
"assigned" when confirm_plate_cleared() is called for that printer, which is
the UI's "Plate clear – start" button. There is no automatic retry and
no automatic pause/cancel handling here: a failed upload/start just leaves
the job assigned so the button can be pressed again.

Layout: DATA_DIR/queue/<job id>.gcode (the file, "upload" jobs only) and
queue.json (the job list, in the same shape list_jobs() returns).
"""

from dataclasses import dataclass
import asyncio
import contextlib
import json
import logging
import math
import re
import shutil
import threading
import time
from typing import TYPE_CHECKING
import uuid
from pathlib import Path

import plugins.checks as plugin_checks
import printaccount
import state
import stats
from features import is_enabled
from persistence import DATA_DIR, _atomic_write
from gcode import first_value, meta_for_file, planned_time_s, thumbnail_for_file
from uploads import UploadError, sanitize_filename

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from printers.base import PrinterConnection

QUEUE_DIR = DATA_DIR / "queue"
QUEUE_FILE = QUEUE_DIR / "queue.json"
STATUSES = ("queued", "assigned", "printing", "done", "error", "stopped", "cancelled")
# A print that ended on the printer: completed, failed, or stopped by someone.
FINISHED = ("done", "error", "stopped", "cancelled")
# How the list is shown: what's on a printer first, then the waiting jobs in
# the order they'll go, then the finished ones.
_LIST_RANK = {"printing": 0, "assigned": 1, "queued": 2}
# A job sent to a printer that hasn't started printing it after this long is given up on.
START_TIMEOUT_S = 10 * 60
# A note on a job ("support in the tunnel, start after the flow test"): plain text, this long at most.
NOTE_MAX = 500
# A project the job belongs to ("Calibration", "Drill guide"), for colour and filtering.
PROJECT_MAX = 40
# What may be written on a job whatever state it is in, also after it has printed
# (result is the person's verdict on the print; due, not_before and finish_by are
# queue scheduling fields). note, project, reference and result follow the print
# into its history entry (reference is the history's own "Reference number", e.g.
# an order number; result is "ok" or "failed", whatever the printer said).
LABEL_FIELDS = ("note", "project", "reference", "result", "due", "inbox",
                "not_before", "finish_by")
RESULTS = ("ok", "failed")
# A job with a due date (epoch seconds) gets its priority from the time left:
# slack = due - now - its print time. Under a day Urgent, under three days High,
# over two weeks Low, else Normal. assign_loop keeps it current as time goes by.
DUE_URGENT_S = 24 * 3600
DUE_HIGH_S = 3 * 24 * 3600
DUE_LOW_S = 14 * 24 * 3600
_lock = threading.Lock()


class QueueError(Exception):
    pass


def _load() -> list:
    try:
        jobs = json.loads(QUEUE_FILE.read_text())
    except Exception:
        return []
    if isinstance(jobs, list):
        for job in jobs:
            if isinstance(job, dict):
                job.setdefault("not_before", None)
                job.setdefault("finish_by", None)
    return jobs


def _save(jobs: list) -> None:
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    _atomic_write(QUEUE_FILE, json.dumps(jobs, indent=1))


def print_info(meta: dict) -> dict:
    """What the start dialog shows for a queued file: time, weight and the filament of each
    tool in the slice ("color_map" as the CC2 reports it for its own files)."""
    colours = [c.strip() for c in (meta.get("filament_colour") or "").split(";")]
    types = [t.strip() for t in (meta.get("filament_type") or "").split(";")]
    grams = meta.get("filament_used_g_tools") or []
    per_tool = len(grams) == len(colours) and len(grams) > 1
    tools = [{"t": i, "color": c if re.fullmatch(r"#[0-9A-Fa-f]{6}", c) else "",
              "name": types[i] if i < len(types) else "",
              **({"g": grams[i]} if per_tool else {})}      # 0 g: a project filament the slice doesn't use
             for i, c in enumerate(colours) if c or (i < len(types) and types[i])]
    filament_m = meta.get("filament_used_m")
    if filament_m is None and meta.get("filament_used_mm") is not None:
        filament_m = meta["filament_used_mm"] / 1000
    print_time = planned_time_s(meta)
    return {"version": PRINT_INFO_VERSION,
            "print_time": print_time,
            "filament_g": meta.get("filament_used_g"),
            "filament_m": round(filament_m, 2) if filament_m is not None else None,
            "layers": meta.get("layers"),
            "layer_height": meta.get("layer_height"),
            "height_mm": meta.get("max_z"),
            "color_map": tools}


# Bumped when print_info() gains fields; older queued jobs are read again (list_jobs).
PRINT_INFO_VERSION = 3
_THUMB_EXT = {"image/png": "png", "image/jpeg": "jpg"}


def _save_thumbnail(job_id: str, gcode_path: Path) -> str | None:
    """Keep the slicer's preview picture next to the queued file. Returns its
    mime type, or None when the file has none (or it can't be read)."""
    try:
        found = thumbnail_for_file(gcode_path)
    except Exception:
        return None
    if not found:
        return None
    mime, data = found
    _atomic_write(QUEUE_DIR / f"{job_id}.thumb.{_THUMB_EXT[mime]}", data)
    return mime


def thumbnail(job_id: str) -> tuple[Path, str] | None:
    """(path, mime type) of a queued job's preview picture, or None."""
    for mime, ext in _THUMB_EXT.items():
        path = QUEUE_DIR / f"{job_id}.thumb.{ext}"
        if path.exists():
            return path, mime
    return None


def _queue_order(jobs: list) -> list:
    """The waiting jobs, next one first (not those still in the inbox, which
    wait to be sorted and are never given a printer). The queue's order is the order of the
    records in queue.json; priority only decides where a new job is put in
    (see _insert). The sort is stable, so files from before manual ordering keep
    their old priority-then-age order."""
    return sorted((j for j in jobs if j["status"] == "queued" and not j.get("inbox")),
                  key=lambda j: -j.get("priority", 0))


def _insert(jobs: list, job: dict) -> None:
    """Put a new job last among the waiting jobs with the same or higher
    priority, i.e. before the first one with a lower priority."""
    for i, other in enumerate(jobs):
        if other["status"] == "queued" and other.get("priority", 0) < job["priority"]:
            jobs.insert(i, job)
            return
    jobs.append(job)


def list_jobs() -> list:
    """Jobs on a printer first, then the waiting ones in queue order (next one
    first), finished ones last. Uploaded files queued before their print info
    was kept get it now."""
    with _lock:
        jobs = _load()
        missing = [j for j in jobs if j.get("source") == "upload"
                   and (j.get("print_info") or {}).get("version") != PRINT_INFO_VERSION]
        for j in missing:
            path = QUEUE_DIR / f"{j['id']}.gcode"
            try:
                j["print_info"] = print_info(meta_for_file(path, j["filename"])) if path.exists() else {}
            except Exception:
                j["print_info"] = {}
            j["print_info"]["version"] = PRINT_INFO_VERSION        # not again, even when unreadable
            j["thumbnail"] = _save_thumbnail(j["id"], path) if path.exists() else None
        if missing:
            _save(jobs)
    queued = {j["id"]: i for i, j in enumerate(_queue_order(jobs))}
    finished = sorted((j for j in jobs if j["status"] not in _LIST_RANK),
                      key=lambda j: j.get("finished_at") or "", reverse=True)    # newest first
    active = sorted((j for j in jobs if j["status"] in _LIST_RANK),
                    key=lambda j: (_LIST_RANK[j["status"]], queued.get(j["id"], 0)))
    _mark_ready_on(active)
    return active + finished


def _mark_ready_on(jobs: list) -> None:
    """Give each waiting job "ready_on": a free printer it can start on now instead
    of the job ready there (see _take_instead), with the same check as the start; None
    when there is none. Only in the list, never saved."""
    free = [state.printers[j["assigned_printer_id"]] for j in jobs
            if j["status"] == "assigned" and j["assigned_printer_id"] in state.printers]
    now = time.time()
    for j in jobs:
        if j["status"] == "queued":
            j["ready_on"] = None if j.get("inbox") else next(
                (p.id for p in free if _matches(j, p) and _can_start_at(j, p, now)), None)


_BUSY_STATES = ("preparing", "printing", "pausing", "paused", "stopping")


def schedule(jobs: list, printers: list, now: float) -> dict:
    """When each job should start and be done, {job id: {"printer", "start",
    "end"}} in epoch seconds, as the queue page works it out (queueSchedule in
    app-queue.js): every online printer is free when its current print ends,
    and the jobs in queue order go to whichever matching printer is free
    first. printers are to_dict() views. A job with no known print time has no
    end, and those after it on the same printer neither start nor end; a job
    no online printer can take is left out.
    jobs is list_jobs()'s order (on a printer first, then the queue)."""
    free: dict = {}
    types: dict = {}
    for p in printers:
        if p.get("connected") is False or p.get("state") == "offline":
            continue
        busy = p.get("state") in _BUSY_STATES
        free[p["id"]] = now + (float(p.get("time_remaining") or 0) if busy else 0)
        types[p["id"]] = p.get("printer_type")
    unsure = {pid: False for pid in free}
    by_id = {p["id"]: p for p in printers}
    out: dict = {}
    for j in jobs:
        pid = j.get("assigned_printer_id")
        if j["status"] == "printing" and pid in free:
            out[j["id"]] = {"printer": pid, "start": None, "end": free[pid]}
    for j in jobs:
        if j["status"] not in ("queued", "assigned") or j.get("inbox"):
            continue
        if j["status"] == "assigned":
            ids = [j.get("assigned_printer_id")]
        else:
            ids = [pid for pid in free if (not j.get("printer_id") or pid == j["printer_id"])
                   and (not j.get("printer_type") or types.get(pid) == j["printer_type"])]
        usable = [pid for pid in ids if pid in free]
        if not usable:
            continue
        def begin(pid: str, job: dict = j) -> float:
            after = start_after(job, by_id[pid])
            return max(free[pid], after or 0.0)
        pid = min(usable, key=lambda i: (begin(i), i))
        start_at = begin(pid)
        start = None if unsure[pid] else start_at
        print_time = ((j.get("print_info") or {}).get("print_time") or 0)
        secs = job_seconds(j, by_id[pid]) if print_time else 0
        if not secs:
            unsure[pid] = True
        free[pid] = start_at + secs
        out[j["id"]] = {"printer": pid, "start": start, "end": None if unsure[pid] else free[pid]}
    return out


def get_job(job_id: str) -> dict | None:
    """A single job record by id, or None."""
    with _lock:
        return next((j for j in _load() if j["id"] == job_id), None)


def jobs_by_id() -> dict[str, dict]:
    """Every job record by id, read once without `list_jobs`'s enrichment and
    ordering — for a startup pass that only looks at the stored labels."""
    with _lock:
        return {j["id"]: j for j in _load()}


def _spool_material(printer) -> str | None:
    """Best-effort: the material of whatever spool is linked to this printer's
    active tray right now, or None if Spoolman/tray-link isn't set up or the
    feature is off -- callers treat None as "can't tell", not as a mismatch."""
    if not is_enabled("spoolman"):
        return None
    try:
        spool_id = printer._tray_spool()
        if spool_id is None:
            return None
        from spoolman import get_spool_index
        return (get_spool_index().get(spool_id) or {}).get("material")
    except Exception:
        return None


# A spool needs this much more than the slicer's figure before the queue calls it enough.
FILAMENT_MARGIN = 1.05


def _same_material(a: str | None, b: str | None) -> bool:
    """PETG and PETG HF, PLA and PLA+ are the same here: one name starts with the other."""
    a, b = (a or "").strip().upper(), (b or "").strip().upper()
    return bool(a and b) and (a.startswith(b) or b.startswith(a))


def _job_materials(job: dict) -> list:
    """The materials a job asks for: its own requirement, else what the slicer wrote."""
    if job.get("material"):
        return [job["material"]]
    used = [t for t in (job.get("print_info") or {}).get("color_map") or [] if t.get("g") is None or t["g"] > 0]
    names = [t.get("name") for t in used if t.get("name")]
    return list(dict.fromkeys(names)) or ([job["gcode_filament_type"]] if job.get("gcode_filament_type") else [])


def filament_problem(job: dict, printer_name: str, spools: list) -> str | None:
    """Why the spools in a printer can't take this job, or None when they can or
    it can't be told (no spools known). spools: [{name, material, remaining_g}].
    Pure: no Spoolman or printer access."""
    if not spools:
        return None
    wanted = _job_materials(job)
    for material in wanted:
        if not any(_same_material(sp.get("material"), material) for sp in spools):
            loaded = ", ".join(dict.fromkeys(sp.get("material") or "?" for sp in spools))
            return f"{printer_name} has {loaded} loaded, the job needs {material}."
    need = (job.get("print_info") or {}).get("filament_g")
    if len(wanted) > 1:
        return None      # several filaments: which slot feeds which tool is the start dialog's business
    return _too_little(need, wanted, printer_name, spools, "the job")


def _too_little(need, wanted: list, printer_name: str, spools: list, what: str) -> str | None:
    """"Too little filament: …" when every spool of the material (or every
    spool, without one) has less than `need` g and a margin, else None. None
    as well when it can't be told: no figure, no spools, or a weight unknown."""
    if not need:
        return None
    fitting = [sp for sp in spools if not wanted or _same_material(sp.get("material"), wanted[0])]
    known = [sp for sp in fitting if sp.get("remaining_g") is not None]
    if fitting and len(known) == len(fitting) and all(sp["remaining_g"] < need * FILAMENT_MARGIN for sp in known):
        best = max(known, key=lambda sp: sp["remaining_g"])
        return (f"Too little filament: {best.get('name') or 'the spool'} in {printer_name} has "
                f"{best['remaining_g']:.0f} g left, {what} needs {need:.0f} g.")
    return None


def shortfall_at_start(meta: dict, need_g, printer_name: str, spools: list) -> str | None:
    """The warning for a print that just started on spools with too little left
    for it (#141), from any source: the queue, the slicer, the printer's screen.
    meta is the file's parsed g-code, need_g the slicer's planned grams (the
    canonical `filament_planned_g`). A single-filament print is weighed against
    the loaded spools of its material; another material loaded is the queue's
    warning, not an amount. A multicolour print is weighed per colour: each tool
    against the loaded spools of its material with a close colour (the Canvas
    auto-link's rule), tools of the same colour together. A tool no loaded spool
    matches is not guessed at. Pure."""
    return _shortfall(meta, need_g, printer_name, spools, 1.0, "this print")


def _shortfall(meta: dict, need_g, printer_name: str, spools: list, share: float, what: str) -> str | None:
    """shortfall_at_start for `share` of need_g and of each colour's grams (1.0 the whole print)."""
    info = print_info(meta)
    tools = [t for t in info["color_map"] if t.get("g")]
    if len(tools) > 1:
        return _short_colours([dict(t, g=float(t["g"]) * share) for t in tools], printer_name, spools, what)
    wanted = _job_materials({"material": None, "gcode_filament_type": first_value(meta, "filament_type"),
                             "print_info": info})
    if len(wanted) > 1:
        return None
    if wanted and not any(_same_material(sp.get("material"), wanted[0]) for sp in spools):
        return None
    return _too_little(need_g * share if need_g else need_g, wanted, printer_name, spools, what)


def _short_colours(tools: list, printer_name: str, spools: list, what: str) -> str | None:
    """shortfall_at_start for a multicolour print: one clause per short colour."""
    need: dict = {}         # the matching spools' indexes -> grams the tools need from them
    for matching, tool in _colour_groups(tools, spools):
        need[matching] = need.get(matching, 0) + float(tool["g"])
    short = []
    for matching, grams in need.items():
        msg = _too_little(grams, [], printer_name, [spools[i] for i in matching], what)
        if msg:
            short.append(msg.removeprefix("Too little filament: ").removesuffix("."))
    return f"Too little filament: {'; '.join(short)}." if short else None


def _colour_groups(tools: list, spools: list) -> list:
    """(indexes of the loaded spools a tool can draw from, tool) for each tool
    some loaded spool matches: its material with a close colour."""
    from canvas_autolink import near_match
    groups = []
    for tool in tools:
        matching = tuple(i for i, sp in enumerate(spools)
                         if near_match({"material": tool.get("name"), "color": tool.get("color")}, sp))
        if matching:
            groups.append((matching, tool))
    return groups


@dataclass
class SpoolSeen:
    """A loaded spool as a running print first met it (#148)."""
    weight: float | None    # Spoolman's remaining_g then: it doesn't move again until the print ends
    used_at: float          # what the print had used by then; it is charged only for use after
    from_start: bool        # loaded when Spooler first looked at the print


def note_spools(seen: dict, spools: list, used_g: float) -> dict:
    """The ledger of spools for a running print after a look at the loaded
    spools (#148): {spool id: SpoolSeen}. On the first look (seen empty) the
    spools are taken as loaded from the start. A spool met later (swapped in)
    is charged from now. A spool whose Spoolman weight changed was edited or
    relinked: weighed again, and charged from now. A spool gone is dropped. Pure."""
    first = not seen
    out = {}
    for sp in spools:
        sid, weight = sp.get("id"), sp.get("remaining_g")
        was = seen.get(sid)
        if was is not None and was.weight == weight:
            out[sid] = was
        else:
            out[sid] = SpoolSeen(weight, 0.0 if first else float(used_g or 0), first)
    return out


def _charges(meta: dict, spools: list) -> list:
    """(index of a loaded spool, its share of what the print uses) for each
    spool that alone can feed its material, or its colour in a multicolour
    print. With two that could, which one fed the print can't be told."""
    info = print_info(meta)
    tools = [t for t in info["color_map"] if t.get("g")]
    if len(tools) > 1:
        total = sum(float(t["g"]) for t in tools)
        share: dict = {}
        for matching, tool in _colour_groups(tools, spools):
            if len(matching) == 1:
                share[matching[0]] = share.get(matching[0], 0.0) + float(tool["g"]) / total
        return list(share.items())
    wanted = _job_materials({"material": None, "gcode_filament_type": first_value(meta, "filament_type"),
                             "print_info": info})
    if len(wanted) > 1:
        return []
    fitting = [i for i, sp in enumerate(spools) if not wanted or _same_material(sp.get("material"), wanted[0])]
    return [(fitting[0], 1.0)] if len(fitting) == 1 else []


def spools_left_now(meta: dict, used_g, spools: list, seen: dict) -> list:
    """The loaded spools with remaining_g as it is now, during a print (#148):
    Spoolman's weight less the spool's share of what the print used since the
    spool was met (note_spools). used_g is the printer's own extrusion counter
    in grams, so this needs no slicer figure. Never below 0. Pure."""
    left = [dict(sp) for sp in spools]
    for i, share in _charges(meta, spools):
        sp, met = left[i], seen.get(spools[i].get("id"))
        if met is None or sp.get("remaining_g") is None:
            continue
        sp["remaining_g"] = max(0.0, sp["remaining_g"] - share * max(0.0, float(used_g or 0) - met.used_at))
    return left


PROJECT_FROM = 10       # % done before the pace so far is trusted to say what the rest will use


def rest_of_print_g(need_g, used_g, progress) -> float | None:
    """What the rest of a running print will use, in grams: the larger of the
    slicer's plan for the part not yet printed and what the rest takes at the
    pace so far (once PROJECT_FROM % is done). None when neither is known. Pure."""
    p = min(max(float(progress or 0), 0.0), 100.0) / 100
    planned = float(need_g) * (1 - p) if need_g and need_g > 0 else None
    projected = (float(used_g) * (1 - p) / p
                 if used_g and p * 100 >= PROJECT_FROM else None)
    known = [g for g in (planned, projected) if g is not None]
    return max(known) if known else None


def shortfall_mid_print(meta: dict, need_g, used_g, progress, printer_name: str, spools_now: list) -> str | None:
    """shortfall_at_start for the rest of a running print (#148), weighed
    against what the spools have left now (spools_left_now). The rest is
    rest_of_print_g, so a print that uses more than it planned is caught as it
    happens. A multicolour print is weighed per colour, each its planned share
    of the rest. None when it can't be told. Pure."""
    rest = rest_of_print_g(need_g, used_g, progress)
    if not rest or rest <= 0:
        return None
    tools_g = sum(float(t["g"]) for t in print_info(meta)["color_map"] if t.get("g"))
    whole = float(need_g) if need_g and need_g > 0 else (tools_g or rest)
    return _shortfall(meta, whole, printer_name, spools_now, rest / whole, "the rest of this print")


def spools_gone_low(seen: dict, spools_now: list, threshold: float) -> list:
    """The spools (as in spools_now) at or under the spool_low threshold now
    (#148), but not one that was already under it when the print started: its
    warning came at the end of the print that took it there. A spool met later
    in the print (swapped in, or its weight edited) is named even when it came
    in under the threshold. Pure."""
    low = []
    for sp in spools_now:
        met, now = seen.get(sp.get("id")), sp.get("remaining_g")
        if met is None or now is None or now > threshold:
            continue
        if met.from_start and met.weight is not None and met.weight <= threshold:
            continue
        low.append(sp)
    return low


def check_print_start(printer, filename: str, need_g) -> str | None:
    """shortfall_at_start for the file a printer just started, with the spools
    loaded in it now. Blocking (Spoolman, cached a minute)."""
    if not filename or not need_g:
        return None
    from gcode import cached_meta
    return shortfall_at_start(cached_meta(filename), need_g, printer.name, loaded_spools(printer))


def loaded_spools(printer) -> list:
    """The spools in this printer now, from Spoolman: the ones linked to its
    Canvas/AMS slots, else the one whose location is the printer's name. []
    when Spoolman is off, unreachable or knows of none. Blocking."""
    if not is_enabled("spoolman"):
        return []
    from spoolman import get_spool_index
    index = get_spool_index()
    ids = [sid for sid in (state.tray_map.get(printer.id) or {}).values() if sid is not None]
    if not ids:
        ids = [sid for sid, sp in index.items() if sp.get("location") == printer.name and not sp.get("archived")]
    return [dict(index[sid], id=sid) for sid in ids if sid in index]


def filament_warnings(jobs: list) -> dict:
    """{job id: warning} for the jobs still in the queue whose printer, or every
    printer that could take them, doesn't have the filament they need loaded.
    Blocking (Spoolman, cached a minute)."""
    out: dict = {}
    spools_of: dict = {}
    for job in jobs:
        if job["status"] not in ("queued", "assigned"):
            continue
        target = job.get("assigned_printer_id") or job.get("printer_id")
        printers = ([state.printers[target]] if target in state.printers
                    else [p for p in state.printers.values() if _matches(job, p)])
        problems = []
        for p in printers:
            if p.id not in spools_of:
                spools_of[p.id] = loaded_spools(p)
            problems.append(filament_problem(job, p.name, spools_of[p.id]))
        if problems and all(problems):
            out[job["id"]] = problems[0]
    return out


def clean_note(text) -> str | None:
    """A job's note as stored: trimmed, cut to NOTE_MAX characters, None when empty."""
    text = str(text or "").replace("\r\n", "\n").strip()
    return text[:NOTE_MAX].rstrip() or None


def clean_project(text) -> str | None:
    """A project name as stored: one line, single spaces, PROJECT_MAX characters, None when empty."""
    text = " ".join(str(text or "").split())
    return text[:PROJECT_MAX].rstrip() or None


def clean_reference(value) -> str | None:
    """An order or reference number as stored: the history's own rules, None when empty."""
    try:
        return stats.clean_reference(value) or None
    except ValueError as e:
        raise QueueError(str(e))


PRIORITY_MIN, PRIORITY_MAX = -1, 2          # Low .. Urgent


def clean_priority(value) -> int:
    """A priority as stored: a whole number from Low (-1) to Urgent (2)."""
    try:
        n = int(value or 0)
    except (TypeError, ValueError):
        raise QueueError("The priority must be a number from -1 (Low) to 2 (Urgent).")
    return max(PRIORITY_MIN, min(PRIORITY_MAX, n))


def clean_due(value) -> float | None:
    """A due date as stored: epoch seconds, None to clear it."""
    if value in (None, ""):
        return None
    try:
        due = float(value)
    except (TypeError, ValueError):
        raise QueueError("The due date must be a time in seconds.")
    if not 946684800 <= due <= 4102444800:          # 2000 .. 2100: anything else is a mistake
        raise QueueError("The due date is not a sensible date.")
    return due


def clean_job_time(value, label: str) -> float | None:
    """An optional queue time bound (epoch seconds), or None to clear it."""
    if value in (None, ""):
        return None
    try:
        stamp = float(value)
    except (TypeError, ValueError):
        raise QueueError(f"The {label} time must be a time in seconds.")
    if not math.isfinite(stamp) or not 946684800 <= stamp <= 4102444800:
        raise QueueError(f"The {label} time is not a sensible date.")
    return stamp


def _print_time_seconds(job: dict) -> float:
    return max(0.0, float((job.get("print_info") or {}).get("print_time") or 0))


def _warmup_view(printer) -> dict:
    """A printer's learned warm-up view: its state.warmup (dict) or the
    live state.warmups entry for a printer connection (#315)."""
    if printer is None:
        return {}
    if isinstance(printer, dict):
        warm = printer.get("warmup")
    else:
        pid = getattr(printer, "id", None)
        warm = state.warmups.get(pid) if isinstance(pid, str) else None
    return warm if isinstance(warm, dict) else {}


def job_seconds(job: dict, printer=None) -> float:
    """How long this job occupies its printer: every copy's slicer estimate plus
    the printer's usual overrun (#308) and learned warm-up (#315, #327), the
    same rule as planned.ts."""
    print_time = _print_time_seconds(job)
    warm = _warmup_view(printer)
    overrun = max(0.0, float(warm.get("overrun_pct") or 0))
    ready = max(0.0, float(warm.get("any") or 0))
    takes = int(print_time * (1 + overrun / 100) + 0.5) if print_time else 0
    copies = max(1, int(job.get("quantity") or 1))
    return (takes + ready) * copies


MIN_FINISH_LEAD_S = 60


def _check_finish_by(job: dict, now: float | None = None) -> None:
    """Refuse a finish-by time the job can't meet: no estimate (as the planned
    start does), or earlier than the print plus warm-up can finish from now."""
    finish_by = job.get("finish_by")
    if finish_by is None:
        return
    if not _print_time_seconds(job):
        raise QueueError("This file has no time estimate, so it can't be planned to finish by a time.")
    now = time.time() if now is None else now
    printer_id = job.get("printer_id")
    if printer_id:
        printer = state.printers.get(printer_id)
        candidates = [printer] if printer is not None else []
    else:
        candidates = list(state.printers.values())
        if job.get("printer_type"):
            candidates = [p for p in candidates if p.printer_type == job["printer_type"]]
    takes = min((job_seconds(job, p) for p in candidates), default=job_seconds(job, None))
    if float(finish_by) - takes < now + MIN_FINISH_LEAD_S:
        raise QueueError("Too soon: the print takes longer than that. Start it now, or pick a later time.")


def start_after(job: dict, printer=None) -> float | None:
    """The earliest epoch this job may be handed to `printer`: not_before, or
    finish_by less the print time (with the printer's overrun) and learned
    warm-up (#327); with both, the later. None when neither time is set."""
    bounds = []
    if job.get("not_before") is not None:
        bounds.append(float(job["not_before"]))
    if job.get("finish_by") is not None:
        bounds.append(float(job["finish_by"]) - job_seconds(job, printer))
    return max(bounds) if bounds else None


def _can_start_at(job: dict, printer, now: float) -> bool:
    when = start_after(job, printer)
    return when is None or now >= when


def due_priority(job: dict, now: float) -> int | None:
    """The priority a job's due date gives it (None: it has none). Pure."""
    due = job.get("due")
    if not due:
        return None
    need = ((job.get("print_info") or {}).get("print_time") or 0) * max(1, job.get("quantity") or 1)
    slack = due - now - need
    if slack < DUE_URGENT_S:
        return 2
    if slack < DUE_HIGH_S:
        return 1
    if slack > DUE_LOW_S:
        return -1
    return 0


def apply_due_priorities(now: float | None = None) -> bool:
    """Give every job still in the queue that has a due date the priority it
    calls for now. True when one changed."""
    now = time.time() if now is None else now
    with _lock:
        jobs = _load()
        changed = False
        for j in jobs:
            if j["status"] in ("queued", "assigned"):
                want = due_priority(j, now)
                if want is not None and want != j.get("priority", 0):
                    j["priority"] = want
                    changed = True
        if changed:
            _save(jobs)
    return changed


PLANNED_LABEL_FIELDS = ("reference", "project", "note")
#: The job fields a print owns once it started (their names on the job).
PRINT_LABEL_FIELDS = frozenset({"reference", "project", "note", "result"})
#: The print field each job field stands in for: the print owns them from its
#: start (#240), the job keeps the card's copy (`mirror_labels`), and the
#: one-time repair fills a print written before that from it.
PRINT_LABELS = {"reference": "reference", "project": "project", "note": "note",
                "verdict": "result"}


def planned_labels(job: dict) -> dict:
    """The job's reference, project and note as they go on its print record at
    the start: only the ones that are set (#240)."""
    return {k: job[k] for k in PLANNED_LABEL_FIELDS if job.get(k)}


def print_labels(job: dict) -> dict:
    """The job's copy of what its print owns, in print field names: only what is
    set, and a verdict only from a known ok/failed result, so a value from
    before that rule is not handed on as one."""
    labels = {field: job.get(stored) for field, stored in PRINT_LABELS.items()}
    if labels["verdict"] not in RESULTS:
        labels.pop("verdict")
    return {field: value for field, value in labels.items() if value}


def clean_result(value) -> str | None:
    """The person's verdict on a finished print: "ok", "failed", or None to clear it."""
    if value in (None, ""):
        return None
    if value not in RESULTS:
        raise QueueError("The result must be ok or failed.")
    return value


def add_job(local_path: Path, filename: str, requirements: dict) -> dict:
    """Validate, move the file into the queue folder and append a job record.
    requirements: printer_type ("auto": from the file's printer model), printer_id, material, colour,
    note, project, reference, due, inbox (all optional/None),
    quantity (default 1), priority (default 0, higher = sooner)."""
    name = sanitize_filename(filename)
    quantity = max(1, int(requirements.get("quantity") or 1))
    priority = clean_priority(requirements.get("priority"))
    printer_type = (requirements.get("printer_type") or "").strip() or None
    printer_id = (requirements.get("printer_id") or "").strip() or None
    if printer_id and printer_id not in state.printers:
        raise QueueError("No such printer.")
    try:
        meta = meta_for_file(local_path, name)
    except Exception as e:
        raise QueueError(f"Could not read the g-code file: {type(e).__name__}")
    gcode_model = first_value(meta, "printer_model")
    if printer_type == "auto":                  # from the file: what the slicer was set up for
        printer_type = family_of_model(gcode_model)
    info = print_info(meta)
    finish_by = clean_job_time(requirements.get("finish_by"), "finish-by")
    _check_finish_by({"print_info": info, "quantity": quantity,
                      "printer_type": printer_type, "printer_id": printer_id,
                      "finish_by": finish_by})
    job_id = uuid.uuid4().hex
    dest = QUEUE_DIR / f"{job_id}.gcode"
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    local_path.replace(dest)
    thumb = _save_thumbnail(job_id, dest)
    job = {
        "id": job_id,
        "source": "upload",
        "filename": name,
        "added_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "printer_type": printer_type,
        "printer_id": printer_id,
        "material": (requirements.get("material") or "").strip() or None,
        "colour": (requirements.get("colour") or "").strip() or None,
        "quantity": quantity,
        "priority": priority,
        "status": "queued",
        "assigned_printer_id": None,
        "gcode_printer_model": gcode_model,
        "gcode_filament_type": first_value(meta, "filament_type"),
        "print_info": info,
        "thumbnail": thumb,
        "owner": (requirements.get("owner") or "").strip() or None,
        "note": clean_note(requirements.get("note")),
        "project": clean_project(requirements.get("project")),
        "reference": clean_reference(requirements.get("reference")),
        "due": clean_due(requirements.get("due")),
        "not_before": clean_job_time(requirements.get("not_before"), "not-before"),
        "finish_by": finish_by,
        "inbox": bool(requirements.get("inbox")),
        "error": None,
    }
    if job["due"]:
        job["priority"] = due_priority(job, time.time())
    with _lock:
        jobs = _load()
        _insert(jobs, job)
        _save(jobs)
    return job


def add_existing_job(printer_id: str, filename: str, requirements: dict) -> dict:
    """Queue a file that's already on a specific printer's own storage (picked
    from its file browser) to print next, instead of uploading a new one.
    Tied to that one printer -- there's no cross-printer matching to do,
    since the file only exists there. confirm_plate_cleared() starts it with
    start_print_file() rather than uploading anything."""
    printer = state.printers.get(printer_id)
    if printer is None:
        raise QueueError("No such printer.")
    quantity = max(1, int(requirements.get("quantity") or 1))
    priority = clean_priority(requirements.get("priority"))
    job = {
        "id": uuid.uuid4().hex,
        "source": "printer_file",
        "filename": filename,
        "added_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "printer_type": printer.printer_type,
        "printer_id": printer_id,
        "material": (requirements.get("material") or "").strip() or None,
        "colour": (requirements.get("colour") or "").strip() or None,
        "quantity": quantity,
        "priority": priority,
        "status": "queued",
        "assigned_printer_id": None,
        "gcode_printer_model": None,   # already on this exact printer -- nothing to validate
        "gcode_filament_type": None,
        "owner": (requirements.get("owner") or "").strip() or None,
        "note": clean_note(requirements.get("note")),
        "project": clean_project(requirements.get("project")),
        "reference": clean_reference(requirements.get("reference")),
        "due": clean_due(requirements.get("due")),
        "not_before": clean_job_time(requirements.get("not_before"), "not-before"),
        "finish_by": clean_job_time(requirements.get("finish_by"), "finish-by"),
        "inbox": bool(requirements.get("inbox")),
        "error": None,
    }
    _check_finish_by(job)
    if job["due"]:
        job["priority"] = due_priority(job, time.time())
    with _lock:
        jobs = _load()
        _insert(jobs, job)
        _save(jobs)
    return job


def _print_finishing(printer, job: dict) -> bool:
    """Whether the job's print (by its known id, the printer's live one or the
    stored running row on an orphaned finish) is already ending."""
    pids = {job.get("print_id")}
    ctx = printer.print_context()
    if isinstance(ctx, dict):
        pids.add(ctx.get("print_id"))
    if job.get("status") == "printing":
        saved = printaccount.load_active(printer.id)
        if saved is not None and saved.job_id == job["id"]:
            pids.add(saved.print_id)
    return any(pid and state.is_print_finishing(pid) for pid in pids)


def _apply_label_changes(job: dict, changes: dict) -> None:
    """Validate and apply the note/project/reference/inbox/due/result fields
    and the queue time bounds (not_before, finish_by; #327)."""
    if "note" in changes:
        job["note"] = clean_note(changes["note"])
    if "project" in changes:
        job["project"] = clean_project(changes["project"])
    if "reference" in changes:
        job["reference"] = clean_reference(changes["reference"])
    if "inbox" in changes:
        if changes["inbox"]:
            raise QueueError("A job can only be taken out of the inbox.")
        job["inbox"] = False
    if "due" in changes:
        job["due"] = clean_due(changes["due"])
        if job["due"] and job["status"] in ("queued", "assigned"):
            job["priority"] = due_priority(job, time.time())
    if {"not_before", "finish_by"} & set(changes):
        if job["status"] not in ("queued", "assigned"):
            raise QueueError("The queue times can only be changed while the job is waiting.")
        if "not_before" in changes:
            job["not_before"] = clean_job_time(changes["not_before"], "not-before")
        if "finish_by" in changes:
            job["finish_by"] = clean_job_time(changes["finish_by"], "finish-by")
            if job["finish_by"] is not None:
                _check_finish_by(job)
    if "result" in changes:
        if job["status"] not in FINISHED:
            raise QueueError("Only a finished print can be marked OK or failed.")
        job["result"] = clean_result(changes["result"])


def _update_job_fields(job_id: str, changes: dict) -> dict:
    """Label-only changes (the fields that follow a print). The job is saved
    before the printer handoff, still under the print-fields actor, and rolled
    back if the printer refuses, so the job lock is never held while waiting
    for the printer's loop and a concurrent start cannot read the old labels."""
    label_change = bool(set(changes) & PRINT_LABEL_FIELDS)
    fields = state.print_fields_lock if label_change else contextlib.nullcontext()
    with fields:
        with _lock:
            jobs = _load()
            job = next((j for j in jobs if j["id"] == job_id), None)
            if job is None:
                raise QueueError("Job not found.")
            if label_change and job.get("history_id"):
                raise QueueError("This job's print owns its labels now; edit the print.")
            printing_labels = (
                label_change and not job.get("history_id") and job["status"] == "printing"
                and bool(set(changes) & set(PLANNED_LABEL_FIELDS)))
            printer = state.printers.get(job.get("assigned_printer_id")) if printing_labels else None
            if printing_labels and printer is not None and _print_finishing(printer, job):
                raise QueueError("This print is finishing; try again in a moment.")
            restore = {key: job.get(key) for key in changes}
            if "due" in changes:
                restore["priority"] = job.get("priority")
            _apply_label_changes(job, changes)
            if {"not_before", "finish_by"} & set(changes) and job["status"] == "assigned":
                assigned = state.printers.get(job.get("assigned_printer_id"))
                if not _can_start_at(job, assigned, time.time()):
                    job["status"] = "queued"     # a new bound makes it wait again
                    job["assigned_printer_id"] = None
            planned = planned_labels(job) if printing_labels and printer is not None else None
            _save(jobs)
            saved_job = job
        if planned is not None and printer is not None:
            failure: Exception | None = None
            try:
                accepted = printer.set_print_labels(job_id, planned)
            except Exception as e:
                accepted = False
                failure = e
            if not accepted:
                with _lock:
                    jobs = _load()
                    job = next((j for j in jobs if j["id"] == job_id), None)
                    if job is not None:
                        job.update(restore)
                        _save(jobs)
                if isinstance(failure, printaccount.PrintFinishingError):
                    raise QueueError(str(failure)) from failure
                if failure is not None:
                    raise failure
                raise QueueError("This print is not on that printer anymore; edit the print.")
        return saved_job


def update_job(job_id: str, changes: dict) -> dict:
    """Priority and quantity can be edited any time; a job still in the queue
    can also be moved one place up or down ({"move": "up"|"down"}, see _move)
    or to a place ({"move_to": n}), tied to a printer ({"printer_id": id or ""})
    or cancelled. The note, project and reference can be changed before the
    print starts; from the start on, its print record owns them and
    `prints.edit` is the write path. While a job waits, its not_before and
    finish_by bounds can be changed or cleared; a finish_by needs a print-time
    estimate and must still be reachable. Nothing else is editable once a job
    exists (re-add instead)."""
    if "move" in changes or "move_to" in changes:
        with _lock:
            jobs = _load()
            if "move_to" in changes:
                job = _move_to(jobs, job_id, changes["move_to"])
            else:
                job = _move(jobs, job_id, changes["move"])
            _save(jobs)
        assign_ready_jobs()     # a printer whose job was moved away gets the new first one
        return get_job(job["id"]) or job
    label_change = bool(set(changes) & PRINT_LABEL_FIELDS)
    if changes and set(changes) <= set(LABEL_FIELDS):
        job = _update_job_fields(job_id, changes)
        if {"not_before", "finish_by"} & set(changes):
            assign_ready_jobs()     # clearing a bound or waiting out the pause can make it ready now
            return get_job(job_id) or job
        return job
    fields = state.print_fields_lock if label_change else contextlib.nullcontext()
    with fields, _lock:
        jobs = _load()
        for job in jobs:
            if job["id"] == job_id:
                if label_change and job.get("history_id"):
                    raise QueueError(
                        "This job's print owns its labels now; edit the print.")
                _apply_label_changes(job, changes)
                if job["status"] not in ("queued", "assigned") and changes.get("status") != "cancelled":
                    raise QueueError("That job is no longer in the queue.")
                if "printer_id" in changes:
                    _set_printer(job, changes["printer_id"])
                if "priority" in changes:
                    job["priority"] = clean_priority(changes["priority"])
                if "quantity" in changes:
                    job["quantity"] = max(1, int(changes["quantity"]))
                if changes.get("status") == "cancelled":
                    job["status"] = "cancelled"
                    job["assigned_printer_id"] = None
                    job["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                elif (job.get("finish_by") is not None
                      and {"finish_by", "quantity", "printer_id"} & set(changes)):
                    _check_finish_by(job)
                _save(jobs)
                break
        else:
            raise QueueError("Job not found.")
    if "printer_id" in changes:
        assign_ready_jobs()     # its new printer may be free for it, its old one gets the next job
        return get_job(job_id) or job
    if {"not_before", "finish_by"} & set(changes):
        assign_ready_jobs()     # clearing a bound or waiting out the pause can make it ready now
        return get_job(job_id) or job
    return job


def _active_order(jobs: list) -> list:
    """The jobs still in the queue as the list shows them: the ones ready on a
    printer first, then the waiting ones in queue order."""
    return ([j for j in jobs if j["status"] == "assigned"]
            + _queue_order(jobs))


def _move(jobs: list, job_id: str, direction) -> dict:
    """Swap a job with the one before or after it in the list. It takes over its
    neighbour's priority, so a later job added with a priority still lands where
    that priority says. A job that was ready on a printer and is part of the
    swap goes back to waiting, so the printer is given whichever job is now
    first (assign_ready_jobs, run by update_job right after)."""
    if direction not in ("up", "down"):
        raise QueueError("move must be up or down.")
    order = _active_order(jobs)
    i = next((n for n, j in enumerate(order) if j["id"] == job_id), None)
    if i is None:
        if any(j["id"] == job_id and j.get("inbox") for j in jobs):
            raise QueueError("That job is still in the inbox: send it to the queue first.")
        if any(j["id"] == job_id for j in jobs):
            raise QueueError("That job is no longer in the queue.")
        raise QueueError("Job not found.")
    k = i - 1 if direction == "up" else i + 1
    if not 0 <= k < len(order):
        return order[i]
    slots = [n for n, j in enumerate(jobs) if j["status"] in ("assigned", "queued") and not j.get("inbox")]
    order[i], order[k] = order[k], order[i]
    order[k]["priority"] = order[i].get("priority", 0)
    for j in (order[i], order[k]):
        if j["status"] == "assigned":
            j["status"] = "queued"
            j["assigned_printer_id"] = None
    # write the new order back into the queue's slots in the file, and keep the
    # waiting jobs' priorities falling along it so the file order is the queue order
    for n, j in zip(slots, order):
        jobs[n] = j
    last = None
    for j in jobs:
        if j["status"] == "queued" and not j.get("inbox"):
            if last is not None and j.get("priority", 0) > last:
                j["priority"] = last
            last = j.get("priority", 0)
    return order[k]


def _move_to(jobs: list, job_id: str, place) -> dict:
    """Move a job to this place (0 = first) in the list of jobs still in the
    queue, one swap at a time, so it follows the same rules as _move."""
    try:
        place = int(place)
    except (TypeError, ValueError):
        raise QueueError("move_to must be a number.")
    order = _active_order(jobs)
    i = next((n for n, j in enumerate(order) if j["id"] == job_id), None)
    if i is None:
        if any(j["id"] == job_id and j.get("inbox") for j in jobs):
            raise QueueError("That job is still in the inbox: send it to the queue first.")
        return _move(jobs, job_id, "up")          # same errors as a one-step move
    place = max(0, min(place, len(order) - 1))
    job = order[i]
    for _ in range(abs(place - i)):
        job = _move(jobs, job_id, "up" if place < i else "down")
    return job


def _set_printer(job: dict, printer_id) -> None:
    """Tie a job still in the queue to one printer, or to none (""/None: any
    matching printer). A job ready on another printer goes back to waiting."""
    printer_id = (printer_id or "").strip() or None
    if printer_id and printer_id not in state.printers:
        raise QueueError("No such printer.")
    if job.get("source") == "printer_file" and printer_id != job["printer_id"]:
        raise QueueError("This file is on the printer's own storage and can only print there.")
    job["printer_id"] = printer_id
    if job["status"] == "assigned" and printer_id and job["assigned_printer_id"] != printer_id:
        job["status"] = "queued"
        job["assigned_printer_id"] = None


def print_again(job_id: str, owner: str | None = None) -> dict:
    """Queue a finished job's file once more, with its requirements, project,
    reference and note, at the end of the queue. The old job stays as it is."""
    with _lock:
        jobs = _load()
        old = next((j for j in jobs if j["id"] == job_id), None)
    if old is None:
        raise QueueError("Job not found.")
    if old["status"] not in FINISHED:
        raise QueueError("That job is still in the queue.")
    requirements = {k: old.get(k) for k in ("printer_type", "printer_id", "material", "colour",
                                              "note", "project", "reference", "due")}
    requirements.update(quantity=1, priority=old.get("priority", 0), owner=owner or old.get("owner"))
    if old.get("source") == "printer_file":
        return add_existing_job(old["printer_id"], old["filename"], requirements)
    src = QUEUE_DIR / f"{old.get('run_of') or old['id']}.gcode"
    if not src.exists():
        raise QueueError("The file is no longer kept: add it to the queue again.")
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    copy = QUEUE_DIR / f"again-{uuid.uuid4().hex}.gcode"
    shutil.copyfile(src, copy)
    try:
        return add_job(copy, old["filename"], requirements)
    finally:
        copy.unlink(missing_ok=True)      # add_job moved it in; this only cleans up after a failure


def delete_job(job_id: str) -> None:
    with _lock:
        jobs = _load()
        remaining = [j for j in jobs if j["id"] != job_id]
        if len(remaining) == len(jobs):
            raise QueueError("Job not found.")
        _save(remaining)
    (QUEUE_DIR / f"{job_id}.gcode").unlink(missing_ok=True)
    for ext in _THUMB_EXT.values():
        (QUEUE_DIR / f"{job_id}.thumb.{ext}").unlink(missing_ok=True)


# What the slicer is believed to write into printer_model, per printer_type.
# Not verified against a real exported file from either slicer -- a mismatch
# here degrades to "can't tell" (see _model_matches), it never blocks a job.
_MODEL_HINTS = {
    "cc1": ("centauri carbon",),
    "cc2": ("centauri carbon 2",),
    "prusa": ("prusa",),
    "moonraker": ("klipper", "voron", "ratrig"),  # Moonraker runs many different machines
}


def family_of_model(gcode_printer_model: str | None) -> str | None:
    """The printer type a slicer's printer model points at ("Elegoo Centauri
    Carbon" -> cc1), by the longest matching hint; None when it can't tell."""
    text = (gcode_printer_model or "").lower()
    matches = [(hint, family) for family, hints in _MODEL_HINTS.items() for hint in hints if hint in text]
    return max(matches, key=lambda hf: len(hf[0]))[1] if matches else None


def _model_matches(gcode_printer_model: str | None, printer_type: str) -> bool:
    """True if the model string looks compatible, False if it looks like a
    real mismatch (e.g. "centauri carbon 2" on a cc1), and True (benefit of
    the doubt) if we can't tell -- a missing/unrecognised model never blocks
    a job on its own, since the format isn't verified against real files.
    Some hints are substrings of others (e.g. "centauri carbon" is a prefix
    of "centauri carbon 2"), so the LONGEST matching hint wins, not just any
    match for printer_type's own hints."""
    if not gcode_printer_model:
        return True
    text = gcode_printer_model.lower()
    matches = [(hint, family) for family, hints in _MODEL_HINTS.items() for hint in hints if hint in text]
    if not matches:
        return True
    best_family = max(matches, key=lambda hf: len(hf[0]))[1]
    return best_family == printer_type


def _matches(job: dict, printer) -> bool:
    if job["printer_id"] and job["printer_id"] != printer.id:
        return False
    if job["printer_type"] and job["printer_type"] != printer.printer_type:
        return False
    return _model_matches(job["gcode_printer_model"], printer.printer_type)


def _best_printer_for(job: dict, available: list, now: float | None = None) -> "PrinterConnection | None":
    now = time.time() if now is None else now
    candidates = [p for p in available if _matches(job, p) and _can_start_at(job, p, now)]
    if not candidates:
        return None
    material = (job["material"] or "").lower()
    exact = [p for p in candidates if material and (_spool_material(p) or "").lower() == material]
    return (exact or candidates)[0]


def assign_ready_jobs() -> None:
    """Called periodically: give each queued job, in queue order, the
    best idle printer that's not already holding a different job -- a
    printer whose linked spool matches the job's material is preferred over
    one that doesn't (or can't be checked). Never uploads or starts
    anything -- the job just becomes visible on the printer's card as ready,
    waiting for confirm_plate_cleared()."""
    if not is_enabled("job_queue"):
        return
    with _lock:
        jobs = _load()
        # a printer that was just sent a job may not report printing yet
        assigned_printers = {j["assigned_printer_id"] for j in jobs
                             if j["status"] == "assigned" or (j["status"] == "printing" and not j.get("print_seen"))}
        available = [p for p in state.printers.values()
                     if p.id not in assigned_printers and p.connected
                     and p.to_dict().get("state") in ("idle", "complete", "cancelled")]
        if not available:
            return
        changed = False
        now = time.time()
        for job in _queue_order(jobs):
            printer = _best_printer_for(job, available, now)
            if printer is not None:
                job["status"] = "assigned"
                job["assigned_printer_id"] = printer.id
                available.remove(printer)
                changed = True
                log.debug("[Queue] %s assigned to %s", job.get("filename"), printer.name)
                if not available:
                    break
        if changed:
            _save(jobs)


def assigned_job_for(printer_id: str) -> dict | None:
    for job in _load():
        if job["status"] == "assigned" and job["assigned_printer_id"] == printer_id:
            return job
    return None


PRINT_OPTS = ("leveling", "timelapse", "smooth_plate")


def clean_print_opts(raw) -> dict | None:
    """The start dialog's choices, as start_print_file() takes them: the yes/no options and
    the filament slot per tool (slot_map, checked against the printer by the printer)."""
    if not isinstance(raw, dict):
        return None
    opts = {k: bool(raw.get(k)) for k in PRINT_OPTS}
    if isinstance(raw.get("slot_map"), list):
        opts["slot_map"] = raw["slot_map"]
    return opts


async def confirm_plate_cleared(printer_id: str, print_opts: dict | None = None,
                                job_id: str | None = None, started_by: str | None = None, *,
                                permissions: set[str] | frozenset[str],
                                source: str = "queue") -> dict:
    """The user has cleared the plate and pressed the button on the card:
    actually upload this printer's assigned job and start it (or job_id, a waiting job
    picked further down, see _take_instead), with the options picked in
    the start dialog (filament slots, leveling, ...; None: the printer's defaults). On success,
    the job is "printing" until the printer says the print is over (print_ended).
    If more copies are left, the one started gets its own "printing" entry and the
    job goes back to "queued" for the next time this or another matching printer is free. On failure the job stays "assigned" so the button can be
    pressed again. `source` is what the plugins' print-start check is told:
    "queue" for the card's button, "scheduled" for a planned start (#313)."""
    printer = state.printers.get(printer_id)
    if printer is None:
        raise QueueError("Printer not found.")
    with _lock:
        jobs = _load()
        job = next((j for j in jobs if j["status"] == "assigned" and j["assigned_printer_id"] == printer_id), None)
        if job is None:
            raise QueueError("No job is assigned to this printer.")
        if job_id and job["id"] != job_id:
            job = _take_instead(jobs, job, job_id, printer)
        # The copy that will print gets its own id when more are queued; the
        # printer must carry that id (not the parent's), so the record and its
        # later label edits point at the job that actually printed.
        run_id = uuid.uuid4().hex if job["quantity"] > 1 else job["id"]
        labels = planned_labels(job)
    reason = await plugin_checks.check_print_start(
        printer_id=printer_id, source=source, job_id=job["id"], permissions=permissions)
    if reason is not None:
        raise QueueError(reason)
    # Carry the job, its owner, who pressed start (when not who queued it) and
    # its planned labels into the print as one handoff: the record has them
    # from its start, so the entry it becomes needs nothing copied onto it (#240).
    # The levelling the start dialog chose times the warm-up (#315); None when the file starts itself.
    printer.set_pending_print(
        job.get("owner"), run_id, labels, started_by=started_by or None,
        leveling=bool(print_opts.get("leveling")) if isinstance(print_opts, dict) else None)
    ok = False
    try:
        if job.get("source") == "printer_file":
            # Already on this printer's own storage -- just start it, nothing to upload.
            ok = await printer.start_print_file(job["filename"], print_opts=print_opts)
            fail_msg = "Could not start the print."
        else:
            if not _model_matches(job["gcode_printer_model"], printer.printer_type):
                raise QueueError("This file's printer model does not look compatible with this printer; refusing to send it.")
            path = QUEUE_DIR / f"{job['id']}.gcode"
            if not path.exists():
                raise QueueError("The queued file is missing.")
            if print_opts is None:
                ok = await printer.upload_file(path, job["filename"], start_after=True)
                fail_msg = "Could not upload the file to the printer."
            else:
                ok = await printer.upload_file(path, job["filename"])
                if ok:
                    ok = await printer.start_print_file(job["filename"], print_opts=print_opts)
                    fail_msg = "Upload succeeded but starting the print failed."
                else:
                    fail_msg = "Could not upload the file to the printer."
    except UploadError as e:
        raise QueueError(str(e))
    finally:
        # One clearing point: every path that did not start a print must not
        # leave its job id, owner or labels on the printer for the next print.
        if not ok:
            printer.clear_pending_print()
    with _lock:
        jobs = _load()
        for n, j in enumerate(jobs):
            if j["id"] == job["id"]:
                if not ok:
                    j["error"] = fail_msg
                    break
                j["error"] = None
                if j["quantity"] > 1:
                    # more copies to go: the one now on the printer gets its own
                    # entry, with the id the printer already carries
                    j["quantity"] -= 1
                    j["status"] = "queued"
                    j["assigned_printer_id"] = None
                    run = _started(dict(j, id=run_id, quantity=1, run_of=j["id"]), printer_id)
                    jobs.insert(n, run)
                else:
                    _started(j, printer_id)
                break
        _save(jobs)
    if not ok:
        raise QueueError(fail_msg)
    return job


def _take_instead(jobs: list, ready: dict, job_id: str, printer) -> dict:
    """The user picked a waiting job further down for this free printer (or the
    queue was reordered while the start dialog was open): that job takes the
    printer, and the one that was ready there goes back to waiting in its place.
    Only a waiting job this printer may print. Saved before the upload, like an
    assignment, so a failed start leaves the picked job ready for another try."""
    chosen = next((j for j in jobs if j["id"] == job_id), None)
    if chosen is None or chosen["status"] != "queued" or chosen.get("inbox"):
        raise QueueError("That job is not waiting in the queue any more.")
    if not _matches(chosen, printer):
        raise QueueError("That job can't print on this printer.")
    ready.update(status="queued", assigned_printer_id=None)
    chosen.update(status="assigned", assigned_printer_id=printer.id)
    _save(jobs)
    return chosen


def _started(job: dict, printer_id: str) -> dict:
    job.update(status="printing", assigned_printer_id=printer_id, print_seen=False,
               started_at=time.strftime("%Y-%m-%dT%H:%M:%S"), sent_ts=time.time())
    return job


def _printing_job(jobs: list, printer_id: str) -> dict | None:
    return next((j for j in jobs if j["status"] == "printing" and j["assigned_printer_id"] == printer_id), None)


def print_started(printer_id: str, print_id: str | None = None) -> None:
    """The printer reports a new print running: the job sent to it is really printing.

    The print id is kept on the job from this moment, so a label edit in the
    gap between the printer starting and the history row being written already
    names the print it belongs to (#240 step 2)."""
    with _lock:
        jobs = _load()
        job = _printing_job(jobs, printer_id)
        if job is None:
            return
        changed = False
        if not job.get("print_seen"):
            job["print_seen"] = True
            changed = True
        if print_id and job.get("print_id") != print_id:
            job["print_id"] = print_id
            changed = True
        if changed:
            _save(jobs)


def print_ended(printer_id: str, end_state: str, message: str | None = None) -> None:
    """The print on this printer is over ("complete", "error" or "cancelled", as in the
    history): the queue job that was printing there is done, failed or stopped."""
    with _lock:
        jobs = _load()
        job = _printing_job(jobs, printer_id)
        if job is None:
            return
        job["status"] = {"complete": "done", "error": "error"}.get(end_state, "stopped")
        job["error"] = message if job["status"] == "error" else None
        job["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        _save(jobs)


def preview_labels(job_id: str, fields: dict) -> dict | None:
    """The job's planned labels after applying `fields`, without writing.
    None when the job was removed. Lets `prints.edit` update the print before
    the job mirror, so a refused print edit leaves the job untouched."""
    with _lock:
        jobs = _load()
        job = next((j for j in jobs if j["id"] == job_id), None)
        if job is None:
            return None
        copy = dict(job)
        for field, stored in PRINT_LABELS.items():
            if field not in fields:
                continue
            value = fields[field]
            if field == "reference":
                value = value or None
            copy[stored] = value
        return planned_labels(copy)


def mirror_labels(job_id: str, fields: dict) -> dict | None:
    """The print owns its labels once it started; the job keeps the card's copy.

    `prints.edit` is the caller, after it wrote the print, so the two cannot
    drift. Only what differs is written. A job that was removed returns None
    and does not block the print edit."""
    with _lock:
        jobs = _load()
        job = next((j for j in jobs if j["id"] == job_id), None)
        if job is None:
            return None
        changed = False
        for field, stored in PRINT_LABELS.items():
            if field not in fields:
                continue
            value = fields[field]
            if field == "reference":
                value = value or None           # the job's empty reference is None
            if job.get(stored) != value:
                job[stored] = value
                changed = True
        if changed:
            _save(jobs)
    return job


def link_print(print_id: str, job_id: str) -> None:
    """The history row a job's print became exists now: remember which one.

    Sent after the append (``print_record_changed``), so the id always names a
    row; a start that wrote no entry gets no link. The labels themselves are
    not copied here: they have been on the print record since its start.
    """
    with _lock:
        jobs = _load()
        job = next((j for j in jobs if j["id"] == job_id), None)
        if job is None or job.get("history_id") == print_id:
            return
        job["history_id"] = print_id
        _save(jobs)


def expire_unstarted(now: float | None = None) -> None:
    """A job sent to a printer that never began printing it isn't left "printing" forever."""
    now = time.time() if now is None else now
    with _lock:
        jobs = _load()
        changed = False
        for j in jobs:
            if (j["status"] == "printing" and not j.get("print_seen")
                    and now - j.get("sent_ts", now) > START_TIMEOUT_S):
                j["status"] = "error"
                j["error"] = "The printer never started this print."
                j["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                # A start that returned ok but never became a print must not
                # leave its ids for the next one either.
                pr = state.printers.get(j.get("assigned_printer_id"))
                if pr is not None and getattr(pr, "_pending_job_id", None) == j["id"]:
                    pr.clear_pending_print()
                changed = True
        if changed:
            _save(jobs)


async def assign_loop() -> None:
    while True:
        await asyncio.sleep(15)
        try:
            expire_unstarted()
            apply_due_priorities()
            assign_ready_jobs()
        except Exception as e:
            log.warning(f"[Queue] assign_ready_jobs failed: {type(e).__name__}: {e}")
