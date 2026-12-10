"""Operational records: the bus adapter for the diagnostics record list.

Not the print registry (`prints`) and not the raw log. A lifecycle event or a
driver connection transition becomes one short, stable record — subsystem,
code, printer id, redacted message — that the diagnostics report can show
without shell access. Wired from `channels.wire()` like every other channel;
the printer core does not call this module.
"""

import diagnostics
import state

# The events a report should show even if the log tee has already rolled over.
# print_ended is the queue's awaited signal; the four user-facing end events
# below are the ones that say what happened.
_LIFECYCLE = {
    "print_started": "started",
    "print_paused": "paused",
    "print_complete": "complete",
    "print_cancelled": "cancelled",
    "print_error": "error",
    "filament_runout": "runout",
}

# printer_id -> last connection state seen. First sight counts as a transition,
# so a printer that fails its first connect is recorded; every later retry of
# the same state is not.
_connected: dict[str, bool] = {}


def _reason_text(reason: dict) -> str:
    category = reason.get("category") or "unknown"
    code = reason.get("code")
    message = reason.get("message")
    text = f"{category} ({code})" if code else category
    return f"{text}: {message}" if message else text


def _print_ref(print_id: str | None) -> str:
    """A short print id for the message. The full 32-hex id is caught by the
    report's long-token scrubber; the file name is left out because it can be
    personal and the report is pasted into public issues."""
    return f"print {print_id[:8]}" if print_id else ""


def _print_text(label: str, print_id: str | None) -> str:
    ref = _print_ref(print_id)
    return f"{label}: {ref}" if ref else label


def _with_ref(message: str, print_id: str | None) -> str:
    ref = _print_ref(print_id)
    return f"{message} ({ref})" if ref else message


def _on_lifecycle(payload: dict) -> None:
    event = payload["event"]
    data = payload.get("data") or {}
    print_id = data.get("print_id")
    reason = data.get("reason") or {}
    if event == "print_started":
        message = _print_text("Print started", print_id)
    elif event == "print_paused":
        message = _with_ref(f"Print paused: {_reason_text(reason)}", print_id)
    elif event == "print_complete":
        message = _print_text("Print complete", print_id)
    elif event == "print_cancelled":
        message = _print_text("Print cancelled", print_id)
        if data.get("initiated_by"):
            message += f" (initiated_by={data['initiated_by']})"
    elif event == "print_error":
        message = _with_ref(f"Print error: {_reason_text(reason)}", print_id)
    elif event == "filament_runout":
        message = _with_ref(f"Filament runout: {_reason_text(reason)}", print_id)
    else:                                            # unreachable with the map above
        return
    diagnostics.record("print", _LIFECYCLE[event], message, payload.get("printer_id"))


def _on_status(payload: dict) -> None:
    """Record the connection transitions only; status frames are far too
    frequent to keep, and the state itself is already on the printer."""
    printer_id: str = payload.get("printer_id") or ""
    printer = payload.get("printer") or {}
    connected = bool(printer.get("connected"))
    was = _connected.get(printer_id)
    _connected[printer_id] = connected
    if was == connected:
        return
    if connected:
        code = "connected" if was is None else "reconnected"
        diagnostics.record("driver", code, "Connected", printer_id)
    else:
        # Only the reason code, never the exception text (it can carry the IP).
        reason = printer.get("offline_reason") or "unknown"
        diagnostics.record("driver", "disconnected", f"Disconnected: {reason}", printer_id)


def reset() -> None:
    """Forget the records and the last-seen connection state (test isolation)."""
    diagnostics.clear_records()
    _connected.clear()


def wire() -> None:
    """Subscribe to the bus. Called from channels.wire(), never at import time."""
    for event in _LIFECYCLE:
        state.subscribe(event, _on_lifecycle)
    state.subscribe("status_update", _on_status)
