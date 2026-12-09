/* Spooler frontend: state, theme, WebSocket, message handling, status helpers.
   Split across app-*.js (plain scripts sharing one global scope); load order is in index.html. */
"use strict";

// The backend also accepts WebSocket upgrades on the plain HTTP port itself
// ("combo" mode), so by default we just reconnect to the page's own origin
// (same hostname + port) — this is what makes Spooler work through a
// single-port tunnel/reverse proxy (e.g. Cloudflare Tunnel → http://ip:8080)
// with zero extra config: Cloudflare always presents the browser with the
// standard port (443, so location.port is blank) and forwards the upgrade
// through the same route as regular HTTP.
//
// The one case that still needs a separate port is a *direct* HTTPS
// connection to Spooler's own self-signed listener (HTTPS_PORT, e.g. LAN PWA
// installs) — TLS has to be terminated before the request line is even
// visible, so that path can't be combo'd and keeps using WSS_PORT.
//
// SPOOLER_WS_HOST (WS_HOST env var) forces a specific host for edge cases
// (e.g. running HTTPS_PORT=443 directly with no reverse proxy in front).
const _directHttpsPort = location.protocol === "https:" && location.port && location.port !== "443";
let WS_URL;
if (window.SPOOLER_WS_HOST) {
  WS_URL = (location.protocol === "https:" ? "wss://" : "ws://") + window.SPOOLER_WS_HOST;
} else if (_directHttpsPort) {
  WS_URL = `wss://${location.hostname}:${window.SPOOLER_WSS_PORT ?? 8766}`;
} else {
  WS_URL = (location.protocol === "https:" ? "wss://" : "ws://") + location.host;
}
const SPOOLMAN_URL = "/api/spoolman/api/v1";

// ─── Theme ────────────────────────────────────────────────────────────────────
// localStorage "theme" = "system" | "light" | "dark", shared with the new
// frontend. No value means "system": follow the browser's or the operating
// system's setting, live.
const _themeMedia = window.matchMedia ? window.matchMedia("(prefers-color-scheme: light)") : null;
function themeMode() {
  const v = localStorage.getItem("theme");
  return v === "light" || v === "dark" ? v : "system";
}
function themeIsLight() {
  const m = themeMode();
  return m === "system" ? !!(_themeMedia && _themeMedia.matches) : m === "light";
}
function applyTheme() {
  document.body.classList.toggle("light-mode", themeIsLight());
}
function setThemeMode(mode) {
  if (mode === "light" || mode === "dark") localStorage.setItem("theme", mode);
  else localStorage.removeItem("theme");
  applyTheme();
}
applyTheme();
_themeMedia?.addEventListener("change", () => { if (themeMode() === "system") applyTheme(); });

// Redirect to login on any 401 from our own API
const _fetch = window.fetch.bind(window);
window.fetch = async function(url, options) {
  const resp = await _fetch(url, options);
  if (resp.status === 401 && typeof url === "string" && url.startsWith("/api/")) {
    location.replace("/login");
  }
  return resp;
};

let ws       = null;
let printers = {}; // id → printer data
let history  = []; // print history log
let spools   = []; // spool inventory from Spoolman
let trayMap  = {}; // printer_id → { tray_id_str → spoolman_spool_id }
let buttons  = []; // webhook buttons from buttons.json (see buttons.py)
let buttonStates = {}; // power button id → "on"/"off", as last reported or assumed
let autoOffStates = {}; // power button id → "armed"/"cooling"/"switching_off", or absent
let features = {}; // key → {name, description, enabled, locked, missing, risky, requires}

function featureEnabled(key) {
  // Unknown/not-yet-loaded features default to on so the UI doesn't flash
  // hidden-then-shown while /api/features is still loading on first paint.
  return features[key] ? features[key].enabled : true;
}

