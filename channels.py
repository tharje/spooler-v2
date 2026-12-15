"""channels.py — enumerates the event-bus channels and wires them at startup.

The inverse of the old base.py call-out list: the core no longer names
channels, this module does. Registration happens only here, never at import
time, so tests reset cleanly. Each subscriber translates the published event
(kind, printer facts and the printer's snapshot) into its channel's own call;
channels that need live printer objects look them up via state.printers.
"""

import config
import asyncio
import canvas_autolink
import dataset
import features
import job_queue
import mqtt_bridge
import notify
import prints
import spoolman
import state


def _wire_notify() -> None:
    import notify
    notify.wire()


def _wire_power() -> None:
    """Auto power-off: a channel like the others, reading print-end and status
    events and calling the vendor adapter's turn_off."""
    import power
    power.wire()


def wire() -> None:
    """(Re)build the channel subscriptions from scratch. Safe to call again:
    the subscription set is reset first."""
    state.reset_subscriptions()
    _wire_dataset()
    _wire_job_queue()
    _wire_prints()
    _wire_auto_light()
    _wire_notify()
    _wire_power()
    _wire_mqtt_bridge()
    _wire_tray_inventory()
    _wire_records()
    _wire_canvas_autolink()
    _wire_filament_check()


_bridge_hook_removers: list = []     # this channel's listeners, taken back on re-wire


def _wire_mqtt_bridge() -> None:
    """The MQTT bridge is a channel like the others: it subscribes instead of
    being called from the printer core, and its connection lifecycle is its
    own single owner's decision — startup and every feature-flag or
    broker-URL change just poke it via sync_lifecycle(); the owner
    re-evaluates desired state and starts, moves or stops-and-clears by
    itself. Off means off."""
    async def status(payload: dict) -> None:
        await mqtt_bridge.on_status(payload)

    state.subscribe("status_update", status)

    _lifecycle_tasks: set = set()    # strong refs, like state's _dispatched

    def schedule() -> None:
        """Run one lifecycle sync wherever we are: on the running loop, on the
        remembered main loop (sync or thread contexts), or inline on a
        throwaway loop when no loop exists — same fallback chain as
        state.publish(). Never dropped silently."""
        coro = mqtt_bridge.sync_lifecycle()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            task = loop.create_task(coro)
            _lifecycle_tasks.add(task)
            task.add_done_callback(_lifecycle_tasks.discard)
            return
        ml = state.main_loop()
        if ml is not None:
            asyncio.run_coroutine_threadsafe(coro, ml)
            return
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(coro)
        finally:
            loop.close()

    for r in _bridge_hook_removers:
        r()
    _bridge_hook_removers.clear()
    _bridge_hook_removers.append(features.on_change("mqtt_integration", lambda enabled: schedule()))
    _bridge_hook_removers.append(features.on_change("notify_mqtt", lambda enabled: schedule()))
    _bridge_hook_removers.append(config.on_change("mqtt.", lambda key, value: schedule()))
    schedule()      # startup


def _wire_tray_inventory() -> None:
    """A tray link changed (the link table is edited while the printer may be
    offline, so there is no status_update to ride). The spoolman subscriber
    rebuilds the join first; the bridge then republishes the canonical state
    and announces any spool entities that just became due. publish_now()
    dispatches in subscription order, so the bridge always sees the new join."""
    async def rebuild(payload: dict) -> None:
        spoolman.rebuild_tray_spools()

    async def changed(payload: dict) -> None:
        await mqtt_bridge.on_tray_map_changed(payload)

    state.subscribe("tray_map_changed", rebuild)
    state.subscribe("tray_map_changed", changed)


