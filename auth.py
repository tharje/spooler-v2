"""
Authentication: sessions, password verification, rate limiting.
"""

import base64
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

try:
    import bcrypt as _bcrypt  # noqa: F401 — availability probe; the import itself is the test
    BCRYPT_AVAILABLE = True
except ImportError:
    BCRYPT_AVAILABLE = False

AUTH_ENABLED    = os.getenv("AUTH_ENABLED", "true").lower() != "false"
SPOOLER_USER    = os.getenv("SPOOLER_USERNAME", "")
SPOOLER_PW_HASH = os.getenv("SPOOLER_PW_HASH", "")
# Set SECURE_COOKIES=true when Spooler is behind a TLS-terminating reverse proxy
# (e.g. Traefik/nginx/Caddy) so the session cookie carries the Secure flag.
SECURE_COOKIES  = os.getenv("SECURE_COOKIES", "false").lower() == "true"

SESSION_COOKIE = "spooler_sid"
SESSION_TTL    = 30 * 24 * 3600  # 30 days

_sessions: dict = {}  # token → {"exp": Unix epoch, "user": username}

# Rate limiting: ip → (attempt_count, window_start_timestamp)
_login_attempts: dict = {}
LOGIN_MAX_ATTEMPTS = 10
LOGIN_WINDOW_S     = 300  # 5 minutes


def set_auth_file(path: Path) -> None:
    global _AUTH_FILE
    _AUTH_FILE = path

_AUTH_FILE: Path = Path("auth.json")  # overridden by server.py at startup


def _load_auth() -> dict:
    try:
        return json.loads(_AUTH_FILE.read_text())
    except Exception:
        return {}


def _has_password() -> bool:
    if SPOOLER_PW_HASH:
        return True
    return bool(_load_auth().get("pw_hash"))


def _get_pw_hash() -> str:
    return SPOOLER_PW_HASH or _load_auth().get("pw_hash", "")


def _get_username() -> str:
    return SPOOLER_USER or _load_auth().get("username", "admin")


def _save_auth(username: str, pw_hash: str) -> None:
    tmp = _AUTH_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"username": username, "pw_hash": pw_hash}))
    os.replace(tmp, _AUTH_FILE)
    try:
        os.chmod(_AUTH_FILE, 0o600)  # contains the password hash
    except OSError:
        pass


# ── Session helpers ────────────────────────────────────────────────────────────

def session_cookie(token: str, *, clear: bool = False, secure: bool = False) -> str:
    """The session cookie header value, with the PWA-friendly attributes."""
    if clear:
        value = f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
    else:
        # SameSite=Lax (not Strict) so an installed PWA keeps its session:
        # Strict withholds the cookie on the PWA's cold-start navigation
        # (icon tap), so "/" 302s to /login even though the session is still
        # valid. Lax still blocks CSRF on cross-site POST/fetch. Max-Age
        # matches the server-side SESSION_TTL so the cookie also survives the
        # OS killing the app in the background.
        value = (f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; "
                 f"Max-Age={SESSION_TTL}")
    if secure:
        value += "; Secure"
    return value


def _parse_sid(cookie_header: str) -> str:
    for part in cookie_header.split(";"):
        name, _, val = part.strip().partition("=")
        if name.strip() == SESSION_COOKIE:
            return val.strip()
    return ""


def _validate_session(token: str) -> bool:
    if not token:
        return False
    sess = _sessions.get(token)
    if not sess or time.time() > sess["exp"]:
        _sessions.pop(token, None)
        return False
    return True


def _session_user(token: str) -> str:
    """The username bound to a still-valid session token, or ''."""
    if not _validate_session(token):
        return ""
    return _sessions.get(token, {}).get("user", "")


def _create_session(user: str = "") -> str:
    token = secrets.token_urlsafe(32)
    _sessions[token] = {"exp": time.time() + SESSION_TTL, "user": user}
    return token


def _invalidate_session(token: str) -> None:
    _sessions.pop(token, None)


def user_session_count(user: str) -> int:
    now = time.time()
    return sum(1 for s in list(_sessions.values()) if s.get("user") == user and now <= s["exp"])


def sign_out_other_sessions(user: str, keep_token: str) -> int:
    """End every session of `user` except `keep_token`. Returns how many ended."""
    gone = [t for t, s in list(_sessions.items()) if s.get("user") == user and t != keep_token]
    for t in gone:
        _sessions.pop(t, None)
    return len(gone)