// ─── Spoolman field helpers ────────────────────────────────────────────────────
function spoolName(s)       { return [s.filament?.vendor?.name, s.filament?.material, s.filament?.name].filter(Boolean).join(" ") || `Spool ${s.id}`; }
function spoolColorHex(s)   { const h = s.filament?.color_hex || "888888"; return h.startsWith("#") ? h : "#" + h; }
function spoolRemaining(s)  { return Math.round(s.remaining_weight ?? 0); }
function spoolTotal(s)      { return Math.round(s.initial_weight ?? 1000); }
function spoolPct(s)        { const t = spoolTotal(s); return t > 0 ? Math.round(spoolRemaining(s) / t * 100) : 0; }
function spoolAssignedTo(s) { return s.location || null; }

// The spool linked to one Canvas slot, normalized for rendering. Prefers the
// server's canonical join (printer.tray_spools, which also knows about
// missing/archived/stale links) and falls back to the client-side trayMap +
// spool list for an older payload. null when nothing usable is linked.
function linkedSpoolView(printer, trayId) {
  const row = (printer.tray_spools || []).find(t => t.tray_id === trayId);
  if (row) {
    if (row.spool_id == null || row.name == null) return null;   // unlinked/missing/unreachable
    return { name: row.name, material: row.material, color: row.color_hex || "#888888",
             remaining: row.remaining_g, pct: row.remaining_pct };
  }
  const linkedId = (trayMap[printer.id] || {})[String(trayId)];
  const sp = linkedId != null ? spools.find(s => s.id === linkedId) : null;
  if (!sp) return null;
  return { name: spoolName(sp), material: sp.filament?.material || null,
           color: spoolColorHex(sp), remaining: spoolRemaining(sp), pct: spoolPct(sp) };
}

// A spool seen from its side (the flat face): outer flange, the wound
// filament as a thick ring, and the hub hole. The winding ring is drawn as an
// arc that fills clockwise from the top in 10 % steps, so the reel shows how
// much is left at a glance. Colour is the tray's own Canvas colour, which is
// what makes a mismatch with the small Spoolman-colour dot visible.
function spoolGauge(color, pct, num) {
  const c = color || "#888888";
  const known = Number.isFinite(pct);
  const level = known ? Math.max(0, Math.min(100, Math.round(pct / 10) * 10)) : 0;
  const cx = 13, cy = 11, r = 6.2;
  const label = num == null ? "" : String(num);
  let wind = "";
  if (!known) {
    // Unknown (no spool linked / no data): show the filament colour faintly.
    wind = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${escAttr(c)}"
                    stroke-width="4.8" opacity=".28"/>`;
  } else if (level >= 100) {
    wind = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${escAttr(c)}" stroke-width="4.8"/>`;
  } else if (level > 0) {
    const a0 = -Math.PI / 2, a1 = a0 + 2 * Math.PI * level / 100;
    const x0 = (cx + r * Math.cos(a0)).toFixed(2), y0 = (cy + r * Math.sin(a0)).toFixed(2);
    const x1 = (cx + r * Math.cos(a1)).toFixed(2), y1 = (cy + r * Math.sin(a1)).toFixed(2);
    const arc = `M ${x0} ${y0} A ${r} ${r} 0 ${level > 50 ? 1 : 0} 1 ${x1} ${y1}`;
    wind = `<path d="${arc}" fill="none" stroke="${escAttr(c)}" stroke-width="4.8"/>`;
  }
  return `<svg class="canvas-tray-gauge" viewBox="0 0 26 22" role="img"
               aria-label="Tray ${label}${known ? ", " + Math.round(pct) + "% remaining" : ", no spool linked"}">
    <circle cx="${cx}" cy="${cy}" r="9.6" fill="var(--text-muted)" opacity=".14"/>
    <circle cx="${cx}" cy="${cy}" r="9.6" fill="none" stroke="var(--text-muted)" stroke-width="0.85" opacity=".45"/>
    <circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="var(--text-muted)" stroke-width="4.8" opacity=".16"/>
    ${wind}
    <circle cx="${cx}" cy="${cy}" r="3.6" fill="var(--surface)" stroke="var(--text-muted)" stroke-width=".8" opacity=".85"/>
    <text x="${cx}" y="${cy}" dy=".35em" text-anchor="middle"
          class="canvas-tray-gauge-num" fill="var(--text-muted)"
          font-size="${label.length > 1 ? 4.6 : 5.4}" font-weight="700">${escHtml(label)}</text>
  </svg>`;
}
// Find a printer by its Spoolman location string (name or legacy ID/IP).
function printerByLocation(loc) {
  if (!loc) return null;
  return printers[loc] || Object.values(printers).find(p => p.name === loc) || null;
}
// The location string to store in Spoolman for a given printer ID — the printer's name.
function printerLocation(printerId) {
  return printers[printerId]?.name || printerId;
}

