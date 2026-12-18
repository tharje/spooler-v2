"""canvas_autolink.py — link the matching Spoolman spool when a Canvas slot changes.

A channel (wired in notify/channels.py) on status_update. A slot's record only
changes when someone scans an RFID tag or sets the slot on the printer, and it
stays after the spool is pulled (CC2, firmware 02.01.01.07 and 02.01.01.13),
so a changed record means "this is what's in the slot now". Only printers that
declare the canvas_records capability are watched.

When a slot's record changes:
- one spool has its material and a close color: link it to the slot and
  unlink it from any other slot;
- several match: link none and ask on the printer card (state.tray_choices);
- none match: link none.
When the spool linked to the slot has another material, is archived, or the
slot reported empty since the last record (the spool was pulled out), the
link is cleared, so the next print isn't booked to a spool that's gone. The
same goes for a color beyond MAX_COLOR_DISTANCE: the printer's record wins.
When the color is close but another spool has the exact one, it stays linked
and the card asks.

A restart makes no new links on its own, but it does check the stored ones
against the first record: a link that record contradicts is dropped, and
re-linked like a scan when auto-link is on. That check runs whether or not
auto-link is on — the printer is the truth about what is in a slot, auto-link
only decides whether new links are made. Turning auto-link back on does not
repeat that check: a contradiction was already dropped while it was off.
A record that goes blank changes nothing. If Spoolman can't be reached, the
change is logged and kept for the next status (at most once every RETRY_AFTER
seconds), and can always be linked by hand with Link Spool.
"""

import asyncio
import logging
import re
import time
from collections import Counter

import features
import spoolman
import state
import tray_links
from tray_links import broadcast_printer, set_tray_choices, set_tray_link_held, tray_link

log = logging.getLogger(__name__)

FEATURE = "canvas_autolink"

# printer id -> {tray id: the slot's last complete record, or None}
_last: dict[str, dict[int, tuple | None]] = {}
# printer id -> slots that reported empty (status 0) since their last record
_emptied: dict[str, set[int]] = {}
# printer id -> when a failed Spoolman check may run again (monotonic)
_retry_after: dict[str, float] = {}
# printer ids whose "watching N slot(s)" line has already been logged
_announced: set[str] = set()
_lock = asyncio.Lock()

# A status arrives every second or two; a down Spoolman must not be asked on
# every one. The change stays pending, so it is checked when the window ends.
RETRY_AFTER = 30.0

_HEX = re.compile(r"^[0-9A-F]{6}([0-9A-F]{2})?$")

# CIE76 color difference. A slot set on the screen gets one of the printer's
# preset colors, which is rarely the spool's Spoolman color: the preset gray
# #898989 is 3.5 from #808080 and 9.2 from #A1A1A1. Two spools this close
# both match, so the card asks.
MAX_COLOR_DISTANCE = 10.0


def reset() -> None:
    """Forget every remembered slot (tests, and a re-wire)."""
    global _lock
    _last.clear()
    _emptied.clear()
    _retry_after.clear()
    _announced.clear()
    state.tray_choices.clear()
    _lock = asyncio.Lock()
    tray_links.reset()


def norm_color(value) -> str | None:
    """'#5b4bb0', '5B4BB0' -> '#5B4BB0'. Spoolman may add an alpha byte
    ('5B4BB0FF'), which is dropped. Anything else -> None."""
    if not value:
        return None
    h = str(value).strip().lstrip("#").upper()
    return f"#{h[:6]}" if _HEX.match(h) else None


def _slot(key) -> str:
    """A tray id or key as the slot number people see (3 or '3' is slot 4)."""
    try:
        return str(int(key) + 1)
    except (TypeError, ValueError):
        return str(key)


def _lab(color: str) -> tuple:
    """'#RRGGBB' -> CIELAB (D65)."""
    rgb = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    xyz = ((r * 0.4124 + g * 0.3576 + b * 0.1805) / 0.95047,
           r * 0.2126 + g * 0.7152 + b * 0.0722,
           (r * 0.0193 + g * 0.1192 + b * 0.9505) / 1.08883)
    fx, fy, fz = [t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116 for t in xyz]
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def color_distance(a: str, b: str) -> float:
    """CIE76 difference between two normalized colors (0 = the same)."""
    return sum((x - y) ** 2 for x, y in zip(_lab(a), _lab(b))) ** 0.5


