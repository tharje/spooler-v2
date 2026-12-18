"""
Telegram commands: ask the Spooler bot for a printer's status or a camera
picture from the Telegram chat that already gets the notifications.

Spooler asks Telegram for new messages itself (getUpdates, long polling), so
no port has to be opened. Only the chat (and topic, if one is set) configured
under Telegram notifications is answered; everything else is ignored. The
commands only read: nothing here can control a printer.

Commands sent while the feature was off or Spooler was down are not answered
afterwards: a message older than MAX_AGE_S is skipped.
"""

import asyncio
import json
import logging
import time
import urllib.error
import urllib.request

import config
import state
from features import is_enabled
from .notifiers import _multipart

log = logging.getLogger(__name__)

POLL_TIMEOUT_S = 25          # Telegram holds getUpdates open this long
REQUEST_TIMEOUT_S = 10.0     # sendMessage / sendPhoto / setMyCommands
OFF_SLEEP_S = 5.0            # how often the loop looks again while off
ERROR_SLEEP_S = 30.0         # back-off after a failed poll
MAX_AGE_S = 120              # older commands are not answered

COMMANDS = (
    ("status", "Status of all printers, or /status <name> for one"),
    ("picture", "Camera picture: /picture <name>"),
    ("help", "What the bot can do"),
)

HELP_TEXT = (
    "Spooler commands (read only, nothing here controls a printer):\n"
    "/status: status of every printer, with a camera picture\n"
    "/status <name>: one printer\n"
    "/picture <name>: a fresh camera picture\n"
    "/help: this list"
)

_STATE_LABELS = {
    "offline": "Offline", "idle": "Idle", "preparing": "Preparing", "printing": "Printing",
    "pausing": "Pausing", "paused": "Paused", "stopping": "Stopping", "complete": "Finished",
    "cancelled": "Cancelled", "error": "Error", "unknown": "Unknown",
}
_ACTIVE = ("preparing", "printing", "pausing", "paused", "stopping")


class TelegramError(Exception):
    pass


# ── pure helpers (tested without I/O) ────────────────────────────────────────

def parse_command(text: str) -> tuple[str, str] | None:
    """'/status@SpoolerBot CC1' -> ('status', 'CC1'). None if not a command."""
    text = (text or "").strip()
    if not text.startswith("/"):
        return None
    head, _, arg = text.partition(" ")
    cmd = head[1:].split("@", 1)[0].lower()
    if not cmd:
        return None
    return cmd, arg.strip()


def accepts(message: dict, chat_id: str, thread_id: str, now: float) -> bool:
    """Only the configured chat (and topic, when one is set), and only fresh messages."""
    chat = str(((message.get("chat") or {}).get("id")) or "")
    if not chat_id or chat != chat_id.strip():
        return False
    thread_id = (thread_id or "").strip()
    if thread_id and str(message.get("message_thread_id") or "") != thread_id:
        return False
    return now - float(message.get("date") or 0) <= MAX_AGE_S


def match_printers(arg: str, printers: list[dict]) -> list[dict]:
    """All printers for an empty argument; otherwise the exact name (any case),
    or failing that every printer whose name starts with it."""
    if not arg:
        return list(printers)
    want = arg.strip().lower()
    exact = [p for p in printers if (p.get("name") or "").lower() == want]
    if exact:
        return exact
    return [p for p in printers if (p.get("name") or "").lower().startswith(want)]