let currentPickerPrinterId = null;
let currentPickerTrayId    = null; // non-null → picker is in tray-link mode
let currentPickerMaterial  = null; // the material picked in the spool picker's first step
let currentPickerShowAll   = false; // the slot asks which spool it is: every spool shown anyway
let _currentFilePrinterId  = null;
let _currentFileList       = []; // cached file objects for the open file browser
let _materialDensityMap = {}; // material name → density g/cm³

// ─── Filament metadata (brands + materials from SpoolmanDB) ───────────────────
async function loadFilamentMeta() {
  try {
    const r = await fetch("/api/filament-meta");
    if (!r.ok) return;
    const { brands, materials } = await r.json();

    _materialDensityMap = {};
    materials.forEach(m => { _materialDensityMap[m.name] = m.density; });

    const bSel = document.getElementById("spool-input-brand");
    const mSel = document.getElementById("spool-input-material");

    // Rebuild brand dropdown
    bSel.innerHTML = '<option value="">– Select brand –</option>';
    brands.forEach(b => {
      const o = document.createElement("option");
      o.value = o.textContent = b;
      bSel.appendChild(o);
    });
    const bOther = document.createElement("option");
    bOther.value = "__other__"; bOther.textContent = "Other…";
    bSel.appendChild(bOther);

    // Rebuild material dropdown
    mSel.innerHTML = '<option value="">– Select material –</option>';
    materials.forEach(m => {
      const o = document.createElement("option");
      o.value = o.textContent = m.name;
      mSel.appendChild(o);
    });
    const mOther = document.createElement("option");
    mOther.value = "__other__"; mOther.textContent = "Other…";
    mSel.appendChild(mOther);
  } catch (_) {}
}

// ─── WebSocket connection ──────────────────────────────────────────────────────
// Exponential backoff instead of a fixed delay — reconnecting instantly in a
// tight loop against a server that's actually down just adds load for no
// benefit; reconnecting fast is far more useful in the common case (a brief
// network blip), so the delay starts short and only grows if it keeps failing.
const RECONNECT_DELAYS = [1000, 2000, 5000, 10000, 30000];
let _reconnectAttempt = 0;
let _reconnectTimer = null;

function _showConnBanner() {
  document.getElementById("conn-banner").hidden = false;
  document.body.classList.add("ws-disconnected");
}
function _hideConnBanner() {
  document.getElementById("conn-banner").hidden = true;
  document.body.classList.remove("ws-disconnected");
}

function connect() {
  clearTimeout(_reconnectTimer);
  ws = new WebSocket(WS_URL);

  ws.onopen = () => {
    console.log("[WS] Connected");
    _reconnectAttempt = 0;
    _hideConnBanner();
    // Always re-fetch full state on (re)connect, not just the initial load —
    // whatever happened while disconnected (printer events we never saw)
    // must not linger as stale data once the connection is back.
    send({ action: "list_printers" });
    if (featureEnabled("webhook_buttons")) send({ action: "list_buttons" });
    loadHistory();
    loadLedger();
    if (featureEnabled("service_log")) loadService();
    if (featureEnabled("job_queue")) loadQueue();
    loadSecurityStatus();
    fetchSpools();
  };

  ws.onmessage = (ev) => {
    try {
      handleMessage(JSON.parse(ev.data));
    } catch (e) {
      console.error("[WS] Bad message", e);
    }
  };

  ws.onclose = (ev) => {
    if (ev.code === 1008) { location.replace("/login"); return; }
    console.warn("[WS] Disconnected, retrying…");
    _showConnBanner();
    const delay = RECONNECT_DELAYS[Math.min(_reconnectAttempt, RECONNECT_DELAYS.length - 1)];
    _reconnectAttempt++;
    _reconnectTimer = setTimeout(connect, delay);
  };

  ws.onerror = () => ws.close();
}