def _wire_filament_check() -> None:
    """#141: a print that starts on spools with too little left for it gets a
    notice on its card and a spool_short notification. A warning only: the
    print is already running, and may not be Spooler's. The notice goes with
    the print.

    #148: while it runs, the check is made again each time the progress moves
    on 5 %, against what the spools have left now (Spoolman's weight less what
    the print used of them). A spool that won't last the rest of the print gets
    the same notice and notification, once per print; a spool that goes under
    the spool_low threshold gets a spool_low notification, once per spool. The
    card shows the estimate until the print ends."""
    # printer id -> {print_id, start_ids, step, short_sent, low_sent}
    running: dict[str, dict] = {}

    async def started(payload: dict) -> None:
        pr = state.printers.get(payload["printer_id"])
        if pr is None:
            return
        d = payload.get("printer") or {}
        print_id = (payload.get("data") or {}).get("print_id")
        running.pop(pr.id, None)
        state.spool_estimates.pop(pr.id, None)
        msg, loaded = await asyncio.to_thread(_start_check, pr, d)
        # Spoolman can be slow: the print may have ended, or another started,
        # meanwhile. Only the print still running gets (or loses) the notice.
        if print_id is not None and pr.print_context().get("print_id") != print_id:
            return
        running[pr.id] = {"print_id": print_id, "start_ids": {sp.get("id") for sp in loaded},
                          "step": None, "short_sent": msg is not None, "low_sent": set()}
        if msg is None:
            state.filament_notices.pop(pr.id, None)
            return
        state.filament_notices[pr.id] = msg
        state.publish("spool_short", printer_id=pr.id, printer=d,
                      data={"message": msg, "filename": d.get("filename")})

    async def status(payload: dict) -> None:
        pr = state.printers.get(payload["printer_id"])
        d = payload.get("printer") or {}
        if pr is None or not d.get("filament_planned_g") or not d.get("progress"):
            return
        print_id = pr.print_context().get("print_id")
        track = running.get(pr.id)
        if track is None or track["print_id"] != print_id:
            # A print Spooler did not see start (it was restarted mid-print):
            # follow it from here, with the spools loaded now.
            track = running[pr.id] = {"print_id": print_id, "start_ids": None, "step": None,
                                      "short_sent": pr.id in state.filament_notices, "low_sent": set()}
        step = int(float(d["progress"]) // 5)
        if step == track["step"]:
            return
        track["step"] = step
        found = await asyncio.to_thread(_mid_print_check, pr, d, track)
        if running.get(pr.id) is not track or pr.print_context().get("print_id") != print_id:
            return      # the print ended or another started while Spoolman answered
        msg, estimates, low = found
        if estimates:
            state.spool_estimates[pr.id] = estimates
        else:
            state.spool_estimates.pop(pr.id, None)
        if msg and not track["short_sent"]:
            track["short_sent"] = True
            state.filament_notices[pr.id] = msg
            state.publish("spool_short", printer_id=pr.id, printer=d,
                          data={"message": msg, "filename": d.get("filename")})
        for sp in low:
            if sp.get("id") in track["low_sent"]:
                continue
            track["low_sent"].add(sp.get("id"))
            await asyncio.to_thread(spoolman.notify_spool_low_now, sp, pr.id)

    async def ended(payload: dict) -> None:
        running.pop(payload["printer_id"], None)
        state.filament_notices.pop(payload["printer_id"], None)
        state.spool_estimates.pop(payload["printer_id"], None)

    async def spools_changed(payload: dict) -> None:
        # A spool swapped in or relinked: weigh again at the next status.
        track = running.get(payload.get("printer_id") or "")
        if track is not None:
            track["step"] = None

    state.subscribe("print_started", started)
    state.subscribe("status_update", status)
    state.subscribe("print_ended", ended)
    state.subscribe("tray_map_changed", spools_changed)


def _start_check(pr, d: dict) -> tuple:
    """The #141 start check and the spools it was made with. Blocking."""
    msg = job_queue.check_print_start(pr, d.get("filename") or "", d.get("filament_planned_g"))
    return msg, job_queue.loaded_spools(pr)


def _mid_print_check(pr, d: dict, track: dict) -> tuple:
    """(won't-last message or None, {str(spool id): grams left now}, spools
    gone under the spool_low threshold) for a running print. Blocking."""
    from gcode import cached_meta
    spools = job_queue.loaded_spools(pr)
    if track["start_ids"] is None:
        track["start_ids"] = {sp.get("id") for sp in spools}
    meta = cached_meta(d.get("filename") or "") if d.get("filename") else {}
    need, used = d.get("filament_planned_g"), d.get("filament_g") or 0
    now = job_queue.spools_left_now(meta, need, used, spools, track["start_ids"])
    estimates = {str(sp.get("id")): round(sp["remaining_g"]) for was, sp in zip(spools, now)
                 if sp.get("remaining_g") is not None and sp["remaining_g"] != was.get("remaining_g")}
    msg = job_queue.shortfall_mid_print(meta, need, used, pr.name, spools, track["start_ids"])
    low = []
    if notify.key_wanted("spool_low"):
        threshold = float((spoolman.load_notif_settings().get("spool_low") or {}).get("threshold", 100))
        low = job_queue.spools_gone_low(spools, now, threshold)
    return msg, estimates, low


def _wire_canvas_autolink() -> None:
    """Canvas auto-link reads each printer's slots from status updates and
    links the matching spool when a slot changes (off unless turned on)."""
    canvas_autolink.reset()
    state.subscribe("status_update", canvas_autolink.on_status)


def _wire_records() -> None:
    """Operational records for the diagnostics report: print lifecycle and
    driver connection transitions, translated by the records module."""
    import records
    records.wire()


def _wire_dataset() -> None:
    async def before_print(payload: dict) -> None:
        pr = state.printers.get(payload["printer_id"])
        if not pr:
            return
        pi = ((payload.get("printer") or {}).get("status") or {}).get("PrintInfo") or {}
        await dataset.capture_before_print(pr, pi)

    state.subscribe("print_started", before_print)


def _wire_prints() -> None:
    """A print lifecycle event is a re-read notification; the record is the truth."""
    async def changed(payload: dict) -> None:
        data = payload.get("data") or {}
        print_id = data.get("print_id")
        if print_id is None:
            record = prints.current(payload["printer_id"])
            print_id = record["print_id"] if record else None
        prints.notify(payload["printer_id"], print_id)

    # print_logging fires before the entry is appended, and print_ended while
    # the record is still running. The finished record is announced by
    # print_record_changed after the write (and again after the spools update).
    for event in ("print_started", "print_paused", "print_complete", "print_cancelled",
                  "print_error", "filament_runout", "print_record_changed"):
        state.subscribe(event, changed)


def _wire_job_queue() -> None:
    async def started(payload: dict) -> None:
        job_queue.print_started(payload["printer_id"])

    async def ended(payload: dict) -> None:
        data = payload["data"]
        job_queue.print_ended(payload["printer_id"], data["end_state"], data.get("error"))

    async def logging(payload: dict) -> None:
        job_queue.label_history_entry(payload["data"]["entry"])

    state.subscribe("print_started", started)
    state.subscribe("print_ended", ended)
    state.subscribe("print_logging", logging)


def _wire_auto_light() -> None:
    # Light-ON only. The OFF side stays inline in the machine: it is
    # sequenced with the end-of-print picture (the light must still be on
    # for the shot) and with orphaned-print recovery, which stays inline
    # in the printer's own print-lifecycle state machine.
    async def light_on(payload: dict) -> None:
        pr = state.printers.get(payload["printer_id"])
        if pr:
            await pr._auto_light(True)

    state.subscribe("print_started", light_on)
