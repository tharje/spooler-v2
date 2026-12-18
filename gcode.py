"""
G-code metadata: pull slicer-written config/summary comments out of a file
without loading the whole thing.

OrcaSlicer and ElegooSlicer (both Bambu-Studio-derived) write their config
and a print summary as "; key = value" comments, mostly in a block near the
end of the file. The exact key names here are the commonly documented ones
for that slicer family; they have not been verified against a real exported
file from either slicer (no fixture file was available while writing this)
-- keys that don't match silently give a partial result rather than failing,
so it degrades gracefully if a key is named differently than expected here.
"""

import base64
import binascii
import bisect
import hashlib
import json
import re
from pathlib import Path

from persistence import DATA_DIR, _atomic_write

GCODE_META_FILE = DATA_DIR / "gcode_meta.json"
HEAD_BYTES = 64 * 1024
TAIL_BYTES = 512 * 1024
THUMB_BYTES = 4 * 1024 * 1024      # slicers put their preview pictures at the top
# Bumped when the parse learns new keys or reads a value differently, so cached
# parses are redone. 6: pause layers from ``;LAYER_CHANGE`` when the file has
# no per-layer ``;LAYER:N`` (#173). 7: the time map per layer (#158).
# 8: a pause counts on the layer the printer stops at, and the time map follows (#303).
META_VERSION = 8
# The cache keeps the newest parses only: one entry per uploaded file would
# otherwise grow forever, and each holds a per-layer time map (#158). Generous,
# because a printer can print a file uploaded long ago (cached_meta).
META_CACHE_KEEP = 500

# A pause the slicer intends the user to act on: Orca/Elegoo's M600 (after a
# ";PAUSE_PRINT" comment), a bare M600, Marlin's M0/M1, Klipper's M400 U1.
# The comment-only form (e.g. "; machine_pause_gcode = M600") is not a pause.
_LAYER_RE = re.compile(r";LAYER:(\d+)")
_PAUSE_CMD_RE = re.compile(r"^(?:M600(?:\s|$)|M0(?:\s|$)|M1(?:\s|$)|M400\s+U1(?:\s|$))")
# The slicer's own time position, "M73 P<percent> R<min>": ElegooSlicer and
# OrcaSlicer 2.5 write one whenever the percent or the minute changes; older
# Orca and Prusa profiles only the first and last line.
_M73_RE = re.compile(r"^M73\s+P(\d+)(?:\s+R(\d+))?\s*$")

# "; key = value" or "; key: value", key may contain letters/digits/underscore.
_LINE_RE = re.compile(rb"^\s*;\s*([A-Za-z0-9_ ()\[\]]+?)\s*[=:]\s*(.+?)\s*$")

_KEYS = {
    "filament used [mm]":                   "filament_used_mm",
    "filament used [g]":                    "filament_used_g_tools",   # one per filament: "10.10, 20.30"
    "total filament used [g]":              "filament_used_g",
    "estimated printing time (normal mode)": "estimated_time",
    "filament_type":                        "filament_type",
    "filament_density":                     "filament_density",
    "filament_colour":                      "filament_colour",
    "printer_model":                        "printer_model",
    "total layer number":                   "layers",            # OrcaSlicer/ElegooSlicer header
    "layer_height":                         "layer_height",
    "max_z_height":                         "max_z",
    "nozzle_diameter":                      "nozzle_diameter",
    "time":                                 "time_s",            # Cura: ";TIME:3352"
    "layer_count":                          "layers",            # Cura: ";LAYER_COUNT:200"
    "filament used":                        "filament_used_m",   # Cura: ";Filament used: 9.02m"
}

_NUMERIC = ("filament_used_mm", "filament_used_g", "filament_density", "layer_height",
            "max_z", "nozzle_diameter", "filament_used_m", "time_s", "layers")


def _decode_lines(blob: bytes):
    for raw_line in blob.split(b"\n"):
        m = _LINE_RE.match(raw_line.strip(b"\r"))
        if m:
            yield m.group(1).decode("utf-8", "replace").strip().lower(), \
                  m.group(2).decode("utf-8", "replace").strip()