function send(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(obj));
  }
}

// Mobile browsers routinely kill WebSockets while a tab/PWA is backgrounded.
// Don't wait for the next scheduled reconnect (which could be up to 30s into
// an already-stale backoff) once the user actually comes back to look at it.
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible") return;
  if (!ws || ws.readyState === WebSocket.CLOSED || ws.readyState === WebSocket.CLOSING) {
    _reconnectAttempt = 0;
    clearTimeout(_reconnectTimer);
    connect();
  } else if (ws.readyState === WebSocket.OPEN) {
    send({ action: "list_printers" });
    if (featureEnabled("webhook_buttons")) send({ action: "list_buttons" });
    loadHistory();
    fetchSpools();
  }
});

// ─── Message handling ──────────────────────────────────────────────────────────
function handleMessage(msg) {
  switch (msg.type) {
    case "printer_update":
      _noteServerTime(msg.printer.server_time);
      printers[msg.printer.id] = msg.printer;
      renderPrinter(msg.printer);
      if (typeof updateQueueProgress === "function") updateQueueProgress(msg.printer);
      if (msg.printer.id === _currentFilePrinterId) updateUploadUi();
      syncEmptyState();
      break;
    case "printer_removed":
      delete printers[msg.printer_id];
      const el = document.getElementById(`card-${CSS.escape(msg.printer_id)}`);
      if (el) el.remove();
      syncEmptyState();
      break;
    case "info":
      toast(msg.message);
      break;
    case "error":
      toast(msg.message, true);
      break;
    case "ledger_update":
      _setLedgerBadge(msg);
      if (spoolsPanel.classList.contains("open")) loadLedger();
      break;
    case "history_update": {
      const h = history.find(e => e.id === msg.id);
      if (h) { Object.assign(h, msg.fields || {}); renderHistory(); }
      break;
    }
    case "history_snapshot": {
      const h = history.find(e => e.id === msg.id);
      if (h) { h.snapshot = true; renderHistory(); }
      break;
    }
    case "history_entry":
      history.unshift(msg.entry);
      renderHistory();
      toast(`Print logged: ${msg.entry.filament_g}g used`);
      if (featureEnabled("service_log")) loadService();
      if (featureEnabled("job_queue")) loadQueue();
      break;
    case "spool_empty":
      spools = spools.map(s => s.id === msg.spool.id ? msg.spool : s);
      Object.values(printers).forEach(p => renderPrinter(p));
      toast(`⚠ Spool empty: ${spoolName(msg.spool)} — assign a new spool`, true);
      break;
    case "spool_low":
      spools = spools.map(s => s.id === msg.spool.id ? msg.spool : s);
      Object.values(printers).forEach(p => renderPrinter(p));
      toast(`Spool low: ${spoolName(msg.spool)} — ${spoolRemaining(msg.spool)}g remaining`);
      break;
    case "file_list":
      if (msg.printer_id === _currentFilePrinterId) renderFileList(msg.files, msg.error);
      break;
    case "file_info":
      _applyFileInfo(msg);
      break;
    case "tray_map":
      trayMap = msg.tray_map || {};
      Object.values(printers).forEach(p => renderPrinter(p));
      break;
    case "cc2_discovered":
      if (document.body.classList.contains("no-printers-manage")) break;
      for (const ip of (msg.ips || [])) {
        toastAction(`CC2 found at ${ip} — enter access code to add`, "Add", () => {
          resetPrinterForm();
          document.getElementById("input-ip").value = ip;
          document.getElementById("input-name").value = `CC2 (${ip})`;
          inputType.value = "cc2";
          labelAccessCode.style.display = "flex";
          openPrinters();
          inputAccessCode.focus();
        }, 12000);
      }
      break;
    case "buttons":
      buttons = msg.buttons || [];
      buttonStates = {};
      autoOffStates = {};
      buttons.forEach(b => {
        if (b.state) buttonStates[b.id] = b.state;
        if (b.auto_off_state) autoOffStates[b.id] = b.auto_off_state;
      });
      renderSidebarButtons();
      Object.values(printers).forEach(p => renderPrinter(p));
      // The settings list reads the same array; refresh it in place so a save
      // or delete shows without a page reload (app-settings loads after this
      // script, so the handler is resolved at message time).
      if (typeof _renderSettingsButtons === "function") _renderSettingsButtons();
      break;
    case "buttons_changed":
      // The server sent no payload on purpose (permission-aware redaction):
      // ask for this client's view of the list.
      if (featureEnabled("webhook_buttons")) send({ action: "list_buttons" });
      break;
    case "buttons_saved":
      if (!msg.button) break;             // unknown id: the server sends an error instead
      buttons = buttons.filter(b => b.id !== msg.button.id).concat([msg.button]);
      // A save can change the target, so the old state no longer applies.
      delete buttonStates[msg.button.id];
      if (msg.button.state) buttonStates[msg.button.id] = msg.button.state;
      delete autoOffStates[msg.button.id];
      if (msg.button.auto_off_state) autoOffStates[msg.button.id] = msg.button.auto_off_state;
      renderSidebarButtons();
      Object.values(printers).forEach(p => renderPrinter(p));
      if (typeof _onButtonSaved === "function") _onButtonSaved(msg.button);
      else if (typeof _renderSettingsButtons === "function") _renderSettingsButtons();
      break;
    case "button_result":
      if (msg.state) {
        buttonStates[msg.button_id] = msg.state;
        Object.values(printers).forEach(p => renderPrinter(p));
      }
      if (msg.ok) toast(`${msg.label}: sent (HTTP ${msg.status})`);
      else toast(`${msg.label}: ${msg.error || "failed"}`, true);
      break;
    case "button_state":
      // Another browser pressed the same power button: keep every client on
      // the same state.
      if (msg.button_id && msg.state) {
        buttonStates[msg.button_id] = msg.state;
        Object.values(printers).forEach(p => renderPrinter(p));
      }
      // The auto-off channel sends this with no state: it only announces that
      // a switch-off is pending (armed / cooling / switching_off) or dropped.
      if (msg.button_id && "auto_off_state" in msg) {
        if (msg.auto_off_state) autoOffStates[msg.button_id] = msg.auto_off_state;
        else delete autoOffStates[msg.button_id];
        Object.values(printers).forEach(p => renderPrinter(p));
      }
      break;
    case "power_vendor":
      if (typeof _onPowerVendor === "function") _onPowerVendor(msg);
      break;
    case "power_targets":
      if (typeof _onPowerTargets === "function") _onPowerTargets(msg);
      break;
    case "power_test":
      if (typeof _onPowerTest === "function") _onPowerTest(msg);
      break;
    case "features_changed":
      _applyFeatures(msg.features || []);
      break;
  }
}