def _words(material) -> list:
    return re.findall(r"[A-Z0-9]+", str(material or "").upper())


def material_matches(slot_material, spool_material) -> bool:
    """The slot's material appears as whole words in the spool's: PLA matches
    'PLA+' and 'Silk PLA', PLA-CF needs 'PLA-CF', PA never matches 'PPA'."""
    slot, spool = _words(slot_material), _words(spool_material)
    n = len(slot)
    return n > 0 and any(spool[i:i + n] == slot for i in range(len(spool) - n + 1))


def identity(tray: dict) -> tuple | None:
    """Every field of the slot's record except its id and status (which
    changes on its own while printing), or None when the record has no
    material or no valid color."""
    if not tray.get("material") or not norm_color(tray.get("color")):
        return None
    return tuple(sorted((k, v) for k, v in tray.items() if k not in ("id", "status")))


def _spool_colors(spool: dict) -> set:
    colors = {norm_color(spool.get("color_hex"))}
    multi = spool.get("multi_color_hexes") or ""
    if isinstance(multi, str):
        multi = multi.split(",")
    colors.update(norm_color(c) for c in multi)
    colors.discard(None)
    return colors


def near_match(tray: dict, spool: dict) -> bool:
    """The slot's record could be this spool: a material word matches and one of the
    spool's colors is within MAX_COLOR_DISTANCE."""
    color = norm_color(tray.get("color"))
    if color is None or not material_matches(tray.get("material"), spool.get("material")):
        return False
    return any(color_distance(color, c) <= MAX_COLOR_DISTANCE for c in _spool_colors(spool))


def still_fits(tray: dict, spool: dict | None) -> bool:
    """The printer's record still fits this spool: it is known, not archived, and
    its material and color agree."""
    if spool is None or spool.get("archived"):
        return False
    return near_match(tray, spool)


def candidates(tray: dict, index: dict) -> list:
    """Spools that aren't archived and have the slot's material and a color
    within MAX_COLOR_DISTANCE. When some have the exact color (a tag reports
    its filament's own color), only those count. No other ranking: a Matte
    PLA tag may report plain PLA, so a black PLA and a black PLA-CF are a tie.
    A spool Spoolman counts as empty still counts, since its weight may be
    wrong."""
    color = norm_color(tray.get("color"))
    if color is None:
        return []
    near = {}
    for sid, sp in index.items():
        if sp.get("archived") or not material_matches(tray.get("material"), sp.get("material")):
            continue
        d = min((color_distance(color, c) for c in _spool_colors(sp)), default=None)
        if d is not None and d <= MAX_COLOR_DISTANCE:
            near[sid] = d
    exact = [sid for sid, d in near.items() if d == 0]
    return sorted(exact or near)


def contradicted(pid: str, trays: dict, index: dict, pulled=frozenset()) -> dict:
    """The slots whose stored link the printer's record rules out.

    A linked spool that is still one of the candidates keeps its link (the card
    asks when several match). `pulled` holds slots that reported empty since
    their last record: a spool taken out is gone even when the next record would
    still fit it. A blank record says nothing and keeps the link.
    """
    out = {}
    for tid, tray in trays.items():
        current = tray_link(pid, tid)
        if current is None or identity(tray) is None:
            continue
        if current in candidates(tray, index):
            continue
        if tid in pulled or not still_fits(tray, index.get(current)):
            out[tid] = tray
    return out


async def _unlink_held(pid: str, trays: dict) -> None:
    """Unlink each slot, for a caller that holds tray_links.lock."""
    for tid, tray in trays.items():
        current = tray_link(pid, tid)
        await set_tray_link_held(pid, tid, None, release_previous=True)
        log.info(f"[Canvas auto-link] {pid} slot {_slot(tid)}: the printer reports "
                 f"{tray.get('material')} {norm_color(tray.get('color'))}, "
                 f"so spool {current} was unlinked")


async def _drop_contradicted(pid: str, trays: dict, index: dict,
                             pulled=frozenset()) -> None:
    """Unlink the slots whose record the stored spool contradicts, in one lock."""
    async with tray_links.lock:
        await _unlink_held(pid, contradicted(pid, trays, index, pulled))


