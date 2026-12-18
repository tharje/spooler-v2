"""
Notification channels. Each one turns a notify.Notification into an outgoing
request using only the standard library, with a short timeout, and raises
NotifierError with a readable message on failure (never with a secret in it).

Credentials come from config.py (Settings -> Integrations); a channel is
"configured" when its required fields are set.
"""

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
import uuid

import config
from features import is_enabled

TIMEOUT = 10.0


class NotifierError(Exception):
    pass


def _request(url: str, data: bytes | None = None, headers: dict | None = None,
             method: str | None = None) -> bytes:
    headers = dict(headers or {})
    # urllib's default "Python-urllib/3.x" is blocked by Cloudflare (Discord answers 403).
    if not any(k.lower() == "user-agent" for k in headers):
        headers["User-Agent"] = "Spooler"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise NotifierError(f"The service answered HTTP {e.code}.") from None
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise NotifierError(f"Could not reach the service: {reason}") from None


def _multipart(fields: dict, file_field: str, filename: str, content: bytes,
               content_type: str = "image/jpeg") -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    body = b""
    for k, v in fields.items():
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n').encode()
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; '
             f'filename="{filename}"\r\nContent-Type: {content_type}\r\n\r\n').encode()
    body += content + f"\r\n--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


def _check_http_url(value: str, what: str) -> str:
    parsed = urllib.parse.urlparse(value or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise NotifierError(f"{what} must be a full http(s):// address.")
    return value


def _header(value: str) -> str:
    """HTTP header values are latin-1 only. Anything else (our titles contain
    an em dash, names may have emoji) is sent as an RFC 2047 encoded-word,
    which ntfy decodes back to UTF-8."""
    value = value.replace("\r", " ").replace("\n", " ")
    try:
        value.encode("latin-1")
        return value
    except UnicodeEncodeError:
        return "=?UTF-8?B?" + base64.b64encode(value.encode("utf-8")).decode() + "?="


# ── ntfy ─────────────────────────────────────────────────────────────────────

_NTFY_PRIORITY = {"low": "2", "default": "3", "high": "4", "urgent": "5"}


def _ntfy_send(n, get=config.get) -> None:
    base = _check_http_url(get("ntfy.url") or "https://ntfy.sh", "The ntfy server address").rstrip("/")
    topic = (get("ntfy.topic") or "").strip()
    if not topic:
        raise NotifierError("No ntfy topic is set.")
    url = f"{base}/{urllib.parse.quote(topic, safe='')}"
    headers = {"Priority": _NTFY_PRIORITY.get(n.priority, "3")}
    token = get("ntfy.token")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if n.image:
        # Attachment upload: the body is the picture, text goes in headers.
        headers.update({"Filename": "snapshot.jpg", "Title": _header(n.title), "Message": _header(n.body),
                        "Content-Type": "image/jpeg"})
        _request(url, n.image, headers, "PUT")
    else:
        headers["Title"] = _header(n.title)
        _request(url, n.body.encode("utf-8"), headers, "POST")


# ── Telegram ─────────────────────────────────────────────────────────────────

def _telegram_send(n, get=config.get) -> None:
    token = get("telegram.token")
    chat = (get("telegram.chat_id") or "").strip()
    if not token or not chat:
        raise NotifierError("The Telegram bot token and chat ID must both be set.")
    thread = (get("telegram.thread_id") or "").strip()
    if thread and not thread.isdigit():
        raise NotifierError("The Telegram topic number must be a number (or empty).")
    api = f"https://api.telegram.org/bot{token}"
    text = f"{n.title}\n{n.body}" if n.body else n.title
    if n.image:
        fields = {"chat_id": chat, "caption": text[:1000]}
        if thread:
            fields["message_thread_id"] = thread
        body, ctype = _multipart(fields, "photo", "snapshot.jpg", n.image)
        _request(f"{api}/sendPhoto", body, {"Content-Type": ctype}, "POST")
    else:
        payload = {"chat_id": chat, "text": text[:4000]}
        if thread:
            payload["message_thread_id"] = int(thread)
        _request(f"{api}/sendMessage", json.dumps(payload).encode(),
                 {"Content-Type": "application/json"}, "POST")


# ── Discord ──────────────────────────────────────────────────────────────────

def _discord_send(n, get=config.get) -> None:
    hook = get("discord.webhook")
    if not hook:
        raise NotifierError("No Discord webhook address is set.")
    _check_http_url(hook, "The Discord webhook address")
    payload = {"content": (f"**{n.title}**\n{n.body}" if n.body else f"**{n.title}**")[:1900]}
    if n.image:
        body, ctype = _multipart({"payload_json": json.dumps(payload)}, "files[0]", "snapshot.jpg", n.image)
        _request(hook, body, {"Content-Type": ctype}, "POST")
    else:
        _request(hook, json.dumps(payload).encode(), {"Content-Type": "application/json"}, "POST")


# ── Generic webhook ──────────────────────────────────────────────────────────

# Fields may be added within a schema_version, never removed or renamed (guide/docs/api.md).
WEBHOOK_SCHEMA_VERSION = 1


def webhook_payload(n) -> dict:
    """The schema_version-1 field set — ONE receiver contract shared by the
    webhook channel (POSTed) and the MQTT notification channel (published to
    spooler/notification), so a consumer can treat them identically."""
    payload = {
        "schema_version": WEBHOOK_SCHEMA_VERSION, "id": n.id, "timestamp": n.timestamp,
        "event": n.event, "printer_id": n.printer_id, "printer": n.printer_name,
        "title": n.title, "body": n.body, "priority": n.priority,
        "time": n.time, "has_image": bool(n.image), "plugin_id": n.plugin_id,
    }
    if n.plugin_id:
        details = dict(n.extra) if isinstance(n.extra, dict) else {}
        details["plugin_id"] = n.plugin_id
        details["template"] = n.template
        payload["details"] = details
    elif n.extra:
        payload["details"] = n.extra
    return payload


def _webhook_send(n, get=config.get) -> None:
    url = get("webhook.url")
    if not url:
        raise NotifierError("No webhook address is set.")
    _check_http_url(url, "The webhook address")
    _request(url, json.dumps(webhook_payload(n)).encode(), {"Content-Type": "application/json"}, "POST")


# ── MQTT (publishes through the MQTT integration's connection) ───────────────

def _mqtt_send(n, get=config.get) -> None:
    import mqtt_bridge
    try:
        mqtt_bridge.publish_notification(n)
    except mqtt_bridge.NotificationPublishError as e:
        raise NotifierError(str(e)) from None


# ── Web Push (the pre-existing channel) ──────────────────────────────────────

def _webpush_send(n, get=config.get) -> None:
    from . import push
    import notify
    key = None if n.event == "test" else notify.setting_key(n.event)
    push.send_push_all(n.title, n.body, key=key, printer_id=n.printer_id,
                       owner=getattr(n, "only_user", "") or None, audience=getattr(n, "audience", ""))


# key -> (feature key, config keys that must be set, sender)
CHANNELS = {
    "webpush":  ("notify_webpush",  (),                                _webpush_send),
    "ntfy":     ("notify_ntfy",     ("ntfy.topic",),                   _ntfy_send),
    "telegram": ("notify_telegram", ("telegram.token", "telegram.chat_id"), _telegram_send),
    "discord":  ("notify_discord",  ("discord.webhook",),              _discord_send),
    "webhook":  ("notify_webhook",  ("webhook.url",),                  _webhook_send),
    "mqtt":     ("notify_mqtt",     ("mqtt.url",),                     _mqtt_send),
}


def is_configured(channel: str) -> bool:
    _, keys, _ = CHANNELS[channel]
    return all(bool(config.get(k)) for k in keys)


def active_channels() -> list:
    """Channels that are switched on and (where needed) configured."""
    return [c for c, (feat, _, _) in CHANNELS.items() if is_enabled(feat) and is_configured(c)]


def send(channel: str, n, get=None) -> None:
    """Send through `channel`. `get` looks up its settings (default: the shared
    ones in config.py; a user's own channel passes their values)."""
    CHANNELS[channel][2](n, get or config.get)


# Channels a user can set up for themselves, and the fields each one takes.
# Telegram falls back to the shared bot token, so a user usually only needs
# their own chat ID.
USER_CHANNELS = {
    "ntfy":     ("ntfy.url", "ntfy.topic", "ntfy.token"),
    "telegram": ("telegram.chat_id", "telegram.thread_id", "telegram.token"),
    "discord":  ("discord.webhook",),
    "webhook":  ("webhook.url",),
}


def user_getter(values: dict, channel: str):
    """A settings lookup for a user's own channel."""
    def get(key: str):
        v = values.get(key)
        if v:
            return v
        if channel == "telegram" and key == "telegram.token":
            return config.get(key)            # the shared Spooler bot
        return None
    return get