// ─── Webhook buttons ──────────────────────────────────────────────────────────
function buttonAppliesTo(b, printerId) {
  return b.placement != null && b.placement === printerId;
}

function runButton(id, printerId) {
  const b = buttons.find(x => x.id === id);
  if (!b) return;
  // While a switch-off is pending the button pulsates, and a press means
  // "cancel that" — not "toggle the plug now", which would cut the power
  // immediately instead of after the cooldown.
  if (autoOffStates[id]) {
    if (!confirm(`Cancel the automatic switch-off for "${b.label}"?`)) return;
    send({ action: "cancel_auto_off", button_id: id });
    return;
  }
  if (b.confirm && !confirm(`Run "${b.label}"?`)) return;
  send({ action: "run_button", button_id: id, printer_id: printerId || null });
}

function renderSidebarButtons() {
  const box = document.getElementById("sidebar-buttons");
  if (!box) return;
  if (!featureEnabled("webhook_buttons")) { box.innerHTML = ""; return; }
  const unscoped = buttons.filter(b => b.placement == null);
  box.innerHTML = unscoped.map(b =>
    `<button class="sidenav-item" onclick="runButton('${escAttr(b.id)}')">
       <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
         <polygon points="13,2 3,14 12,14 11,22 21,10 12,10"/>
       </svg>
       <span>${escHtml(b.label)}</span>
     </button>`).join("");
}

