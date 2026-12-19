"""
Spoolman integration: filament database and spool deduction.
"""

import asyncio
import base64
import errno
import http.client
import json
import logging
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import config
import features
import state as _state
import notify
from push import load_notif_settings
from state import broadcast_to_browsers

log = logging.getLogger(__name__)


def _printer_location(printer_id: str) -> str:
    """Return the Spoolman location string for a printer — its name, not its UUID."""
    p = _state.printers.get(printer_id)
    return p.name if p else printer_id

SPOOLMAN_DB_URL = "https://donkie.github.io/SpoolmanDB/filaments.json"


def get_spoolman_url() -> str:
    # Read live every call (not a module constant) so a change made in
    # Settings -> Integrations takes effect immediately, no restart needed --
    # every one of this module's Spoolman calls already funnels through here.
    return config.get("spoolman.url")


def spoolman_ui_url() -> str:
    """What the browser's "Open Spoolman UI" button points at.

    Server-side Spoolman calls always use the internal spoolman.url; this is
    only the link the browser follows. When Spooler runs where the browser
    can't reach (e.g. Spoolman on a cluster-internal address), the optional
    spoolman.external_url is the address the browser should use instead —
    set it and it wins over both the proxy path and the internal URL.
    """
    external = config.get("spoolman.external_url")
    if external:
        return external.rstrip("/") + "/"
    if config.get("spoolman.proxy"):
        return "/spoolman/"
    return get_spoolman_url().rstrip("/") + "/"