def parse_gcode_meta(head: bytes, tail: bytes) -> dict:
    """Pure function: scan the first ~64 kB and last ~512 kB of a g-code file
    for the slicer's own comment lines and return whatever of the known keys
    were found. Multi-material values (semicolon-separated lists, e.g. two
    colours for a dual-material print) are kept as the raw semicolon-joined
    string, not split -- callers that need a single value use the first
    entry. Missing keys are simply absent from the result."""
    found: dict = {}
    for blob in (head, tail):
        for key, value in _decode_lines(blob):
            field = _KEYS.get(key)
            if field and field not in found:
                found[field] = value
    for numeric_field in _NUMERIC:
        if numeric_field in found:
            try:
                found[numeric_field] = float(found[numeric_field].split(";")[0].split(",")[0].rstrip("m"))
            except ValueError:
                del found[numeric_field]
    if "layers" in found:
        found["layers"] = int(found["layers"])
    if "filament_used_g_tools" in found:
        try:
            tools = [float(x) for x in re.split(r"[;,]", found["filament_used_g_tools"]) if x.strip()]
        except ValueError:
            tools = []
        if tools:
            found["filament_used_g_tools"] = tools
            found.setdefault("filament_used_g", round(sum(tools), 2))
        else:
            del found["filament_used_g_tools"]
    return found


# "; thumbnail begin 144x144 4772" (OrcaSlicer, ElegooSlicer, PrusaSlicer, Cura),
# "; thumbnail_JPG begin ..." (PrusaSlicer), "; png begin ..." / "; jpg begin ..." (older Elegoo).
_THUMB_BEGIN = re.compile(rb"^;\s*(thumbnail(?:_([A-Za-z]+))?|png|jpg)\s+begin\s+(\d+)\s*[x*]\s*(\d+)", re.I)
_THUMB_END = re.compile(rb"^;\s*(thumbnail(?:_[A-Za-z]+)?|png|jpg)\s+end", re.I)


def extract_thumbnail(head: bytes) -> tuple[str, bytes] | None:
    """Pure function: the largest PNG or JPEG preview picture a slicer wrote
    into the top of a g-code file, as (mime type, bytes), or None. Other
    picture formats (QOI, ...) are skipped."""
    best: tuple[int, str, bytes] | None = None
    lines = head.split(b"\n")
    i = 0
    while i < len(lines):
        m = _THUMB_BEGIN.match(lines[i].strip())
        i += 1
        if not m:
            continue
        chunks = []
        while i < len(lines) and not _THUMB_END.match(lines[i].strip()):
            chunks.append(lines[i].strip().lstrip(b";").strip())
            i += 1
        try:
            data = base64.b64decode(b"".join(chunks), validate=False)
        except (binascii.Error, ValueError):
            continue
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif data.startswith(b"\xff\xd8"):
            mime = "image/jpeg"
        else:
            continue
        area = int(m.group(3)) * int(m.group(4))
        if best is None or area > best[0]:
            best = (area, mime, data)
    return (best[1], best[2]) if best else None


def thumbnail_for_file(path: Path) -> tuple[str, bytes] | None:
    with open(path, "rb") as f:
        return extract_thumbnail(f.read(THUMB_BYTES))


def first_value(meta: dict, field: str) -> str | None:
    """A multi-material field (e.g. "PLA;PETG") reduced to its first entry."""
    value = meta.get(field)
    return value.split(";")[0].strip() if value else None


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def scan_pauses(path: Path) -> list:
    """The slicer's pauses in a file (see scan_file)."""
    return scan_file(path)["pauses"]