// ─── Status helpers ────────────────────────────────────────────────────────────
// The backend's PrinterConnection.to_dict() already normalizes every
// protocol's raw status codes into a single small vocabulary (see
// printers/base.py classify_display_state): offline, idle, preparing,
// printing, pausing, paused, complete, cancelled, stopping, error, unknown.
// The dot and badge both read that same "state" string directly — no more
// separate raw-code interpretation here, so they can never disagree with
// each other or with the backend's own notion of what's happening.
const STATE_LABEL = {
  offline:   "Offline",
  idle:      "Idle",
  preparing: "Preparing",
  printing:  "Printing",
  pausing:   "Pausing",
  paused:    "Paused",
  complete:  "Complete",
  cancelled: "Cancelled",
  stopping:  "Stopping",
  error:     "Error",
  unknown:   "Unknown status",
};

function getPrintStatus(printer) {
  return printer.state || (printer.connected ? "idle" : "offline");
}

function statusClass(s) {
  return STATE_LABEL[s] ? s : "idle";
}

function isActivelyPrinting(printer) {
  const s = getPrintStatus(printer);
  return ["printing", "preparing"].includes(s);
}


// firmware-badge:begin
// Firmware that hasn't been tested with this version of Spooler gets a small
// yellow notice (information only; nothing is blocked). An unknown version
// (firmware_tested == null) and a tested one show nothing.
const _FIRMWARE_ISSUES_URL = "https://github.com/tharje/spooler-v2/issues";
function firmwareBadgeHtml(printer) {
  if (printer.firmware_tested !== false || !printer.firmware_version) return "";
  const tip = `Firmware ${printer.firmware_version} has not been tested with this version of Spooler. ` +
              `If something doesn't work as expected, it may be the firmware. Please report it on GitHub.`;
  return ` <a class="fw-badge" href="${_FIRMWARE_ISSUES_URL}" target="_blank" rel="noopener" ` +
         `title="${escAttr(tip)}" aria-label="${escAttr(tip)}">⚠ untested firmware</a>`;
}
function serviceBadgeHtml(printer) {
  if (typeof _serviceDuePrinters === "undefined" || !_serviceDuePrinters.has(printer.id)) return "";
  return ` <a class="fw-badge service-badge-card" href="#" onclick="showPage('service');return false;" ` +
         `title="A service reminder is due. Open the service logbook.">🔧 service due</a>`;
}
function spaghettiRowHtml(printer) {
  const sp = printer.spaghetti;
  if (!sp) return "";
  const when = new Date(sp.at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  const [tone, text] = {
    ok:          ["ok",   "Obico: everything looks OK"],
    suspect:     ["warn", `Obico: something looks off (${sp.bad} of ${sp.frames} checks)`],
    alert:       ["bad",  "Obico: possible print failure"],
    unavailable: ["off",  "Obico: detector not reachable"],
  }[sp.state] || ["off", "Obico"];
  return `<div class="spaghetti-row ${tone}" title="Last check ${escAttr(when)}">
    <span class="spaghetti-dot"></span><span>${escHtml(text)}</span><span class="spaghetti-time">${escHtml(when)}</span></div>`;
}
function datasetRowHtml(printer) {
  if (!printer.dataset) return "";
  const id = escAttr(printer.id);
  return `<div class="dataset-row" title="Pictures saved for the failure-detection data">
    <span>Collecting pictures (${printer.dataset.pictures})</span>
    <button class="btn" onclick="markPicture('${id}','ok')">Looks OK</button>
    <button class="btn" onclick="markPicture('${id}','failed')">Failing now</button></div>`;
}
async function markPicture(printerId, label) {
  try {
    const r = await fetch("/api/dataset/label", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ printer_id: printerId, label }) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || "Something went wrong");
    toast(label === "ok" ? "Saved as OK" : "Saved as failing");
  } catch (e) { toast(e.message, true); }
}
// firmware-badge:end

// clock-sync:begin
// last_seen is the SERVER's epoch time. The browser's clock may differ, so every
// printer message carries server_time and we keep the difference as an offset;
// "now" for any comparison with last_seen is then the server's now.
let _clockOffsetS = 0;
function _noteServerTime(serverEpochS) {
  if (typeof serverEpochS === "number" && isFinite(serverEpochS)) _clockOffsetS = serverEpochS - Date.now() / 1000;
}
function _serverNowS() { return Date.now() / 1000 + _clockOffsetS; }