async def _check_stored(pid: str, linked: dict, index: dict, enabled: bool) -> None:
    """A restart: the printer's first record decides whether each stored link still fits.

    One lock around the comparison and the writes, so a Link Spool made meanwhile
    waits and then stands. With auto-link on the contradicted slots are relinked
    like a scan; the old link is still known then, so the relink is a swap and a
    running print keeps its usage on the spool it was booked to.
    """
    async with tray_links.lock:
        gone = contradicted(pid, linked, index)
        if not gone:
            return
        if enabled:
            await _apply_held(pid, gone, index, pulled=set())
            return
        await _unlink_held(pid, gone)


async def _checked_index(pid: str, trays: dict, first: bool):
    """The Spoolman index, or None after logging why the check cannot run.

    A failed check backs off for RETRY_AFTER seconds; the caller keeps the change
    pending, so it runs again when Spoolman is back.
    """
    if _retry_after.get(pid, 0.0) > time.monotonic():
        return None
    try:
        index = await asyncio.to_thread(spoolman.fetch_spool_index)
    except Exception as e:
        _retry_after[pid] = time.monotonic() + RETRY_AFTER
        if first:
            log.warning(f"[Canvas auto-link] {pid}: cannot check {len(trays)} link(s), "
                        f"Spoolman is unreachable ({e})")
        else:
            slots = ", ".join(_slot(tid) for tid in trays)
            log.warning(f"[Canvas auto-link] {pid} slot {slots} changed, but Spoolman "
                        f"is unreachable ({e}): link it with Link Spool; it is checked "
                        f"again in {RETRY_AFTER:.0f} s")
        return None
    _retry_after.pop(pid, None)
    return index


async def on_status(payload: dict) -> None:
    """status_update subscriber: compare each slot with what was seen last."""
    pid = payload.get("printer_id")
    if not pid:
        return
    printer = payload.get("printer") or {}
    canvas = printer.get("canvas")
    if not canvas or "canvas_records" not in (printer.get("capabilities") or ()):
        return
    trays = {t["id"]: t for t in canvas.get("trays") or []
             if isinstance(t, dict) and isinstance(t.get("id"), int)}
    if not trays:
        return

    async with _lock:
        emptied = _emptied.setdefault(pid, set())
        emptied.update(tid for tid, t in trays.items() if t.get("status") == 0)
        prev = _last.get(pid)
        first = prev is None
        if prev is None:
            prev = {tid: identity(t) for tid, t in trays.items()}
            if pid not in _announced:
                _announced.add(pid)
                log.info(f"[Canvas auto-link] {pid}: watching {len(trays)} slot(s)")
            changed: dict[int, dict] = {}
        else:
            changed = {}
            for tid, tray in trays.items():
                ident = identity(tray)
                if tid not in prev:
                    prev[tid] = ident     # a slot seen for the first time is only remembered
                elif ident is not None and ident != prev[tid]:
                    changed[tid] = tray   # committed once the change is checked

        enabled = features.is_enabled(FEATURE)

        if first:
            # A restart makes no new links, but it checks the stored ones against the first
            # record: the printer is the truth about what is in a slot. Until that check runs,
            # the first look stays pending (prev is not stored), so a Spoolman that is down at
            # startup is tried again instead of leaving a stale link until the slot changes.
            if features.is_enabled("spoolman"):
                linked = {tid: t for tid, t in trays.items() if tray_link(pid, tid) is not None}
                if linked:
                    index = await _checked_index(pid, linked, first=True)
                    if index is None:
                        return
                    try:
                        await _check_stored(pid, linked, index, enabled)
                    except Exception:
                        _retry_after[pid] = time.monotonic() + RETRY_AFTER
                        log.error(f"[Canvas auto-link] {pid}: checking the stored links failed; "
                                  f"retrying in {RETRY_AFTER:.0f} s", exc_info=True)
                        return
            _last[pid] = prev
            if not enabled and state.tray_choices.pop(pid, None):
                await broadcast_printer(pid)
            return

        if not enabled:
            # Auto-link is off, but a link the printer contradicts is still not kept.
            linked = {tid: t for tid, t in changed.items() if tray_link(pid, tid) is not None}
            unchecked: set[int] = set()
            if linked and features.is_enabled("spoolman"):
                index = await _checked_index(pid, linked, first=False)
                if index is None:
                    unchecked = set(linked)   # keep the change, so it is checked again
                else:
                    pulled = emptied & linked.keys()
                    try:
                        await _drop_contradicted(pid, linked, index, pulled)
                    except Exception:
                        unchecked = set(linked)
                        _retry_after[pid] = time.monotonic() + RETRY_AFTER
                        log.error(f"[Canvas auto-link] {pid}: dropping a contradicted link "
                                  f"failed; retrying in {RETRY_AFTER:.0f} s", exc_info=True)
            for tid, tray in changed.items():
                if tid not in unchecked:
                    prev[tid] = identity(tray)
            emptied.difference_update(tid for tid in changed if tid not in unchecked)
            if state.tray_choices.pop(pid, None):
                await broadcast_printer(pid)
            return

        if not changed:
            return
        pulled = emptied & changed.keys()
        index = await _checked_index(pid, changed, first=False)
        if index is None:
            return                            # keep prev and emptied, so the change retries
        try:
            await _apply(pid, changed, index, pulled)
        except Exception:
            _retry_after[pid] = time.monotonic() + RETRY_AFTER
            log.error(f"[Canvas auto-link] {pid}: applying a slot change failed; "
                      f"retrying in {RETRY_AFTER:.0f} s", exc_info=True)
            return
        for tid, tray in changed.items():
            prev[tid] = identity(tray)
        emptied.difference_update(changed)