def scan_file(path: Path) -> dict:
    """One pass over a file: {"pauses", "time_map"}.

    pauses: the slicer's pauses, as [{"line", "layer", "z", "pct"}], sorted.

    Orca/Elegoo writes ``;PAUSE_PRINT`` before the ``M600`` it runs, so the two
    count as one pause. ``M0``/``M1`` and Klipper's ``M400 U1`` are pauses too.
    ``layer`` counts from 0; the printer (``CurrentLayer``) and the slicer count
    the same layer from 1. Orca, Elegoo, Bambu and Prusa slicers write
    ``;LAYER_CHANGE`` at every layer, and the count of those is the layer: their
    own ``;LAYER:N`` is a profile's choice (Elegoo's writes ``layer_num+1``, a
    Klipper-style one only ``;LAYER:0`` in the header, #173, #303). Without
    ``;LAYER_CHANGE`` (Cura) the ``;LAYER:N`` comment above the pause is the
    layer, which Cura numbers from 0.
    ``pct`` is the slicer's own time position (from its ``M73 P`` lines), which
    is what the card's time-based progress bar needs; it is absent when the
    file has no usable time map.

    time_map: {"total_s", "layer_start_s"} -- the slicer's total time and, per
    layer (0-based, as the pauses), the slicer time at which it starts (#158);
    None without a dense map. A full pass: the file is only local when Spooler
    receives it."""
    pauses = []
    points = []                  # (line, M73 P): the slicer's time map
    minutes: list = []               # (line, R): where the slicer's minutes left first drop to R
    layer_starts: dict = {}      # layer -> the line it starts on
    total_s = None               # the slicer's exact total, from the header
    number = 0
    numbered = None              # the last ;LAYER:N (Cura's layer, from 0)
    numbered_starts: dict = {}   # layer -> line, by ;LAYER:N
    layer_changes = 0            # ``;LAYER_CHANGE`` seen: the layer, where a file has them
    z = None
    raw = []                     # (pause, its ;LAYER:N, its ;LAYER_CHANGE count)
    with open(path, encoding="utf-8", errors="replace") as f:
        for number, line in enumerate(f, 1):
            s = line.strip()
            m = _LAYER_RE.match(s) if s.startswith(";") else None
            if m:
                numbered = int(m.group(1))
                numbered_starts.setdefault(numbered, number)
            elif s.startswith(";LAYER_CHANGE"):
                layer_starts.setdefault(layer_changes, number)
                layer_changes += 1
            elif s.startswith(";Z:"):
                z = s[3:].strip()
            elif s.startswith("; estimated printing time (normal mode)"):
                total_s = _duration_s(s.split("=", 1)[-1])
            elif s.startswith(";") or not s:
                continue
            elif (m73 := _M73_RE.match(s)):
                points.append((number, int(m73.group(1))))
                if m73.group(2) is not None and (not minutes or int(m73.group(2)) < minutes[-1][1]):
                    minutes.append((number, int(m73.group(2))))
            elif _PAUSE_CMD_RE.match(s):
                pause = {"line": number, "layer": None, "z": z}
                pauses.append(pause)
                raw.append((pause, numbered, layer_changes))
    for pause, n, changes in raw:
        pause["layer"] = (changes - 1 if changes else None) if layer_changes else n
    if not layer_changes:
        layer_starts = numbered_starts
    if len(points) >= 3:
        _add_time_positions(pauses, points)
    return {"pauses": pauses, "time_map": _time_map(minutes, layer_starts, total_s, number)}


def filament_tools(meta: dict) -> list[dict]:
    """The slicer's filament list as one item per tool: t, colour, material and
    (when the slice reports per-tool use) grams. Entries with neither colour nor
    material are skipped; an empty filament slot is not a tool."""
    colours = [c.strip() for c in (meta.get("filament_colour") or "").split(";")]
    types = [t.strip() for t in (meta.get("filament_type") or "").split(";")]
    grams = meta.get("filament_used_g_tools") or []
    per_tool = len(grams) == len(colours) and len(grams) > 1
    return [{"t": i, "color": c if re.fullmatch(r"#[0-9A-Fa-f]{6}", c) else "",
             "name": types[i] if i < len(types) else "",
             **({"g": grams[i]} if per_tool else {})}
            for i, c in enumerate(colours) if c or (i < len(types) and types[i])]


def planned_time_s(meta: dict) -> int | None:
    """The slicer's estimate of the whole print in seconds: its "estimated
    printing time" line, else Cura's ;TIME:. None when the file has neither."""
    est = _duration_s(meta.get("estimated_time") or "")
    if est is None and meta.get("time_s") is not None:
        est = int(meta["time_s"])
    return est


def _duration_s(text: str) -> int | None:
    """ "1h 8m 44s" (or "2d 3h 1m 0s") -> seconds, None if there is none."""
    parts = re.findall(r"(\d+)\s*([dhms])", text or "")
    unit = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    return sum(int(n) * unit[u] for n, u in parts) if parts else None