// Data goes stale faster while actively printing (30s) than otherwise (2min)
// -- a frozen temperature reading matters a lot more mid-print than while idle.
function isStale(printer) {
  if (!printer.connected || printer.last_seen == null) return false; // offline is its own distinct state
  const thresholdS = isActivelyPrinting(printer) ? 30 : 120;
  return (_serverNowS() - printer.last_seen) > thresholdS;
}

function formatAgo(epochSeconds) {
  const diff = Math.max(0, Math.round(_serverNowS() - epochSeconds));
  if (diff < 60) return `${diff}s ago`;
  const mins = Math.round(diff / 60);
  if (mins < 60) return `${mins}m ago`;
  return `${Math.round(mins / 60)}h ago`;
}
// clock-sync:end

// Returns the printer object that currently has this spool loaded as its active tray, or null.
function getSpoolActivePrinter(spoolId) {
  for (const [pid, trays] of Object.entries(trayMap)) {
    const p = printers[pid];
    if (!p) continue;
    const activeTray = p.status?.canvas_info?.active_tray_id ?? -1;
    if (activeTray >= 0 && trays[String(activeTray)] === spoolId) return p;
  }
  return null;
}

function isPaused(printer) {
  const s = getPrintStatus(printer);
  return ["paused", "pausing"].includes(s);
}

// Minimal reason box — full visual treatment (icons per category, etc.) is T3's
// job; this just satisfies T2's "show why" requirement without guessing text
// for anything not actually verified.
const _REASON_KIND_LABEL = { pause: "Paused", stop: "Stopped", error: "Error" };
const _REASON_CATEGORY_LABEL = {
  filament_runout: "Filament runout",
  nozzle_clog:     "Nozzle clog",
  thermal:         "Thermal issue",
  collision:       "Collision detected",
  power_loss:      "Power loss",
  door_open:       "Door open",
  leveling:        "Leveling failed",
  fan:             "Fan fault",
  motion:          "Motion fault",
  sensor:          "Sensor fault",
  hardware:        "Hardware fault",
  connection:      "Lost communication with a printer part",
  system:          "System error",
  filament_feed:   "Filament feed problem",
  filament_tangle: "Filament tangled",
  user:            "User action",
  unknown:         "Reason not yet identified",
};
const _REASON_INITIATOR_LABEL = {
  spooler: "from Spooler",
  printer: "reported by printer",
  gcode: "planned in the g-code",
  unknown: "from printer screen, app, or unknown source",
};

function renderStandaloneFaultBox(printer) {
  // A fault reported outside any print (e.g. a failed bed levelling/
  // calibration run) -- printer.state_reason doesn't cover this, so it has
  // its own box. Shown only when there's no print-related reason already
  // (that one takes priority; the two shouldn't both be live at once anyway).
  const f = printer.standalone_fault;
  if (!f || printer.state_reason) return "";
  const detail = f.message || _REASON_CATEGORY_LABEL[f.category] || _REASON_CATEGORY_LABEL.unknown;
  return `
    <div class="reason-box reason-box-error">
      <div class="reason-box-main">
        <strong>Fault</strong> reported by printer${detail ? ` — ${escHtml(detail)}` : ""}
      </div>
      ${f.action ? `<div class="reason-box-action">${escHtml(f.action)}</div>` : ""}
      ${f.code ? (featureEnabled("service_log")
          ? `<button type="button" class="reason-box-code reason-box-code-btn" onclick="viewErrorCode('${escAttr(printer.id)}', '${escAttr(String(f.code))}')">Code: ${escHtml(String(f.code))} ›</button>`
          : `<div class="reason-box-code">Code: ${escHtml(String(f.code))}</div>`) : ""}
    </div>
  `;
}