def _auth_ok(handler) -> bool:
    if not AUTH_ENABLED:
        return True
    token = _parse_sid(handler.headers.get("Cookie", ""))
    return _validate_session(token)


@dataclass(frozen=True)
class CameraReader:
    """Who reads a camera or a print's snapshot (#149): login off ("open"), a
    browser session, an API key sent as the HTTP Basic password ("key"), or
    nobody ("refused", with the status to answer and whether to ask for
    Basic credentials)."""
    kind: str
    key: dict | None = None
    status: int = 0
    challenge: bool = False


def _basic_password(header: str) -> str | None:
    """The password of an `Authorization: Basic …` header, or None when it is
    malformed. The user name is not used."""
    try:
        raw = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    _user, sep, password = raw.partition(":")
    return password if sep and password else None


def camera_reader(handler, *, keys_on: bool) -> CameraReader:
    """Resolve a camera or snapshot read to a reader. Only those two routes
    call this: anywhere else a Basic key is no credential at all.

    A browser session counts as before. Without one, an API key may come as the
    Basic password (Home Assistant's camera can send a user name and password,
    not a bearer header), checked with the key store and its failed-attempt
    guard while API access is on. `keys_on` says whether it is: the caller reads
    the external_api feature, because features imports this module and this
    module must not import it back. A request that brought no credential, or a
    bad one, is asked for Basic credentials; the browser app's own expired
    session is not, so it never pops a password dialog."""
    import api_tokens
    if not AUTH_ENABLED:
        return CameraReader("open")
    cookie = _parse_sid(handler.headers.get("Cookie", ""))
    if _validate_session(cookie):
        return CameraReader("session")
    header = handler.headers.get("Authorization", "") or ""
    if not header:
        return CameraReader("refused", status=401, challenge=not cookie)
    client = handler.client_address[0]
    if header[:6].lower() != "basic ":
        return CameraReader("refused", status=401, challenge=True)
    if api_tokens.is_blocked(client):
        return CameraReader("refused", status=429)
    if not keys_on:
        return CameraReader("refused", status=401, challenge=True)
    password = _basic_password(header)
    record = api_tokens.verify(password) if password else None
    if record is None:
        api_tokens.record_failure(client)
        return CameraReader("refused", status=401, challenge=True)
    return CameraReader("key", key=record)


def current_user(handler) -> str:
    """The logged-in username for this request, or '' if none is bound (login
    disabled, or a test that bypasses _auth_ok without a real session)."""
    token = _parse_sid(handler.headers.get("Cookie", ""))
    return _session_user(token)


def has_permission(handler, perm: str) -> bool:
    """Authorisation check. Login off → everything allowed. Authenticated but
    with no bound identity → allowed (keeps the single-admin/open case and the
    test bypass working). Otherwise the user's role must grant `perm`."""
    if not AUTH_ENABLED:
        return True
    user = current_user(handler)
    if not user:
        return True
    import users
    return users.has_permission(user, perm)


def permissions_for_user(user: str) -> set[str]:
    """The permission keys a user holds; login off or no identity means all."""
    import users
    if not AUTH_ENABLED or not user:
        return set(users.PERMISSION_KEYS)
    return users.permissions_for(user)


def caller_permissions(handler) -> set[str]:
    """The permission keys the HTTP caller holds."""
    return permissions_for_user(current_user(handler))


# ── Rate limiting ──────────────────────────────────────────────────────────────

def _check_rate_limit(ip: str) -> bool:
    now = time.time()
    count, start = _login_attempts.get(ip, (0, now))
    if now - start > LOGIN_WINDOW_S:
        _login_attempts[ip] = (1, now)
        return True
    if count >= LOGIN_MAX_ATTEMPTS:
        return False
    _login_attempts[ip] = (count + 1, start)
    return True


def _reset_rate_limit(ip: str) -> None:
    _login_attempts.pop(ip, None)


# ── Background cleanup ─────────────────────────────────────────────────────────

async def session_cleanup_loop() -> None:
    import asyncio
    while True:
        await asyncio.sleep(3600)
        now = time.time()
        expired = [t for t, s in list(_sessions.items()) if now > s["exp"]]
        for t in expired:
            _sessions.pop(t, None)
        old_ips = [ip for ip, (_, start) in list(_login_attempts.items())
                   if now - start > LOGIN_WINDOW_S * 2]
        for ip in old_ips:
            _login_attempts.pop(ip, None)