def spoolman_auth_header() -> dict:
    """Basic-auth header for Spoolman, if configured (e.g. Spoolman sitting
    behind a reverse proxy that requires it) -- empty dict otherwise."""
    user = config.get("spoolman.auth_user")
    if not user:
        return {}
    pw = config.get("spoolman.auth_pass")
    token = base64.b64encode(f"{user}:{pw}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _spoolman_request(url: str, method: str = "GET", body: bytes | None = None) -> urllib.request.Request:
    """Build a Request with the configured basic-auth header attached (a
    no-op header-wise when none is configured) -- every direct Spoolman call
    in this module goes through this so reverse-proxy basic auth, once set,
    covers all of them uniformly, not just the browser-facing UI proxy."""
    headers = spoolman_auth_header()
    if body is not None:
        headers["Content-Type"] = "application/json"
    return urllib.request.Request(url, data=body, headers=headers, method=method)


def test_spoolman_connection() -> dict:
    """GET /api/v1/health -- verified directly against a real running Spoolman
    instance (not guessed), returns {"status": "healthy"}. Lightest possible
    check that still proves the URL, network path, and basic auth (if any)
    all actually work."""
    url = get_spoolman_url()
    start = time.time()
    try:
        req = _spoolman_request(f"{url}/api/v1/health")
        with urllib.request.urlopen(req, timeout=5):
            pass
        elapsed_ms = round((time.time() - start) * 1000)
        return {"ok": True, "message": f"Connected in {elapsed_ms} ms"}
    except urllib.error.HTTPError as e:
        return {"ok": False, "message": f"HTTP {e.code} from {url}"}
    except Exception as e:
        return {"ok": False, "message": f"Could not reach {url}: {e}"}


SPOOLMAN_DB_TTL  = 3600  # re-fetch at most once per hour

_spoolman_db: list | None = None
_spoolman_db_fetched: float = 0.0


def get_spoolman_db() -> list:
    global _spoolman_db, _spoolman_db_fetched
    if _spoolman_db is not None and time.time() - _spoolman_db_fetched < SPOOLMAN_DB_TTL:
        return _spoolman_db
    try:
        with urllib.request.urlopen(SPOOLMAN_DB_URL, timeout=10) as resp:
            _spoolman_db = json.loads(resp.read())
            _spoolman_db_fetched = time.time()
            log.info(f"[SpoolmanDB] Loaded {len(_spoolman_db)} filaments")
    except Exception as e:
        log.warning(f"[SpoolmanDB] Fetch failed: {e}")
        if _spoolman_db is None:
            _spoolman_db = []
    return _spoolman_db


_spool_index_cache: tuple = (0.0, {})
SPOOL_INDEX_TTL = 60.0


def fetch_spool_index() -> dict:
    """Fetch the spool index from Spoolman (blocking, raises on failure).

    {spool id: {name, material, vendor, color_hex, multi_color_hexes,
    remaining_g, total_g, location, archived}} for every spool (archived
    ones too). total_g is the spool's initial weight -- the denominator of
    the remaining percentage, the same value the browser and the spool_low
    logic use."""
    url = f"{get_spoolman_url()}/api/v1/spool?allow_archived=true"
    started = time.monotonic()
    with urllib.request.urlopen(_spoolman_request(url), timeout=3) as resp:
        data = json.loads(resp.read())
    log.debug("[Spoolman] fetched %d spool(s) in %.0f ms",
              len(data), (time.monotonic() - started) * 1000)
    index = {}
    for sp in data:
        f = sp.get("filament") or {}
        index[sp.get("id")] = {
            "name": " ".join(x for x in ((f.get("vendor") or {}).get("name"), f.get("material"), f.get("name")) if x) or None,
            "material": f.get("material") or None,
            "vendor": (f.get("vendor") or {}).get("name") or None,
            "color_hex": f.get("color_hex") or None,
            "multi_color_hexes": f.get("multi_color_hexes") or None,
            "remaining_g": sp.get("remaining_weight"),
            "total_g": sp.get("initial_weight"),
            "location": sp.get("location") or None,
            "archived": bool(sp.get("archived")),
        }
    return index


def get_spool_index(force: bool = False) -> dict:
    """The cached spool index, fetched when stale (60 s) or when forced.
    {} when Spoolman can't be reached and nothing was ever fetched (asked
    again after a minute, not on every call); the last good index otherwise.
    Blocking: call from a request thread or executor."""
    global _spool_index_cache
    at, cached = _spool_index_cache
    if not force and cached and time.time() - at < SPOOL_INDEX_TTL:
        return cached
    try:
        index = fetch_spool_index()
        _spool_index_cache = (time.time(), index)
        return index
    except Exception:
        _spool_index_cache = (time.time(), cached)
        return cached or {}


# ── tray inventory snapshot ─────────────────────────────────────────────────
# One shared, non-blocking view for every consumer (browser state, external
# API, MQTT/HA). A background refresher fills it; readers never block on
# Spoolman. Rebuilt after every fetch and whenever a tray link changes.

_spool_snapshot: dict = {}
_spool_snapshot_at: float = 0.0
_spool_snapshot_stale: bool = False


def _remaining_pct(remaining, total) -> int | None:
    try:
        r, t = float(remaining), float(total)
    except (TypeError, ValueError):
        return None
    if t <= 0:
        return None
    return max(0, min(100, round(r / t * 100)))


def _color(value):
    if not value:
        return None
    return value if str(value).startswith("#") else f"#{value}"


def rebuild_tray_spools() -> None:
    """Join _state.tray_map with the snapshot into state.tray_spools.

    Pure memory work (no fetch), so it is cheap on every link change. One
    entry per link, sorted by tray id; link_status says why data is missing:
    unlinked entries never appear (the MQTT projection adds those nulls).
    """
    enabled = features.is_enabled("spoolman")
    index = _spool_snapshot if enabled else {}
    stale = _spool_snapshot_stale if enabled else False
    fetched = _spool_snapshot_at > 0
    # Snapshot the link table before iterating: the refresher thread calls this
    # while the event loop edits state.tray_map, and iterating a dict another
    # thread mutates raises RuntimeError. A copied view is a consistent read.
    links_by_printer = {
        pid: dict(links)
        for pid, links in list((_state.tray_map or {}).items())
        if isinstance(links, dict)
    }
    out: dict = {}
    for pid, links in links_by_printer.items():
        trays = []
        for key, spool_id in links.items():
            try:
                tray_id = int(key)
            except (TypeError, ValueError):
                continue
            if tray_id < 0:
                continue
            sp = index.get(spool_id) if isinstance(spool_id, int) else None
            entry = {
                "tray_id":       tray_id,
                "spool_id":      spool_id,
                "name":          None,
                "vendor":        None,
                "material":      None,
                "color_hex":     None,
                "remaining_g":   None,
                "total_g":       None,
                "remaining_pct": None,
                "archived":      None,
                "link_status":   "unlinked",
                "stale":         stale,
            }
            if not enabled:
                entry["link_status"] = "disabled"
            elif sp is None:
                # A stale/never-fetched snapshot cannot prove the spool is gone.
                entry["link_status"] = "unreachable" if (stale or not fetched) else "missing"
            else:
                entry.update({
                    "name":          sp.get("name"),
                    "vendor":        sp.get("vendor"),
                    "material":      sp.get("material"),
                    "color_hex":     _color(sp.get("color_hex")),
                    "remaining_g":   sp.get("remaining_g"),
                    "total_g":       sp.get("total_g"),
                    "remaining_pct": _remaining_pct(sp.get("remaining_g"), sp.get("total_g")),
                    "archived":      bool(sp.get("archived")),
                    "link_status":   "archived" if sp.get("archived") else "ok",
                })
            trays.append(entry)
        trays.sort(key=lambda t: t["tray_id"])
        out[pid] = trays
    _state.tray_spools = out
    log.debug("[Spoolman] tray join: %d printer(s), %d link(s), %d stale",
              len(out), sum(len(t) for t in out.values()), int(stale))


def refresh_spool_snapshot() -> None:
    """Fetch the index and rebuild the joined tray inventory. Blocking; the
    background refresher runs this, and tests call it directly. A failed fetch
    keeps the last-known snapshot and marks it stale instead of blanking it."""
    global _spool_snapshot, _spool_snapshot_at, _spool_snapshot_stale, _spool_index_cache
    if not features.is_enabled("spoolman"):
        _spool_snapshot = {}
        _spool_snapshot_at = 0.0
        _spool_snapshot_stale = False
        rebuild_tray_spools()
        return
    try:
        index = fetch_spool_index()
    except Exception:
        _spool_snapshot_stale = True
        rebuild_tray_spools()
        return
    _spool_snapshot = index
    _spool_snapshot_at = time.time()
    _spool_snapshot_stale = False
    # One fetch feeds both views: keep get_spool_index()'s cache in step so a
    # request in the next minute reuses this data instead of fetching again.
    _spool_index_cache = (_spool_snapshot_at, index)
    rebuild_tray_spools()


def refresh_after_deduction() -> None:
    """A deduction just changed a spool in Spoolman: refresh the shared
    snapshot now instead of waiting for the next minute, so the card's tray
    grams and gauge show the booked amount. Blocking (the ledger sender calls
    this from its thread)."""
    refresh_spool_snapshot()


SPOOL_REFRESH_INTERVAL = 60.0

_refresher_thread: threading.Thread | None = None
_refresher_stop = threading.Event()


def start_refresher(interval: float = SPOOL_REFRESH_INTERVAL) -> None:
    """Start the one background refresher (idempotent). It runs immediately so
    the inventory exists before the first status event, then every interval.
    Started from server startup; tests disable it by never calling this (and
    drive refresh_spool_snapshot() directly)."""
    global _refresher_thread, _refresher_stop
    if _refresher_thread is not None and _refresher_thread.is_alive():
        return
    _refresher_stop = threading.Event()

    def loop() -> None:
        stop = _refresher_stop
        while not stop.is_set():
            try:
                refresh_spool_snapshot()
            except Exception as e:
                log.warning(f"[Spoolman] inventory refresh failed ({type(e).__name__}: {e})")
            if stop.wait(interval):
                return

    _refresher_thread = threading.Thread(target=loop, name="spoolman-refresh", daemon=True)
    _refresher_thread.start()


def stop_refresher() -> None:
    global _refresher_thread
    _refresher_stop.set()
    t = _refresher_thread
    if t is not None:
        t.join(timeout=2)
    _refresher_thread = None


def refresher_running() -> bool:
    return _refresher_thread is not None and _refresher_thread.is_alive()


_last_spool_info: dict = {}   # printer_id -> what the last density lookup saw


def last_spool_info(printer_id: str) -> dict:
    """What get_spool_density() last saw for this printer: {"status": "found" |
    "none" | "unreachable", and for "found" also spool_id, material, vendor}.
    {} if it was never called. "none" = Spoolman answered but no spool has this
    printer's name as location; "unreachable" = it didn't answer."""
    return dict(_last_spool_info.get(printer_id) or {})


def _tray_filament_target(printer_id: str) -> tuple[bool, int | None]:
    """(is a tray printer, the active tray's linked spool id).

    A printer is a tray printer when it reports Canvas trays or has tray links.
    On one, the filament feeding the extruder is the active tray's linked
    spool — not "whichever spool Spoolman returns first for the printer's
    location", which is ambiguous once every linked spool shares that
    location."""
    p = _state.printers.get(printer_id)
    ci = (getattr(p, "status", None) or {}).get("canvas_info") or {}
    links = _state.tray_map.get(printer_id) or {}
    is_tray = bool(ci.get("canvas_list")) or bool(links)
    active = ci.get("active_tray_id", -1)
    spool_id = links.get(str(active)) if isinstance(active, int) and active >= 0 else None
    return is_tray, spool_id


def get_spool_density(printer_id: str) -> float | None:
    """Return the filament density (g/cm³) for the filament feeding the printer.

    On a tray printer that is the active tray's linked spool; on a single-spool
    printer it is the spool whose location is the printer's name. None when no
    spool is linked/assigned, the spool has no density, or Spoolman cannot be
    reached: callers keep the last known density instead of switching to a
    default that would disagree with amounts already booked. Designed to run in
    a thread pool executor.
    """
    loc = _printer_location(printer_id)
    _last_spool_info[printer_id] = {"status": "unreachable"}
    try:
        base = get_spoolman_url()
        is_tray, spool_id = _tray_filament_target(printer_id)
        if is_tray and spool_id is None:
            # Nothing is linked to the active tray. The location is shared by
            # every linked spool, so picking one would be a guess.
            _last_spool_info[printer_id] = {"status": "none"}
            return None
        if spool_id is not None:
            url = f"{base}/api/v1/spool/{int(spool_id)}"
        else:
            url = f"{base}/api/v1/spool?location={urllib.parse.quote(loc)}"
        with urllib.request.urlopen(_spoolman_request(url), timeout=3) as resp:
            data = json.loads(resp.read())
        if not isinstance(data, list):
            data = [data]
        if not data or not data[0]:
            _last_spool_info[printer_id] = {"status": "none"}
        else:
            filament = data[0].get("filament", {}) or {}
            _last_spool_info[printer_id] = {
                "status":   "found",
                "spool_id": data[0].get("id"),
                "material": filament.get("material") or None,
                "vendor":   (filament.get("vendor") or {}).get("name") or None,
            }
            density = filament.get("density")
            if density and float(density) > 0:
                return float(density)
    except Exception:
        pass
    return None


def find_spool_at_location(printer_id: str) -> tuple:
    """("found", spool_id) | ("none", None) | ("unreachable", None): the spool
    that has this printer's name as its Spoolman location right now."""
    loc = _printer_location(printer_id)
    try:
        url = f"{get_spoolman_url()}/api/v1/spool?location={urllib.parse.quote(loc)}"
        with urllib.request.urlopen(_spoolman_request(url), timeout=3) as resp:
            data = json.loads(resp.read())
    except Exception:
        return "unreachable", None
    return ("found", data[0].get("id")) if data else ("none", None)


def spoolman_set_location(spool_id: int, printer_id: str) -> None:
    """Set location on a single spool without touching any other spools."""
    loc = _printer_location(printer_id)
    try:
        base = get_spoolman_url()
        req = _spoolman_request(
            f"{base}/api/v1/spool/{spool_id}",
            method="PATCH", body=json.dumps({"location": loc}).encode(),
        )
        urllib.request.urlopen(req, timeout=3).close()
        log.info(f"[Spoolman] Spool {spool_id} location → {loc}")
    except Exception as e:
        log.warning(f"[Spoolman] Set location skipped ({e})")


def spoolman_release(spool_id: int, printer_id: str) -> None:
    """Clear a spool's Spoolman location when it still names this printer.

    Called when a tray stops linking a spool (unlinked, or relinked to a
    different one) and no other tray on this printer links it. The location is
    cleared only if it still names this printer, so a spool moved elsewhere in
    Spoolman meanwhile is left alone. Blocking — run in an executor.
    """
    loc = _printer_location(printer_id)
    try:
        base = get_spoolman_url()
        with urllib.request.urlopen(
                _spoolman_request(f"{base}/api/v1/spool/{int(spool_id)}"), timeout=3) as resp:
            spool = json.loads(resp.read())
        if (spool.get("location") or "") != loc:
            return
        req = _spoolman_request(
            f"{base}/api/v1/spool/{int(spool_id)}",
            method="PATCH", body=json.dumps({"location": ""}).encode(),
        )
        urllib.request.urlopen(req, timeout=3).close()
        log.info(f"[Spoolman] Spool {spool_id} location cleared (no longer in {loc})")
    except Exception as e:
        log.warning(f"[Spoolman] Release skipped ({e})")


def _notify_spool_level(
    result: dict,
    printer_id: str,
    loop: asyncio.AbstractEventLoop,
) -> None:
    """Broadcast low/empty spool warnings from a thread-pool executor."""
    remaining = result.get("remaining_weight", 0)
    total     = result.get("initial_weight", 0)
    name      = result.get("filament", {}).get("name") or f"Spool {result.get('id', '?')}"

    if remaining <= 0:
        msg: dict | None = {"type": "spool_empty", "spool": result, "printer_id": printer_id}
    elif total > 0 and (remaining / total) < 0.1:
        msg = {"type": "spool_low", "spool": result, "printer_id": printer_id}
    else:
        msg = None
    if msg:
        asyncio.run_coroutine_threadsafe(broadcast_to_browsers(msg), loop)

    notif = load_notif_settings()
    spool_low_cfg = notif.get("spool_low", {})
    if remaining > 0 and notify.key_wanted("spool_low"):
        threshold = float(spool_low_cfg.get("threshold", 100))
        if remaining <= threshold:
            notify.notify(notify.Notification(
                event="spool_low", printer_id=printer_id,
                title=f"Spool almost empty — {name}",
                body=f"{round(remaining)}g remaining on {printer_id}.",
                extra={"spool_id": result.get("id"), "remaining_g": round(remaining)},
            ))


def spoolman_use(spool_id: int, grams: float) -> dict:
    """Tell Spoolman that `grams` were used from a spool (PUT /spool/{id}/use).
    Not idempotent on Spoolman's side, so callers must only call it once per
    ledger entry (see ledger.py). Blocking; run it in an executor.

    Returns {"outcome": "ok", "result": <spool json>} | {"outcome": "not_found",
    "message": ...} (404: the spool is gone) | {"outcome": "error", "message": ...}.
    """
    try:
        body = json.dumps({"use_weight": round(float(grams), 1)}).encode()
        req = _spoolman_request(f"{get_spoolman_url()}/api/v1/spool/{int(spool_id)}/use", method="PUT", body=body)
        with urllib.request.urlopen(req, timeout=5) as resp:
            return {"outcome": "ok", "result": json.loads(resp.read())}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"outcome": "not_found", "message": f"Spoolman has no spool with id {spool_id} (was it deleted?)"}
        return {"outcome": "error", "message": f"Spoolman answered HTTP {e.code}"}
    except urllib.error.URLError as e:
        reason = e.reason
        # Only failures known to happen before a connection carried the
        # request are safe to retry. A timeout/reset wrapped in URLError may
        # have been applied by Spoolman already, so keep it uncertain.
        safe = isinstance(reason, (ConnectionRefusedError, socket.gaierror))
        if isinstance(reason, OSError) and not isinstance(
                reason, (TimeoutError, ConnectionError)):
            safe = safe or reason.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH,
                                            errno.EHOSTDOWN, errno.ENETDOWN)
        if safe:
            return {"outcome": "error", "message": f"Could not reach Spoolman ({type(reason).__name__})"}
        return {"outcome": "uncertain",
                "message": ("Spoolman did not answer after the request was sent, so it may or may not have been "
                            f"applied ({type(reason).__name__}). Check the spool in Spoolman, then Retry or Discard.")}
    except (TimeoutError, http.client.HTTPException, ConnectionError, OSError) as e:
        # The request may have been sent and applied before the connection died.
        return {"outcome": "uncertain",
                "message": ("Spoolman did not answer after the request was sent, so it may or may not have been "
                            f"applied ({type(e).__name__}). Check the spool in Spoolman, then Retry or Discard.")}
    except Exception as e:
        return {"outcome": "error", "message": f"Could not send to Spoolman ({type(e).__name__})"}