function renderReasonBox(printer) {
  const r = printer.state_reason;
  if (!r) return "";
  const kindLabel = _REASON_KIND_LABEL[r.kind] || "Notice";
  const initiator = _REASON_INITIATOR_LABEL[r.initiated_by] || _REASON_INITIATOR_LABEL.unknown;
  // A pause/stop with a known initiator needs no generic detail: someone clicked
  // the button, or the file planned this pause. Showing "reason not yet
  // identified" after either would be actively misleading, so only append
  // category/message detail when there's something the printer/protocol reported.
  const knownSource = r.initiated_by === "spooler" || r.initiated_by === "gcode";
  const detail = knownSource
    ? (r.message || "")
    : (r.message || _REASON_CATEGORY_LABEL[r.category] || _REASON_CATEGORY_LABEL.unknown);
  return `
    <div class="reason-box ${r.kind === "error" ? "reason-box-error" : ""}">
      <div class="reason-box-main">
        <strong>${escHtml(kindLabel)}</strong> ${escHtml(initiator)}
        ${detail ? ` — ${escHtml(detail)}` : ""}
      </div>
      ${r.action ? `<div class="reason-box-action">${escHtml(r.action)}</div>` : ""}
      ${r.code ? (featureEnabled("service_log")
          ? `<button type="button" class="reason-box-code reason-box-code-btn" onclick="viewErrorCode('${escAttr(printer.id)}', '${escAttr(String(r.code))}')">Code: ${escHtml(String(r.code))} ›</button>`
          : `<div class="reason-box-code">Code: ${escHtml(String(r.code))}</div>`) : ""}
    </div>
  `;
}

function getProgress(printer) {
  const pi = printer.status?.PrintInfo;
  if (!pi) return null;
  // TotalTicks 100 means CurrentTicks is a percentage (CC2, Moonraker, PrusaLink): the
  // printer's own figure, the one on its screen and in the slicer. It goes first; layers
  // understate it, as the first layers take longest (issue #56). CC1 ticks are seconds.
  if (pi.TotalTicks === 100)
    return Math.max(0, Math.min(100, Math.round(pi.CurrentTicks ?? 0)));
  // CC1 sends its own percentage as Progress (its ticks are seconds): the one on
  // its screen. 0 is skipped, as a finished CC1 print reads 0 again.
  if (typeof pi.Progress === "number" && pi.Progress > 0)
    return Math.max(0, Math.min(100, Math.round(pi.Progress)));
  if ((pi.TotalLayer ?? 0) > 0)
    return Math.min(100, Math.round((pi.CurrentLayer / pi.TotalLayer) * 100));
  if ((pi.TotalTicks ?? 0) > 0)
    return Math.min(100, Math.round((pi.CurrentTicks / pi.TotalTicks) * 100));
  return null;
}

function getFilename(printer) {
  return printer.status?.PrintInfo?.Filename || printer.status?.PrintInfo?.FileName || "";
}

function formatTime(secs) {
  if (!secs || secs < 0) return "--:--";
  secs = Math.round(secs);
  const h = Math.floor(secs / 3600);
  const m = Math.floor((secs % 3600) / 60);
  const s = secs % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, "0")}m`;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function formatTimeLong(secs) {
  if (!secs || secs < 0) return "--";
  secs = Math.round(secs);
  const h = Math.floor(secs / 3600);
  const m = Math.floor((secs % 3600) / 60);
  const s = secs % 60;
  return `${String(h).padStart(2, "0")}h${String(m).padStart(2, "0")}m${String(s).padStart(2, "0")}s`;
}

// Manually formats hours/minutes (never via toLocaleTimeString) so the
// result is always 24-hour regardless of the browser's locale.
function formatFinishAt(remainingSecs) {
  if (!remainingSecs || remainingSecs <= 0) return null;
  const now    = new Date();
  const finish = new Date(now.getTime() + remainingSecs * 1000);
  const time   = `${String(finish.getHours()).padStart(2, "0")}:${String(finish.getMinutes()).padStart(2, "0")}`;
  const startOfDay = d => new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const daysAhead = Math.round((startOfDay(finish) - startOfDay(now)) / 86400000);
  if (daysAhead <= 0) return `Done ~${time}`;
  if (daysAhead === 1) return `Done tomorrow ${time}`;
  const dateStr = finish.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  return `Done ${dateStr}, ${time}`;
}

function tempColor(t) {
  if (!t) return "";
  if (t > 150) return "hot";
  if (t > 50)  return "warm";
  return "cool";
}

