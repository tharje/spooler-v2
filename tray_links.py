"""tray_links.py — linking a Spoolman spool to a printer's tray, in one place.

The browser's Link Spool action and the Canvas auto-link both come through
here, so a link made either way saves the same, tells the same listeners and
moves the spool's Spoolman location the same way. It also keeps the open
questions ("several spools match this slot: which one?"), which any link to
that slot answers.

Every change goes through one lock. Auto-link holds it from its decision to
its last question, so a link made by hand in between waits and answers the
new question instead of being overwritten by it.
"""

import asyncio

import state
from persistence import save_tray_map
from spoolman import spoolman_release, spoolman_set_location


lock = asyncio.Lock()


def reset() -> None:
    """A fresh lock (tests run each case in its own event loop)."""
    global lock
    lock = asyncio.Lock()


def tray_link(printer_id: str, tray_id):
    """The spool linked to the tray, or None."""
    return (state.tray_map.get(printer_id) or {}).get(str(tray_id))


async def set_tray_link(printer_id: str, tray_id, spool_id, *,
                        release_previous: bool = True, mode: str | None = None):
    """Link spool_id to the tray (None unlinks it) and return the spool that
    was linked before, or None.

    release_previous=False keeps the previous spool's Spoolman location: for a
    spool that is being linked to another tray at the same time, whose new
    location must not race with a release of the old one.

    `mode` only matters while a print runs, and only the UI that asked the
    person should send it: "correct" (the old link was wrong) moves the print's
    usage to the new spool, "swap" splits it at the link. Without it, the link
    is saved and the running print's accounting is left alone."""
    async with lock:
        return await set_tray_link_held(printer_id, tray_id, spool_id,
                                        release_previous=release_previous, mode=mode)


async def set_tray_link_held(printer_id: str, tray_id, spool_id, *,
                             release_previous: bool = True, mode: str | None = None):
    """set_tray_link for a caller that already holds `lock`."""
    loop = asyncio.get_running_loop()
    key = str(tray_id)
    links = state.tray_map.setdefault(printer_id, {})
    previous = links.get(key)
    if spool_id is None:
        links.pop(key, None)
    else:
        links[key] = spool_id
    # A link made either way answers an open "which spool?" for this slot.
    answered = set_tray_choices(printer_id, tray_id, None)
    await loop.run_in_executor(None, save_tray_map, state.tray_map)
    await state.broadcast_to_browsers({"type": "tray_map", "tray_map": state.tray_map})
    # Tell the wired channels; spoolman rebuilds the join first, then the
    # bridge republishes (works while the printer is offline). publish_now
    # awaits them in subscription order, so the bridge sees the new join.
    await state.publish_now("tray_map_changed", printer_id=printer_id)
    if answered:
        await broadcast_printer(printer_id)
    p = state.printers.get(printer_id)
    if p:
        loop.run_in_executor(None, p._update_filament_density)
        # A link to the tray that is feeding a running print changes how the
        # print is charged; the accounting updates at this moment, not at the
        # next status.
        p._tray_link_changed(tray_id, spool_id, previous, mode)
        if spool_id is not None:
            loop.run_in_executor(None, spoolman_set_location, spool_id, printer_id)
    # The spool that just left this tray is no longer physically at this
    # printer unless another tray here still links it.
    if (release_previous and previous is not None and previous != spool_id
            and previous not in links.values()):
        loop.run_in_executor(None, spoolman_release, previous, printer_id)
    return previous


def set_tray_choices(printer_id: str, tray_id, spool_ids) -> bool:
    """Ask a person to pick the tray's spool from spool_ids (None or [] drops
    the question). True when that changed what the printer card shows."""
    key = str(tray_id)
    asks = state.tray_choices.setdefault(printer_id, {})
    before = asks.get(key)
    if spool_ids:
        asks[key] = list(spool_ids)
    else:
        asks.pop(key, None)
    if not asks:
        state.tray_choices.pop(printer_id, None)
    return before != (list(spool_ids) if spool_ids else None)


async def broadcast_printer(printer_id: str) -> None:
    """Send the browsers the printer's card again (the open questions are part
    of it), without waiting for the printer's next status."""
    p = state.printers.get(printer_id)
    if p:
        await state.broadcast_to_browsers({"type": "printer_update", "printer": p.to_dict()})