def _duration(seconds) -> str:
    try:
        s = int(float(seconds))
    except (TypeError, ValueError):
        return ""
    if s <= 0:
        return ""
    h, m = divmod(s // 60, 60)
    return f"{h} h {m} min" if h else f"{m} min"


def _temp(now, target) -> str:
    try:
        now, target = float(now or 0), float(target or 0)
    except (TypeError, ValueError):
        return ""
    return f"{now:.0f}/{target:.0f} °C" if target > 0 else f"{now:.0f} °C"


def format_status(p: dict, now: float | None = None) -> str:
    """One printer's status as plain text, from its to_dict()."""
    st = p.get("state") or "unknown"
    lines = [f"{p.get('name') or p.get('id')}: {_STATE_LABELS.get(st, st)}"]
    if st == "offline":
        return lines[0]
    pi = (p.get("status") or {}).get("PrintInfo") or {}
    filename = pi.get("Filename") or ""
    if filename and (st in _ACTIVE or st in ("complete", "cancelled", "error")):
        lines.append(f"File: {filename}")
    if st in _ACTIVE:
        if p.get("phase"):
            lines.append(f"Phase: {p['phase']}")
        if p.get("progress") is not None:
            lines.append(f"Progress: {p['progress']} %")
        if p.get("total_layer"):
            lines.append(f"Layer: {p.get('layer') or 0} of {p['total_layer']}")
        left = _duration(p.get("time_remaining"))
        if left:
            done_at = time.localtime((now or time.time()) + float(p["time_remaining"]))
            lines.append(f"Time left: {left} (done about {time.strftime('%H:%M', done_at)})")
    temps = [f"Nozzle {_temp(p.get('nozzle_temp'), p.get('nozzle_target'))}",
             f"Bed {_temp(p.get('bed_temp'), p.get('bed_target'))}"]
    if p.get("chamber_temp"):
        temps.append(f"Chamber {_temp(p.get('chamber_temp'), p.get('chamber_target'))}")
    lines.append(", ".join(temps))
    return "\n".join(lines)


# ── Telegram API ─────────────────────────────────────────────────────────────

def _api(method: str, data: bytes | None = None, ctype: str = "application/json",
         timeout: float = REQUEST_TIMEOUT_S) -> dict:
    token = config.get("telegram.token")
    if not token:
        raise TelegramError("No Telegram bot token is set.")
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=data,
                                 headers={"Content-Type": ctype, "User-Agent": "Spooler"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        # 409: another program polls this bot, or it has a webhook set.
        raise TelegramError(f"Telegram answered HTTP {e.code} on {method}.") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        # Never the exception text itself: a URL error could quote the token.
        raise TelegramError(f"Could not reach Telegram ({type(e).__name__}).") from None


def _json(payload: dict) -> bytes:
    return json.dumps(payload).encode()


def _get_updates(offset: int | None) -> list:
    payload: dict = {"timeout": POLL_TIMEOUT_S, "allowed_updates": ["message"]}
    if offset is not None:
        payload["offset"] = offset
    res = _api("getUpdates", _json(payload), timeout=POLL_TIMEOUT_S + 10)
    return res.get("result") or []


def _send_text(chat: str, thread, text: str) -> None:
    payload: dict = {"chat_id": chat, "text": text[:4000]}
    if thread:
        payload["message_thread_id"] = int(thread)
    _api("sendMessage", _json(payload))


def _send_photo(chat: str, thread, jpeg: bytes, caption: str) -> None:
    fields = {"chat_id": chat, "caption": caption[:1000]}
    if thread:
        fields["message_thread_id"] = str(thread)
    body, ctype = _multipart(fields, "photo", "snapshot.jpg", jpeg)
    _api("sendPhoto", body, ctype)


def _set_commands() -> None:
    _api("setMyCommands", _json({"commands": [{"command": c, "description": d} for c, d in COMMANDS]}))


# ── command handling ─────────────────────────────────────────────────────────

def _printer_list() -> list:
    return list(state.printers.values())


async def _picture(pr) -> bytes | None:
    if not is_enabled("camera"):
        return None
    try:
        return await pr.picture_with_light()
    except Exception:
        return None


async def _reply(chat: str, thread, text: str, jpeg: bytes | None = None) -> None:
    loop = asyncio.get_running_loop()
    if jpeg:
        await loop.run_in_executor(None, _send_photo, chat, thread, jpeg, text)
    else:
        await loop.run_in_executor(None, _send_text, chat, thread, text)


async def handle(message: dict) -> None:
    """Answer one accepted message."""
    parsed = parse_command(message.get("text") or "")
    if parsed is None:
        return
    cmd, arg = parsed
    chat = str(message["chat"]["id"])
    thread = message.get("message_thread_id")
    if cmd in ("help", "start"):
        await _reply(chat, thread, HELP_TEXT)
        return
    if cmd not in ("status", "picture"):
        await _reply(chat, thread, f"Unknown command /{cmd}.\n\n{HELP_TEXT}")
        return
    printers = _printer_list()
    if not printers:
        await _reply(chat, thread, "Spooler has no printers yet.")
        return
    found = match_printers(arg, [pr.to_dict() for pr in printers])
    if not found:
        names = ", ".join(pr.name for pr in printers)
        await _reply(chat, thread, f"No printer called \"{arg}\". Printers: {names}")
        return
    if cmd == "picture" and not arg and len(found) > 1:
        names = ", ".join(p["name"] for p in found)
        await _reply(chat, thread, f"Which printer? /picture <name>. Printers: {names}")
        return
    by_id = {pr.id: pr for pr in printers}
    for d in found:
        pr = by_id.get(d["id"])
        jpeg = await _picture(pr) if pr is not None and d.get("state") != "offline" else None
        if cmd == "status":
            await _reply(chat, thread, format_status(d), jpeg)
        elif jpeg:
            await _reply(chat, thread, d["name"], jpeg)
        else:
            await _reply(chat, thread, f"{d['name']}: no camera picture right now "
                                       f"({'offline' if d.get('state') == 'offline' else 'no camera or no answer'}).")


def _ready() -> bool:
    return (is_enabled("telegram_commands") and bool(config.get("telegram.token"))
            and bool((config.get("telegram.chat_id") or "").strip()))


async def poll_loop() -> None:
    """Runs for Spooler's lifetime; does nothing while the feature is off."""
    loop = asyncio.get_running_loop()
    offset: int | None = None
    commands_set_for = None          # the token the command menu was last set for
    last_error = ""
    while True:
        if not _ready():
            offset, commands_set_for = None, None
            await asyncio.sleep(OFF_SLEEP_S)
            continue
        token = config.get("telegram.token")
        try:
            if commands_set_for != token:
                await loop.run_in_executor(None, _set_commands)
                commands_set_for = token
            updates = await loop.run_in_executor(None, _get_updates, offset)
            last_error = ""
        except TelegramError as e:
            if str(e) != last_error:
                log.warning(f"[Telegram commands] {e}")
                last_error = str(e)
            await asyncio.sleep(ERROR_SLEEP_S)
            continue
        for u in updates:
            offset = int(u.get("update_id", 0)) + 1
            msg = u.get("message")
            if not isinstance(msg, dict):
                continue
            if not _ready() or not accepts(msg, config.get("telegram.chat_id") or "",
                                           config.get("telegram.thread_id") or "", time.time()):
                continue
            try:
                await handle(msg)
            except TelegramError as e:
                log.warning(f"[Telegram commands] reply failed: {e}")
            except Exception as e:      # one bad command must not stop the loop
                log.warning(f"[Telegram commands] {type(e).__name__} while answering")