def _time_map(minutes: list, layer_starts: dict, total_s: int | None, last_line: int) -> dict | None:
    """Each layer's start in the slicer's own time, interpolated by line between
    the minute marks. M73's R is the minutes left rounded down (37m 36s is
    R37), so R first drops to r with r+1 minutes left; the first mark is the
    start and the file's last line the end. The total is the header's exact
    figure, else half a minute past the first R. Needs a mark per minute or so:
    a first-and-last map, or one with layers missing, says nothing about the
    middle."""
    if len(minutes) < 3 or not layer_starts or minutes[-1][1] != 0:
        return None
    first_r = minutes[0][1]
    total = total_s if total_s and first_r * 60 <= total_s < (first_r + 1) * 60 else first_r * 60 + 30
    marks = [(minutes[0][0], 0.0)] + [(n, total - (r + 1) * 60.0) for n, r in minutes[1:]]
    marks.append((max(last_line, marks[-1][0] + 1), float(total)))
    lines = [n for n, _ in marks]
    starts = []
    for layer in range(max(layer_starts) + 1):
        if layer not in layer_starts:
            return None
        n = layer_starts[layer]
        i = bisect.bisect_right(lines, n)
        if i == 0:
            starts.append(0.0)
            continue
        if i == len(marks):
            starts.append(float(total))
            continue
        (l0, t0), (l1, t1) = marks[i - 1], marks[i]
        starts.append(round(t0 + (t1 - t0) * (n - l0) / (l1 - l0), 1))
    return {"total_s": total, "layer_start_s": starts}


def _add_time_positions(pauses: list, points: list) -> None:
    """Fill in each pause's ``pct`` from the surrounding M73 P points.

    ElegooSlicer emits them about once a minute, so a pause falls between two
    points and is interpolated. A two-point map (Orca/Prusa write only the
    first and last line) says nothing about the middle and is ignored."""
    lines = [n for n, _ in points]
    for p in pauses:
        i = bisect.bisect_left(lines, p["line"])
        if i == 0 or i == len(points):
            continue
        (l0, v0), (l1, v1) = points[i - 1], points[i]
        p["pct"] = round(v0 + (v1 - v0) * (p["line"] - l0) / (l1 - l0), 1)


def meta_for_file(path: Path, filename: str) -> dict:
    """Parse (or reuse a cached parse of) a g-code file's metadata, keyed by
    filename + its sha256 so a re-upload of the same content never re-parses."""
    digest = file_sha256(path)
    cache_key = f"{filename}:{digest}"
    cache = _load_cache()
    # An entry from an older parser (fewer keys) is read again; one from a
    # file that is gone stays as it is for cached_meta().
    if cache_key in cache and cache[cache_key].get("_v") == META_VERSION:
        return _public(cache[cache_key])
    size = path.stat().st_size
    with open(path, "rb") as f:
        head = f.read(HEAD_BYTES)
        if size > HEAD_BYTES:
            f.seek(max(size - TAIL_BYTES, HEAD_BYTES))
        tail = f.read(TAIL_BYTES)
    meta = parse_gcode_meta(head, tail)
    try:
        scanned = scan_file(path)
        meta["pauses"], meta["time_map"] = scanned["pauses"], scanned["time_map"]
    except OSError:
        meta["pauses"], meta["time_map"] = [], None
    cache.pop(cache_key, None)                 # re-insert: newest last, for cached_meta()
    cache[cache_key] = {**meta, "_v": META_VERSION}
    for old in list(cache)[:max(0, len(cache) - META_CACHE_KEEP)]:
        del cache[old]                          # oldest first
    _save_cache(cache)
    return meta


def cached_meta(filename: str) -> dict:
    """The metadata parsed most recently for a file of this name (any content),
    or {} if Spooler never saw it -- e.g. a file sent to the printer by a
    slicer directly. For figures the printer itself doesn't report."""
    found: dict = {}
    for key, meta in _load_cache().items():
        if key.rsplit(":", 1)[0] == filename and isinstance(meta, dict):
            found = meta            # insertion order: the last one is the newest
    return _public(found)


def _load_cache() -> dict:
    try:
        return json.loads(GCODE_META_FILE.read_text())
    except Exception:
        return {}


def _save_cache(cache: dict) -> None:
    _atomic_write(GCODE_META_FILE, json.dumps(cache, indent=1))


def _public(meta: dict) -> dict:
    return {k: v for k, v in meta.items() if k != "_v"}