async def _apply(pid: str, changed: dict, index: dict, pulled: set) -> None:
    # Held from the decision to the last question: a Link Spool made meanwhile
    # waits, then answers the question instead of being undone by it.
    async with tray_links.lock:
        await _apply_held(pid, changed, index, pulled)


async def _apply_held(pid: str, changed: dict, index: dict, pulled: set) -> None:
    plan, ask, clear = {}, {}, set()
    for tid, tray in changed.items():
        found = candidates(tray, index)
        current = tray_link(pid, tid)
        what = f"{tray.get('material')} {norm_color(tray.get('color'))}"
        if current is not None and current not in found:
            if tid in pulled or not still_fits(tray, index.get(current)):
                clear.add(tid)
            else:
                # A close color, but another spool has the exact one: ask, keep the link.
                ask[tid] = sorted({current, *found})
                log.info(f"[Canvas auto-link] {pid} slot {_slot(tid)} is now {what}: linked "
                         f"spool {current} is close, asking which one")
                continue
        if len(found) == 1:
            plan[tid] = found[0]
        elif found:
            ask[tid] = found
            log.info(f"[Canvas auto-link] {pid} slot {_slot(tid)} is now {what}: "
                     f"spools {', '.join(map(str, found))} match, asking which one")
        else:
            log.info(f"[Canvas auto-link] {pid} slot {_slot(tid)} is now {what}: no spool matches")

    # Two slots that changed together and match the same one spool: ask both.
    counts = Counter(plan.values())
    for tid, sid in list(plan.items()):
        if counts[sid] > 1:
            del plan[tid]
            ask[tid] = [sid]

    # A spool moving to another slot in this batch isn't released: that would
    # race with setting its new location.
    moving = set(plan.values())
    for tid in clear - plan.keys():
        current = tray_link(pid, tid)
        await set_tray_link_held(pid, tid, None, release_previous=current not in moving)
        log.info(f"[Canvas auto-link] {pid} slot {_slot(tid)}: unlinked spool {current}, "
                 f"which was pulled out or has another material")
    for tid, sid in plan.items():
        key = str(tid)
        current = tray_link(pid, key)
        if current != sid:
            # A tag read for the first time takes the print's unknown usage;
            # replacing one spool with another is a physical swap, so only
            # the rest of the print goes to the new one.
            await set_tray_link_held(pid, tid, sid, release_previous=current not in moving,
                                     mode="correct" if current is None else "swap")
            log.info(f"[Canvas auto-link] {pid} slot {_slot(tid)}: linked spool {sid}")
        # The spool is in this slot now, so no other slot holds it, on any printer.
        for other_pid, links in list(state.tray_map.items()):
            for other_key, other_sid in list(links.items()):
                if other_sid == sid and (other_pid, other_key) != (pid, key):
                    await set_tray_link_held(other_pid, other_key, None, release_previous=False)
                    log.info(f"[Canvas auto-link] {other_pid} slot {_slot(other_key)}: "
                             f"unlinked spool {sid} (now in {pid} slot {_slot(tid)})")

    # Last, because a link above answers (drops) the slot's question.
    shown = False
    for tid in changed:
        shown |= set_tray_choices(pid, tid, ask.get(tid))
    if shown:
        await broadcast_printer(pid)
