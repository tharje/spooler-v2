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
import prints
import spoolman
import state
from plugins import host as plugins_host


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
    _wire_plugins()


def _wire_plugins() -> None:
    """Forward the bus's occurrences to the loaded plugins (the host owns the rest)."""
    plugins_host.host.wire()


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
        # The join is current now: the occurrence plugins get is the rebuilt
        # inventory, not the link edit (the draft's split of the two events).
        state.publish("tray_inventory_updated", printer_id=payload.get("printer_id", ""))

    async def changed(payload: dict) -> None:
        await mqtt_bridge.on_tray_map_changed(payload)

    state.subscribe("tray_map_changed", rebuild)
    state.subscribe("tray_map_changed", changed)


def _wire_filament_check() -> None:
    """#141: a print that starts on spools with too little left for it gets a
    notice on its card and a spool_short notification. A warning only: the
    print is already running, and may not be Spooler's. The notice goes with
    the print."""
    async def started(payload: dict) -> None:
        pr = state.printers.get(payload["printer_id"])
        if pr is None:
            return
        d = payload.get("printer") or {}
        print_id = (payload.get("data") or {}).get("print_id")
        msg = await asyncio.to_thread(job_queue.check_print_start, pr, d.get("filename") or "",
                                      d.get("filament_planned_g"))
        # Spoolman can be slow: the print may have ended, or another started,
        # meanwhile. Only the print still running gets (or loses) the notice.
        if print_id is not None and pr.print_context().get("print_id") != print_id:
            return
        if msg is None:
            state.filament_notices.pop(pr.id, None)
            return
        state.filament_notices[pr.id] = msg
        state.publish("spool_short", printer_id=pr.id, printer=d,
                      data={"message": msg, "filename": d.get("filename")})

    async def ended(payload: dict) -> None:
        state.filament_notices.pop(payload["printer_id"], None)

    state.subscribe("print_started", started)
    state.subscribe("print_ended", ended)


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
            # The store fallback is disk I/O; keep it off the event loop.
            record = await asyncio.to_thread(prints.current, payload["printer_id"])
            print_id = record["print_id"] if record else None
        prints.notify(payload["printer_id"], print_id)

    # print_ended fires while the record is still running. The finished record
    # is announced by print_record_changed after the write (and again after
    # the spools update), so a re-read finds it.
    for event in ("print_started", "print_paused", "print_complete", "print_cancelled",
                  "print_error", "filament_runout", "print_record_changed"):
        state.subscribe(event, changed)


def _wire_job_queue() -> None:
    async def started(payload: dict) -> None:
        data = payload.get("data") or {}
        job_queue.print_started(payload["printer_id"], data.get("print_id"))

    async def ended(payload: dict) -> None:
        data = payload["data"]
        job_queue.print_ended(payload["printer_id"], data["end_state"], data.get("error"))

    async def linked(payload: dict) -> None:
        """The finished row exists now: give the job that started it its id.

        Nothing is read back or copied here — the labels have been on the print
        record since the start; this only remembers which row it became."""
        data = payload.get("data") or {}
        print_id, job_id = data.get("print_id"), data.get("job_id")
        if print_id and job_id:
            await asyncio.to_thread(job_queue.link_print, print_id, job_id)

    state.subscribe("print_started", started)
    state.subscribe("print_ended", ended)
    state.subscribe("print_record_changed", linked)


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
