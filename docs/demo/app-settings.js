/* Spooler frontend: Settings, push, backup, notification channels, printers panel. Plain scripts sharing one global scope; load order is in index.html. */
"use strict";

// ─── Sign out ─────────────────────────────────────────────────────────────────
async function signOut() {
  await fetch("/api/logout", { method: "POST" }).catch(() => {});
  location.replace("/login");
}
document.getElementById("btn-signout")?.addEventListener("click", signOut);
document.getElementById("btn-signout-nav")?.addEventListener("click", signOut);

// ─── App settings ─────────────────────────────────────────────────────────────
const _settingsModal          = document.getElementById("modal-app-settings");
const _settingsMenu           = document.getElementById("settings-menu");
const _settingsPwPage         = document.getElementById("settings-change-password");
const _settingsNotifPage      = document.getElementById("settings-notifications");
const _settingsPrintersPage   = document.getElementById("settings-printers");
const _settingsPrinterEditPage = document.getElementById("settings-printer-edit");
const _settingsBackupPage     = document.getElementById("settings-backup");
const _settingsFeaturesPage   = document.getElementById("settings-features");
const _settingsIntegrationsPage = document.getElementById("settings-integrations");
const _settingsApiPage = document.getElementById("settings-api");
const _settingsUsersPage = document.getElementById("settings-users");
const _settingsButtonsPage = document.getElementById("settings-buttons");

const _allSettingsPages = () => [_settingsPwPage, _settingsNotifPage, _settingsPrintersPage, _settingsPrinterEditPage, _settingsBackupPage, _settingsFeaturesPage, _settingsIntegrationsPage, _settingsApiPage, _settingsUsersPage, _settingsButtonsPage];

function _openSettings() {
  _allSettingsPages().forEach(p => p && (p.style.display = "none"));
  _settingsMenu.style.display = "";
  const tog = document.getElementById("toggle-light-mode");
  if (tog) tog.checked = document.body.classList.contains("light-mode");
  _settingsModal?.classList.add("open");
}
function _showSettingsPage(pageEl) {
  _settingsMenu.style.display = "none";
  _allSettingsPages().forEach(p => p && (p.style.display = "none"));
  pageEl.style.display = "";
}
function _backToSettingsMenu() {
  _allSettingsPages().forEach(p => p && (p.style.display = "none"));
  _settingsMenu.style.display = "";
}

function _renderSettingsPrinters() {
  const list = document.getElementById("settings-printer-list");
  if (!list) return;
  const items = Object.values(printers);
  if (!items.length) {
    list.innerHTML = '<p class="settings-printer-empty">No printers added yet.</p>';
    return;
  }
  list.innerHTML = items.map(p => `
    <div class="settings-printer-row">
      <div class="settings-printer-info">
        <span class="settings-printer-name">${escHtml(p.name)}</span>
        <span class="settings-printer-meta">${escHtml(p.ip)} &nbsp;·&nbsp; ${p.printer_type?.toUpperCase() || "CC1"}</span>
      </div>
      <button class="btn btn-secondary btn-sm" onclick="_settingsEditPrinter('${escAttr(p.id)}')">Edit</button>
    </div>
  `).join("");
}

let _settingsEditingPrinterId = null;

// Per-printer options (the "Options" box on the printer edit page). Each
// option row has an `data-option-for` list of printer types it applies to;
// rows that don't apply are hidden, and the whole box hides when none apply.
// To add an option: add a .option-row inside #settings-edit-options in
// index.html with data-option-for="cc1 cc2 ..." and read/write it where
// "auto_light" is handled in _settingsEditPrinter and the save handler.
function _syncPrinterOptions(type) {
  const box = document.getElementById("settings-edit-options");
  if (!box) return;
  let any = false;
  box.querySelectorAll(".option-row").forEach(row => {
    const applies = (row.dataset.optionFor || "").split(/\s+/).includes(type);
    row.style.display = applies ? "" : "none";
    any = any || applies;
  });
  box.style.display = any ? "" : "none";
}

function _settingsEditPrinter(id) {
  _settingsEditingPrinterId = id || null;
  const p = id ? printers[id] : null;
  const isNew = !p;

  document.getElementById("settings-printer-edit-title").textContent = isNew ? "Add Printer" : "Edit Printer";
  document.getElementById("settings-edit-name").value = p?.name || "";
  document.getElementById("settings-edit-ip").value = p?.ip || "";

  const typeSelect = document.getElementById("settings-edit-type");
  const typeReadonly = document.getElementById("settings-edit-type-readonly");
  if (isNew) {
    typeSelect.value = "cc1";
    typeSelect.style.display = "";
    typeReadonly.style.display = "none";
  } else {
    typeSelect.value = p.printer_type || "cc1";
    typeSelect.style.display = "none";
    typeReadonly.style.display = "";
    const typeLabels = {
      cc1:       "CC1 – Centauri Carbon 1 (WebSocket/SDCP)",
      cc2:       "CC2 – Centauri Carbon 2 (MQTT)",
      prusa:     "Prusa – PrusaLink HTTP API",
      moonraker: "Klipper – Moonraker HTTP API",
    };
    typeReadonly.textContent = typeLabels[p.printer_type] || typeLabels.cc1;
  }

  const curType = p ? p.printer_type : typeSelect.value;
  const needsKey = curType === "cc2" || curType === "prusa" || curType === "moonraker";
  document.getElementById("settings-edit-access-code-label").style.display = needsKey ? "" : "none";
  document.getElementById("settings-edit-access-code-text").textContent =
    curType === "cc2" ? "MQTT Password" : "API Key";
  const ac = document.getElementById("settings-edit-access-code");
  ac.value = "";
  ac.placeholder = (!isNew && p?.has_access_code)
    ? "Leave blank to keep current"
    : curType === "moonraker" ? "API key (optional)"
    : curType === "prusa" ? "API key from PrusaLink settings" : "12345";

  _syncPrinterOptions(curType);
  document.getElementById("settings-edit-autolight").checked = !!p?.auto_light;
  document.getElementById("btn-settings-printer-remove").style.display = isNew ? "none" : "";
  document.getElementById("btn-settings-printer-save").textContent = isNew ? "Add Printer" : "Save";

  _showSettingsPage(_settingsPrinterEditPage);
}


// Light mode toggle
(function () {
  const toggle = document.getElementById("toggle-light-mode");
  if (!toggle) return;
  toggle.checked = document.body.classList.contains("light-mode");
  toggle.addEventListener("change", () => {
    document.body.classList.toggle("light-mode", toggle.checked);
    localStorage.setItem("theme", toggle.checked ? "light" : "dark");
  });
})();

// Printers sub-page
document.getElementById("btn-settings-goto-printers")?.addEventListener("click", () => {
  _renderSettingsPrinters();
  _showSettingsPage(_settingsPrintersPage);
});
document.getElementById("btn-settings-back-printers")?.addEventListener("click", _backToSettingsMenu);
document.getElementById("btn-settings-add-printer")?.addEventListener("click", () => {
  _settingsEditPrinter(null);
});
document.getElementById("btn-settings-scan-printers")?.addEventListener("click", () => {
  send({ action: "discover" });
  toast("Scanning for printers…");
});

// Printer edit sub-page
document.getElementById("btn-settings-back-printer-edit")?.addEventListener("click", () => {
  _renderSettingsPrinters();
  _showSettingsPage(_settingsPrintersPage);
});
document.getElementById("settings-edit-type")?.addEventListener("change", function () {
  _syncPrinterOptions(this.value);
  const needsKey = this.value === "cc2" || this.value === "prusa" || this.value === "moonraker";
  document.getElementById("settings-edit-access-code-label").style.display = needsKey ? "" : "none";
  document.getElementById("settings-edit-access-code-text").textContent =
    this.value === "cc2" ? "MQTT Password" : "API Key";
  document.getElementById("settings-edit-access-code").placeholder =
    this.value === "moonraker" ? "API key (optional)"
    : this.value === "prusa" ? "API key from PrusaLink settings" : "12345";
});
document.getElementById("btn-settings-printer-save")?.addEventListener("click", () => {
  const name = document.getElementById("settings-edit-name").value.trim();
  const ip   = document.getElementById("settings-edit-ip").value.trim();
  const access_code = document.getElementById("settings-edit-access-code").value.trim();
  const auto_light = document.getElementById("settings-edit-autolight").checked;
  if (!ip) { toast("IP address is required"); return; }
  if (_settingsEditingPrinterId) {
    send({ action: "update_printer", printer_id: _settingsEditingPrinterId, name, ip, access_code, auto_light });
  } else {
    const printer_type = document.getElementById("settings-edit-type").value;
    send({ action: "add_printer", ip, name: name || undefined, printer_type, access_code, auto_light });
  }
  _renderSettingsPrinters();
  _showSettingsPage(_settingsPrintersPage);
});
document.getElementById("btn-settings-printer-remove")?.addEventListener("click", () => {
  if (!_settingsEditingPrinterId) return;
  if (!confirm("Remove this printer?")) return;
  send({ action: "remove_printer", printer_id: _settingsEditingPrinterId });
  _renderSettingsPrinters();
  _showSettingsPage(_settingsPrintersPage);
});

// Password sub-page
document.getElementById("btn-settings-goto-password")?.addEventListener("click", () => {
  document.getElementById("settings-new-password").value = "";
  document.getElementById("settings-confirm-password").value = "";
  _showSettingsPage(_settingsPwPage);
});
document.getElementById("btn-settings-back")?.addEventListener("click", _backToSettingsMenu);
document.getElementById("btn-app-settings-save")?.addEventListener("click", async () => {
  const pw  = document.getElementById("settings-new-password").value;
  const pw2 = document.getElementById("settings-confirm-password").value;
  if (pw.length < 8)  { toast("Password must be at least 8 characters"); return; }
  if (pw !== pw2)     { toast("Passwords do not match"); return; }
  const r = await fetch("/api/change-password", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password: pw }),
  });
  if (r.ok) {
    toast("Password updated");
    _backToSettingsMenu();
  } else {
    const d = await r.json().catch(() => ({}));
    toast(d.error || "Failed to update password");
  }
});

// ─── Push notifications ───────────────────────────────────────────────────────

function _urlBase64ToUint8Array(b64) {
  const pad = "=".repeat((4 - b64.length % 4) % 4);
  const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, c => c.charCodeAt(0));
}

async function _subscribePush() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) return null;
  try {
    const reg = await navigator.serviceWorker.ready;
    const keyResp = await fetch("/api/push-public-key");
    if (!keyResp.ok) { console.warn("Push: could not get public key", keyResp.status); return null; }
    const { publicKey } = await keyResp.json();
    const sub = await reg.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: _urlBase64ToUint8Array(publicKey),
    });
    const r = await fetch("/api/push-subscribe", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(sub.toJSON()),
    });
    if (!r.ok) { console.warn("Push: server rejected subscription", r.status); return null; }
    return sub;
  } catch (e) {
    console.warn("Push subscribe failed:", e);
    return null;
  }
}

async function _unsubscribePush() {
  if (!("serviceWorker" in navigator)) return;
  try {
    const reg = await navigator.serviceWorker.ready;
    const sub = await reg.pushManager.getSubscription();
    if (sub) {
      await fetch("/api/push-unsubscribe", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ endpoint: sub.endpoint }),
      });
      await sub.unsubscribe();
    }
  } catch (e) {
    console.warn("Push unsubscribe failed:", e);
  }
}

// Events added with T10. Each gets an on/off switch, optionally a camera
// picture switch and one numeric parameter; rendered here instead of as
// hand-written HTML so the list, the form and the save code can't drift apart.
const _EXTRA_NOTIF_EVENTS = [
  { key: "started", group: "progress",         label: "Print started",    desc: "When a print begins", image: true },
  { key: "paused", group: "progress",          label: "Print paused",     desc: "When a print pauses, with the cause (pauses you start from Spooler aren't announced)", image: true },
  { key: "error", group: "problems",           label: "Print error",      desc: "When the printer reports an error, with the cause and code when known -- during a print, or a standalone run (e.g. a failed bed levelling/calibration)", image: true },
  { key: "filament_runout", group: "problems", label: "Filament runout",  desc: "When the printer stops because filament ran out", image: true },
  { key: "firmware", group: "status",        label: "Firmware changed", desc: "When a printer reports a different firmware version than before (and whether it is tested with Spooler)" },
  { key: "spaghetti", group: "problems",       label: "Possible print failure", desc: "When the spaghetti detector thinks a print is failing (set up under Services and data)", image: true },
  { key: "service", group: "status",         label: "Service due",      desc: "When a service reminder in the logbook has come due (set under Service)" },
  { key: "auto_power_off", group: "status",   label: "Switched off after cooldown", desc: "When Spooler switches a printer's plug off after a print, once the nozzle has cooled (switch it on per power button)" },
  { key: "requests", group: "status",        label: "New print request", desc: "When someone asks for a print (only sent to those who handle requests)",
    perm: "requests.manage" },
  { key: "offline", group: "problems",         label: "Printer offline",  desc: "When a printer has been unreachable for a while, and when it comes back",
    param: { name: "minutes", label: "Minutes offline before notifying", def: 5, min: 1, max: 1440 } },
];

function _notifEventRowHtml(ev, s) {
  return `
    <div class="notif-row">
      <div class="notif-info">
        <span class="notif-label">${escHtml(ev.label)}</span>
        <span class="notif-desc">${escHtml(ev.desc)}</span>
      </div>
      <label class="toggle-switch">
        <input type="checkbox" id="notif-ev-${ev.key}-on" ${s[ev.key]?.enabled ? "checked" : ""} />
        <span class="toggle-slider"></span>
      </label>
    </div>
    ${ev.image ? `<div class="notif-param"><label class="notif-chip"><input type="checkbox" id="notif-ev-${ev.key}-image" ${s[ev.key]?.image ? "checked" : ""} /><span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/><circle cx="12" cy="13" r="4"/></svg> Include photo</span></label></div>` : ""}
    ${ev.param ? `<div class="notif-param"><label>${escHtml(ev.param.label)}<input type="number" id="notif-ev-${ev.key}-${ev.param.name}" value="${s[ev.key]?.[ev.param.name] ?? ev.param.def}" min="${ev.param.min}" max="${ev.param.max}" /></label></div>` : ""}
  `;
}

// Some events only ever reach users with a permission (new print requests).
const _notifEventAllowed = ev => !ev.perm || (window.SPOOLER_PERMS || []).includes(ev.perm);

function _renderExtraNotifEvents(s) {
  for (const group of new Set(_EXTRA_NOTIF_EVENTS.map(ev => ev.group))) {
    const host = document.getElementById(`notif-extra-${group}`);
    if (host) host.innerHTML = _EXTRA_NOTIF_EVENTS.filter(ev => ev.group === group && _notifEventAllowed(ev))
      .map(ev => _notifEventRowHtml(ev, s)).join("");
  }
}

// "N on" pill on each event menu, counted from the switches inside it.
function _updateNotifEventPills() {
  document.querySelectorAll(".notif-ev-pill").forEach(pill => {
    const group = pill.closest(".notif-group");
    const total = group.querySelectorAll('.notif-row input[type="checkbox"]').length;
    const on = group.querySelectorAll('.notif-row input[type="checkbox"]:checked').length;
    pill.textContent = on ? `${on} of ${total} on` : "none on";
  });
}
document.getElementById("settings-notifications")?.addEventListener("change", _updateNotifEventPills);

function _collectExtraNotifEvents() {
  const out = {};
  for (const ev of _EXTRA_NOTIF_EVENTS.filter(_notifEventAllowed)) {
    const o = { enabled: document.getElementById(`notif-ev-${ev.key}-on`)?.checked ?? false };
    if (ev.image) o.image = document.getElementById(`notif-ev-${ev.key}-image`)?.checked ?? false;
    if (ev.param) o[ev.param.name] = parseFloat(document.getElementById(`notif-ev-${ev.key}-${ev.param.name}`)?.value) || ev.param.def;
    out[ev.key] = o;
  }
  return out;
}

// ─── My channels (a user's own ntfy/Telegram/Discord/webhook) ───────────────
const _MY_CHANNEL_INFO = {
  ntfy:     { title: "ntfy", help: "ntfy.sh or your own ntfy server. Install the ntfy app and subscribe to your topic." },
  telegram: { title: "Telegram", help: "Send any message to the Spooler bot, then enter your chat ID (e.g. from @userinfobot). The bot token is only needed if you want to use your own bot." },
  discord:  { title: "Discord", help: "Channel settings → Integrations → Webhooks → copy the webhook address." },
  webhook:  { title: "Webhook", help: "Spooler sends each of your notifications as JSON (POST) to this address." },
};
const _MY_FIELD_LABELS = {
  "ntfy.url": "ntfy server (blank = ntfy.sh)", "ntfy.topic": "ntfy topic", "ntfy.token": "ntfy access token (optional)",
  "telegram.chat_id": "Your Telegram chat ID", "telegram.thread_id": "Topic number (optional, for groups with topics)",
  "telegram.token": "Own bot token (optional)", "discord.webhook": "Discord webhook address", "webhook.url": "Webhook address",
};
const _canOwnChannels = () => (window.SPOOLER_PERMS || []).includes("notify.channels");

function _renderMyChannels(chans) {
  const host = document.getElementById("notif-mychannels");
  if (!host) return;
  const on = Object.values(chans).filter(c => c.enabled && c.configured).length;
  const pill = document.getElementById("notif-mychannels-summary");
  if (pill) pill.textContent = on ? `${on} on` : "none on";
  host.innerHTML = Object.entries(chans).map(([key, ch]) => {
    const info = _MY_CHANNEL_INFO[key] || { title: key, help: "" };
    const status = !ch.configured ? "Not set up" : (ch.enabled ? "On" : "Off");
    const fields = ch.fields.map(f => `<div class="integration-field">
      <label>${escHtml(_MY_FIELD_LABELS[f.key] || f.key)}
        <input type="${f.secret ? "password" : "text"}" data-my-key="${escAttr(f.key)}" value="${f.secret ? "" : escAttr(f.value || "")}"
               placeholder="${escAttr(f.secret ? (f.set ? "•••• (leave blank to keep)" : "Not set") : "")}" autocomplete="off" />
      </label>${f.secret && f.set ? `<div class="integration-field-meta"><button type="button" class="btn btn-secondary btn-sm" data-my-clear="${escAttr(f.key)}">Remove</button></div>` : ""}
    </div>`).join("");
    return `<details class="notif-channel" data-my-channel="${key}">
      <summary>
        <span class="notif-label">${escHtml(info.title)}</span>
        <span class="notif-channel-status${ch.configured ? "" : " missing"}">${status}</span>
        <label class="toggle-switch" onclick="event.stopPropagation()">
          <input type="checkbox" data-my-enabled="${key}" ${ch.enabled ? "checked" : ""} />
          <span class="toggle-slider"></span>
        </label>
      </summary>
      <div class="notif-channel-body">
        <p class="report-desc">${escHtml(info.help)}</p>
        ${fields}
        <div class="integration-test-row"><button type="button" class="btn btn-secondary btn-sm" data-my-test="${key}">Send test</button></div>
      </div>
    </details>`;
  }).join("");
  host.querySelectorAll("button[data-my-clear]").forEach(btn => btn.addEventListener("click", async () => {
    const channel = btn.closest("[data-my-channel]").dataset.myChannel;
    const r = await _patchMyChannel({ channel, clear: [btn.dataset.myClear] });
    if (r) { _renderMyChannels(r); toast("Removed"); }
  }));
  host.querySelectorAll("button[data-my-test]").forEach(btn => btn.addEventListener("click", async () => {
    const key = btn.dataset.myTest;
    btn.disabled = true; btn.textContent = "Sending…";
    try {
      if (!await _saveMyChannel(key)) return;
      const r = await fetch(`/api/my-channels/${encodeURIComponent(key)}/test`, { method: "POST" });
      const d = await r.json().catch(() => ({}));
      toast(d.message || (r.ok ? "Sent" : "Failed"), !d.ok);
    } finally {
      btn.disabled = false; btn.textContent = "Send test";
    }
  }));
}

async function _patchMyChannel(body) {
  const r = await fetch("/api/my-channels", { method: "PATCH", headers: { "Content-Type": "application/json" },
                                              body: JSON.stringify(body) }).catch(() => null);
  const d = await r?.json().catch(() => ({}));
  if (!r?.ok) { toast(d?.error || "Could not save", true); return null; }
  return d.channels;
}

async function _saveMyChannel(key) {
  const box = document.querySelector(`#notif-mychannels [data-my-channel="${key}"]`);
  if (!box) return true;
  const values = {};
  box.querySelectorAll("[data-my-key]").forEach(i => { values[i.dataset.myKey] = i.value; });
  const enabled = box.querySelector("[data-my-enabled]")?.checked ?? false;
  return !!await _patchMyChannel({ channel: key, enabled, values });
}

async function _saveAllMyChannels() {
  if (!_canOwnChannels()) return true;
  for (const box of document.querySelectorAll("#notif-mychannels [data-my-channel]")) {
    if (!await _saveMyChannel(box.dataset.myChannel)) return false;
  }
  return true;
}

async function _loadMyChannels() {
  const group = document.getElementById("notif-mychannels-group");
  if (!group) return;
  group.style.display = _canOwnChannels() ? "" : "none";
  if (!_canOwnChannels()) return;
  const r = await fetch("/api/my-channels").catch(() => null);
  if (!r?.ok) { group.style.display = "none"; return; }
  _renderMyChannels((await r.json()).channels || {});
}

// Notifications sub-page UI. Admins (settings.manage) edit the shared setup:
// channels, thresholds, photos and the events those channels get; their own
// devices follow it. Everyone else picks just which events reach their own
// devices (browser push), saved per user.
const _canManageNotif = () => (window.SPOOLER_PERMS || []).includes("settings.manage");

// Setting key behind each switch on the page.
const _notifEventKeys = () => ["finished", "layer", "nozzle_idle", "nozzle_cooled", "nozzle_printing", "bed_cooled", "spool_low",
                               ..._EXTRA_NOTIF_EVENTS.map(ev => ev.key)];

async function _populateNotifForm() {
  const admin = _canManageNotif();
  _settingsNotifPage?.classList.toggle("notif-personal", !admin);
  const note = document.getElementById("notif-events-note");
  if (note) note.textContent = admin
    ? "Events are sent to the shared channels above, and to your own devices and channels."
    : "These choices are for your own devices and channels. Thresholds and the shared channels are set by an admin. You only hear about printers you have access to.";
  if (admin) await _reloadChannels(false);
  await _loadMyChannels();
  const resp = await fetch(admin ? "/api/notification-settings" : "/api/my-notifications").catch(() => null);
  let s = resp?.ok ? await resp.json().catch(() => ({})) : {};
  if (!admin) {
    // Shape the per-user on/off choices like the shared settings so one form fills both.
    s = Object.fromEntries(Object.entries(s.events || {}).map(([k, on]) => [k, { enabled: on }]));
  }
  const set = (id, val) => {
    const el = document.getElementById(id);
    if (el) el[typeof val === "boolean" ? "checked" : "value"] = val;
  };
  set("notif-finished-on",               s.finished?.enabled        ?? false);
  set("notif-layer-on",                  s.layer?.enabled           ?? false);
  set("notif-layer-number",              s.layer?.layer             ?? 1);
  set("notif-layer-image",               s.layer?.image             ?? false);
  set("notif-nozzle-idle-on",            s.nozzle_idle?.enabled     ?? false);
  set("notif-nozzle-idle-threshold",     s.nozzle_idle?.threshold   ?? 50);
  set("notif-nozzle-cooled-on",          s.nozzle_cooled?.enabled   ?? false);
  set("notif-nozzle-cooled-threshold",   s.nozzle_cooled?.threshold ?? 50);
  set("notif-nozzle-printing-on",        s.nozzle_printing?.enabled ?? false);
  set("notif-nozzle-printing-threshold", s.nozzle_printing?.threshold ?? 260);
  set("notif-bed-cooled-on",             s.bed_cooled?.enabled      ?? false);
  set("notif-bed-cooled-threshold",      s.bed_cooled?.threshold    ?? 40);
  set("notif-spool-low-on",              s.spool_low?.enabled       ?? false);
  set("notif-spool-low-threshold",       s.spool_low?.threshold     ?? 100);
  set("notif-finished-image",            s.finished?.image          ?? false);
  _renderExtraNotifEvents(s);
  _syncNotifParams();
  _updateNotifEventPills();
}

function _syncNotifParams() {
  const show = (paramId, checkId) => {
    const param = document.getElementById(paramId);
    const cb    = document.getElementById(checkId);
    if (param && cb) param.style.display = cb.checked ? "" : "none";
  };
  show("notif-layer-param",           "notif-layer-on");
  show("notif-nozzle-idle-param",     "notif-nozzle-idle-on");
  show("notif-nozzle-cooled-param",   "notif-nozzle-cooled-on");
  show("notif-nozzle-printing-param", "notif-nozzle-printing-on");
  show("notif-bed-cooled-param",      "notif-bed-cooled-on");
  show("notif-spool-low-param",       "notif-spool-low-on");
}

["notif-layer-on","notif-nozzle-idle-on","notif-nozzle-cooled-on","notif-nozzle-printing-on","notif-bed-cooled-on","notif-spool-low-on"].forEach(id =>
  document.getElementById(id)?.addEventListener("change", _syncNotifParams));

document.getElementById("btn-settings-goto-notifications")?.addEventListener("click", () => {
  _populateNotifForm();
  _showSettingsPage(_settingsNotifPage);
});
document.getElementById("btn-settings-back-notif")?.addEventListener("click", _backToSettingsMenu);

// ─── Backup / restore ───────────────────────────────────────────────────────
async function _renderAutoBackupList() {
  const list = document.getElementById("backup-auto-list");
  if (!list) return;
  list.innerHTML = '<span class="backup-auto-empty">Loading…</span>';
  try {
    const r = await fetch("/api/backups");
    const backups = r.ok ? await r.json() : [];
    if (!backups.length) {
      list.innerHTML = '<span class="backup-auto-empty">No automatic backups yet.</span>';
      return;
    }
    list.innerHTML = backups.map(b => {
      const date = new Date(b.modified * 1000).toLocaleString();
      const kb   = (b.size / 1024).toFixed(0);
      return `<div class="backup-auto-row">
        <span>${escHtml(date)} · ${kb} KB</span>
        <a href="/api/backups/${encodeURIComponent(b.name)}" class="btn btn-secondary btn-sm">Download</a>
      </div>`;
    }).join("");
  } catch (_) {
    list.innerHTML = '<span class="backup-auto-empty">Could not load backups.</span>';
  }
}

function _populateBackupIntervalField() {
  const input = document.getElementById("backup-interval-days");
  if (!input) return;
  const field = integrations.fields.find(f => f.key === "backup.interval_days");
  input.value = field ? field.value : 1;
}

document.getElementById("btn-settings-goto-backup")?.addEventListener("click", async () => {
  _showSettingsPage(_settingsBackupPage);
  _renderAutoBackupList();
  await loadIntegrations();
  _populateBackupIntervalField();
});
document.getElementById("btn-settings-back-backup")?.addEventListener("click", _backToSettingsMenu);

document.getElementById("btn-backup-interval-save")?.addEventListener("click", async () => {
  const input = document.getElementById("backup-interval-days");
  const days = parseInt(input.value, 10);
  if (isNaN(days) || days < 0) {
    toast("Enter a number of days (0 or more)", true);
    return;
  }
  try {
    const r = await fetch("/api/integrations", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ values: { "backup.interval_days": days } }),
    });
    const data = await r.json();
    if (!r.ok) {
      toast(data.error || "Could not save interval", true);
      return;
    }
    toast(days === 0 ? "Automatic backups disabled" : `Interval set to ${days} day(s)`);
  } catch (e) {
    toast("Could not save interval: " + e.message, true);
  }
});

document.getElementById("btn-settings-goto-features")?.addEventListener("click", () => {
  _showSettingsPage(_settingsFeaturesPage);
  _renderFeaturesList();
});
document.getElementById("btn-settings-back-features")?.addEventListener("click", _backToSettingsMenu);

document.getElementById("btn-settings-goto-integrations")?.addEventListener("click", () => {
  _showSettingsPage(_settingsIntegrationsPage);
  _renderIntegrationsList();
  loadImportBrands();
  _renderServerSettings();
});
document.getElementById("btn-settings-back-integrations")?.addEventListener("click", _backToSettingsMenu);

document.getElementById("btn-backup-download")?.addEventListener("click", () => {
  const q = new URLSearchParams();
  if (document.getElementById("backup-include-secrets")?.checked) q.set("include_secrets", "1");
  if (document.getElementById("backup-include-files")?.checked) q.set("include_files", "1");
  const url = `/api/backup${q.toString() ? `?${q}` : ""}`;
  const a = document.createElement("a");
  a.href = url;
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
});

document.getElementById("btn-backup-restore")?.addEventListener("click", async () => {
  const input = document.getElementById("backup-restore-file");
  const file = input?.files?.[0];
  if (!file) {
    toast("Choose a backup file first");
    return;
  }
  if (!confirm("This overwrites current printers, history and settings with the contents of this backup, and restarts Spooler. Continue?")) {
    return;
  }
  try {
    const r = await fetch("/api/restore", { method: "POST", body: file });
    const data = await r.json();
    if (!r.ok) {
      toast(data.error || "Restore failed", true);
      return;
    }
    toast(data.message || "Restored — reloading…");
    setTimeout(() => location.reload(), 4000);
  } catch (e) {
    toast("Restore failed: " + e.message, true);
  }
});
document.getElementById("btn-notif-save")?.addEventListener("click", async () => {
  const gb = id => document.getElementById(id)?.checked ?? false;
  const gv = id => parseFloat(document.getElementById(id)?.value) || 0;
  const s = {
    finished:        { enabled: gb("notif-finished-on"), image: gb("notif-finished-image") },
    layer:           { enabled: gb("notif-layer-on"),           layer:     gv("notif-layer-number"), image: gb("notif-layer-image") },
    nozzle_idle:     { enabled: gb("notif-nozzle-idle-on"),     threshold: gv("notif-nozzle-idle-threshold") },
    nozzle_cooled:   { enabled: gb("notif-nozzle-cooled-on"),   threshold: gv("notif-nozzle-cooled-threshold") },
    nozzle_printing: { enabled: gb("notif-nozzle-printing-on"), threshold: gv("notif-nozzle-printing-threshold") },
    bed_cooled:      { enabled: gb("notif-bed-cooled-on"),      threshold: gv("notif-bed-cooled-threshold") },
    spool_low:       { enabled: gb("notif-spool-low-on"),       threshold: gv("notif-spool-low-threshold") },
    ..._collectExtraNotifEvents(),
  };
  const admin = _canManageNotif();
  // Browser push needs this browser's permission. Other channels (ntfy,
  // Telegram, ...) don't, so a refusal here must not block saving.
  const anyEnabled = Object.values(s).some(v => v.enabled);
  if (featureEnabled("notify_webpush") && "Notification" in window) {
    if (anyEnabled) {
      const perm = await Notification.requestPermission();
      if (perm !== "granted") {
        toast("Browser notifications are blocked — other channels still work");
      } else {
        const sub = await _subscribePush();
        if (!sub) toast("Push subscription failed — browser notifications may not arrive when the app is closed");
      }
    } else {
      await _unsubscribePush();
    }
  }
  if (!await _saveAllMyChannels()) return;
  let r;
  if (admin) {
    if (!await _saveAllChannelFields()) return;
    r = await fetch("/api/notification-settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(s),
    });
    // An admin's own devices follow the shared setup.
    if (r.ok) await fetch("/api/my-notifications", { method: "POST", headers: { "Content-Type": "application/json" },
                                                     body: JSON.stringify({ events: null }) }).catch(() => {});
  } else {
    const events = Object.fromEntries(_notifEventKeys().map(k => [k, !!s[k]?.enabled]));
    r = await fetch("/api/my-notifications", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ events }),
    });
  }
  if (r.ok) {
    toast("Notification settings saved");
    _backToSettingsMenu();
  } else {
    toast("Failed to save notification settings");
  }
});

async function _testBrowserPush() {
  const perm = await Notification.requestPermission();
  if (perm !== "granted") { toast("Allow notifications in browser settings first"); return; }
  const sub = await _subscribePush();
  if (!sub) { toast("Could not register push subscription"); return; }
  const r = await fetch("/api/push-test", { method: "POST" });
  if (r.ok) {
    toast("Test notification sent — check your phone");
  } else {
    const d = await r.json().catch(() => ({}));
    toast(d.error || "Failed to send test notification");
  }
}

// ─── Notification channels (where notifications are sent) ────────────────────
// Web push is built in; the rest are configured here with the same field
// store as Settings → Services and data (/api/integrations), and switched on/off
// with the same feature switches the server enforces (/api/features).
const _NOTIF_CHANNELS = [
  { key: "webpush",  feature: "notify_webpush",  title: "Browser push", prefix: null,
    help: "Notifications on this device, even when the app is closed. Allow notifications in your browser when asked." },
  { key: "ntfy",     feature: "notify_ntfy",     title: "ntfy",     prefix: "ntfy.",
    help: "ntfy.sh or your own ntfy server. Install the ntfy app and subscribe to the topic." },
  { key: "telegram", feature: "notify_telegram", title: "Telegram", prefix: "telegram.",
    help: "Create a bot with @BotFather, send it a message, and enter the bot token and your chat ID. For a group with topics, add the topic number too (the number in the topic link, e.g. t.me/c/123/7 → 7)." },
  { key: "discord",  feature: "notify_discord",  title: "Discord",  prefix: "discord.",
    help: "Channel settings → Services and data → Webhooks → copy the webhook address." },
  { key: "webhook",  feature: "notify_webhook",  title: "Webhook",  prefix: "webhook.",
    help: "Spooler sends each notification as JSON (POST) to this address." },
  { key: "mqtt",     feature: "notify_mqtt",     title: "MQTT",     prefix: "mqtt.",
    help: "Publishes each notification as JSON to a topic on your MQTT broker (spooler/notification), with the picture on spooler/notification/image. Uses the broker set under Integrations → MQTT; automations on your broker (Home Assistant among them) can act on it." },
];

function _channelFieldsHtml(ch) {
  if (!ch.prefix) return "";
  return integrations.fields.filter(f => f.key.startsWith(ch.prefix)).map(f => {
    const secret = f.type === "secret";
    if (f.type === "bool") {
      return `<div class="integration-field">
        <div style="display:flex;align-items:center;gap:10px;justify-content:space-between">
          <span>${escHtml(f.label)}</span>
          <label class="toggle-switch">
            <input type="checkbox" data-ch-key="${escAttr(f.key)}"
                   ${f.value ? "checked" : ""} ${f.locked ? "disabled" : ""} />
            <span class="toggle-slider"></span>
          </label>
        </div>
      </div>`;
    }
    const inputType = secret ? "password" : f.type === "int" ? "number" : "text";
    const placeholder = secret ? (f.set ? "•••• (leave blank to keep)" : "Not set") : "";
    const remove = (secret && f.set && !f.locked)
      ? `<button type="button" class="btn btn-secondary btn-sm" data-ch-clear="${escAttr(f.key)}">Remove</button>` : "";
    return `<div class="integration-field">
      <label>${escHtml(f.label)}
        <input type="${inputType}" data-ch-key="${escAttr(f.key)}"
               value="${secret ? "" : escAttr(f.value ?? "")}" placeholder="${escAttr(placeholder)}"
               ${f.locked ? "disabled" : ""} autocomplete="off" />
      </label>${remove ? `<div class="integration-field-meta">${remove}</div>` : ""}
    </div>`;
  }).join("");
}

function _renderNotifChannels() {
  const host = document.getElementById("notif-channels");
  if (!host) return;
  const summary = document.getElementById("notif-channels-summary");
  if (summary) {
    const on = _NOTIF_CHANNELS.filter(ch => features[ch.feature]?.enabled && !features[ch.feature]?.missing).length;
    summary.textContent = on ? `${on} on` : "none on";
  }
  host.innerHTML = _NOTIF_CHANNELS.map(ch => {
    const f = features[ch.feature];
    if (!f) return "";
    const result = integrations.tests?.[ch.key];
    const status = f.missing ? "Not set up" : (f.enabled ? "On" : "Off");
    return `
    <details class="notif-channel" data-channel="${ch.key}">
      <summary>
        <span class="notif-label">${escHtml(ch.title)}</span>
        <span class="notif-channel-status${f.missing ? " missing" : ""}">${status}</span>
        <label class="toggle-switch" onclick="event.stopPropagation()">
          <input type="checkbox" data-ch-feature="${ch.feature}" ${f.enabled ? "checked" : ""} ${f.locked ? "disabled" : ""} />
          <span class="toggle-slider"></span>
        </label>
      </summary>
      <div class="notif-channel-body">
        <p class="report-desc">${escHtml(ch.help)}</p>
        ${_channelFieldsHtml(ch)}
        <div class="integration-test-row">
          <button type="button" class="btn btn-secondary btn-sm" data-ch-test="${ch.key}">Send test</button>
          ${result ? `<span class="integration-test-result ${result.ok ? "ok" : "fail"}">${escHtml(result.message)}</span>` : ""}
        </div>
      </div>
    </details>`;
  }).join("");

  host.querySelectorAll("input[data-ch-feature]").forEach(input => {
    input.addEventListener("change", async () => {
      const key = input.dataset.chFeature, enabled = input.checked;
      try {
        const r = await fetch("/api/features", { method: "PATCH", headers: { "Content-Type": "application/json" },
                                                  body: JSON.stringify({ key, enabled }) });
        const data = await r.json();
        if (!r.ok) { toast(data.error || "Could not update", true); input.checked = !enabled; return; }
        features = {}; data.features.forEach(f => { features[f.key] = f; });
        _renderNotifChannels();
      } catch (e) { toast("Could not update: " + e.message, true); input.checked = !enabled; }
    });
  });
  host.querySelectorAll("button[data-ch-clear]").forEach(btn => btn.addEventListener("click", async () => {
    const r = await fetch("/api/integrations", { method: "PATCH", headers: { "Content-Type": "application/json" },
                                                  body: JSON.stringify({ clear: [btn.dataset.chClear] }) });
    if (r.ok) { await _reloadChannels(true); toast("Removed"); } else toast("Could not remove", true);
  }));
  host.querySelectorAll("button[data-ch-test]").forEach(btn => btn.addEventListener("click", () => _testChannel(btn.dataset.chTest, btn)));
}

async function _reloadChannels(keepOpen) {
  const open = new Set([...document.querySelectorAll("#notif-channels details[open]")].map(d => d.dataset.channel));
  const r = await fetch("/api/features");
  if (r.ok) { features = {}; (await r.json()).forEach(f => { features[f.key] = f; }); }
  await loadIntegrations();
  _renderNotifChannels();
  if (keepOpen) open.forEach(k => document.querySelector(`#notif-channels details[data-channel="${k}"]`)?.setAttribute("open", ""));
}

// Save the typed-in fields of one channel (blank secrets mean "unchanged").
// Checkboxes carry the bool: their .value is always "on", so reading it
// would silently flip every bool setting to false.
async function _saveChannelFields(chKey) {
  const values = {};
  document.querySelectorAll(`#notif-channels details[data-channel="${chKey}"] [data-ch-key]`).forEach(i => {
    values[i.dataset.chKey] = i.type === "checkbox" ? i.checked : i.value;
  });
  if (!Object.keys(values).length) return true;
  const r = await fetch("/api/integrations", { method: "PATCH", headers: { "Content-Type": "application/json" },
                                                body: JSON.stringify({ values }) });
  if (!r.ok) {
    const d = await r.json().catch(() => ({}));
    toast(d.error || "Could not save", true);
    return false;
  }
  return true;
}

async function _testChannel(chKey, btn) {
  if (chKey === "webpush") { await _testBrowserPush(); return; }
  btn.disabled = true; btn.textContent = "Sending…";
  try {
    if (!await _saveChannelFields(chKey)) return;
    const r = await fetch(`/api/integrations/${encodeURIComponent(chKey)}/test`, { method: "POST" });
    const d = await r.json().catch(() => ({}));
    if (r.status === 403) toast("Switch this channel on first", true);
    else toast(d.message || (r.ok ? "Sent" : "Failed"), !d.ok);
  } finally {
    await _reloadChannels(true);
  }
}

// Saving the notification page also saves any channel fields typed into it.
async function _saveAllChannelFields() {
  for (const ch of _NOTIF_CHANNELS) {
    if (ch.prefix && !await _saveChannelFields(ch.key)) return false;
  }
  return true;
}

// ─── Printers panel ────────────────────────────────────────────────────────────
const printersPanel = document.getElementById("panel-printers");

const inputType       = document.getElementById("input-type");
const labelAccessCode = document.getElementById("label-access-code");
const inputAccessCode = document.getElementById("input-access-code");

let _editingPrinterId = null;


function resetPrinterForm() {
  _editingPrinterId = null;
  document.getElementById("input-ip").value = "";
  document.getElementById("input-name").value = "";
  inputType.value = "cc1";
  inputType.style.display = "";
  document.getElementById("input-type-readonly").style.display = "none";
  inputAccessCode.value = "";
  inputAccessCode.placeholder = "12345";
  labelAccessCode.style.display = "none";

  document.getElementById("printer-panel-title").textContent = "Add Printer";
  document.getElementById("printer-discover-section").style.display = "";
  document.getElementById("printer-panel-divider").style.display = "";
  document.getElementById("printer-form-label").textContent = "Add manually";
  document.getElementById("btn-modal-confirm").innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
    <path d="M12 5v14M5 12h14"/>
  </svg> Add Printer`;
  document.getElementById("btn-remove-printer").style.display = "none";
}

inputType.addEventListener("change", () => {
  const needsKey = inputType.value === "cc2" || inputType.value === "prusa" || inputType.value === "moonraker";
  labelAccessCode.style.display = needsKey ? "flex" : "none";
  document.getElementById("label-access-code-text").textContent =
    inputType.value === "cc2" ? "MQTT Password" : "API Key";
  document.getElementById("input-access-code").placeholder =
    inputType.value === "moonraker" ? "API key (optional)"
    : inputType.value === "prusa" ? "API key from PrusaLink settings" : "12345";
});

// Adding, editing and removing printers needs printers.manage.
const _canManagePrinters = () => !document.body.classList.contains("no-printers-manage");
const openPrinters = () => {
  if (!_canManagePrinters()) { toast("You don't have permission to manage printers", true); return; }
  printersPanel.classList.add("open");
  historyBackdrop.classList.add("open");
};
const closePrinters = () => {
  printersPanel.classList.remove("open");
  historyBackdrop.classList.remove("open");
  resetPrinterForm();
};

document.getElementById("btn-add")?.addEventListener("click", () => {
  resetPrinterForm();
  openPrinters();
});
document.getElementById("btn-printers-close").addEventListener("click", closePrinters);

function _triggerDiscover(btn) {
  send({ action: "discover" });
  btn.disabled = true;
  btn.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
    <circle cx="11" cy="11" r="8"/><path d="m21 21-4.35-4.35"/>
  </svg> Scanning…`;
  setTimeout(() => {
    btn.disabled = false;
    btn.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
      <circle cx="11" cy="11" r="8"/><path d="m21 21-4.35-4.35"/>
    </svg> Scan for Printers`;
  }, 7000);
}
document.getElementById("btn-discover")?.addEventListener("click", e => {
  openPrinters();
  _triggerDiscover(e.currentTarget);
});

document.getElementById("btn-discover-panel")?.addEventListener("click", e => _triggerDiscover(e.currentTarget));

document.getElementById("btn-modal-confirm").addEventListener("click", () => {
  const ip          = document.getElementById("input-ip").value.trim();
  const name        = document.getElementById("input-name").value.trim();
  const access_code = inputAccessCode.value.trim();
  if (!ip) { toast("Enter an IP address", true); return; }
  if (_editingPrinterId) {
    if (!name) { toast("Enter a printer name", true); return; }
    send({ action: "update_printer", printer_id: _editingPrinterId, name, ip, access_code });
  } else {
    send({ action: "add_printer", ip, name: name || undefined, printer_type: inputType.value, access_code });
  }
  closePrinters();
});

document.getElementById("btn-remove-printer").addEventListener("click", () => {
  if (!_editingPrinterId) return;
  if (confirm("Remove this printer?")) {
    send({ action: "remove_printer", printer_id: _editingPrinterId });
    closePrinters();
  }
});

// ─── Webhook buttons ─────────────────────────────────────────────────────────
// Each button is an expandable row (the notification-group pattern): the
// summary carries label + placement, the body holds its parameters and the
// Save/Delete actions. "Add button" opens an empty row of the same shape.
let _newButtonDraft = null;               // the unsaved row opened by "Add button"
const _openButtonEditors = new Set();     // expanded rows, kept across re-renders

function _buttonPlacementName(p) {
  if (p == null) return "global";
  const pr = printers[p];
  return pr ? pr.name : p;
}

function _buttonPlacementOptions(selected, powerOnly = false) {
  const global = powerOnly ? [] : [`<option value="">Global (sidebar menu)</option>`];
  return global.concat(Object.values(printers).map(p =>
    `<option value="${escAttr(p.id)}"${p.id === selected ? " selected" : ""}>${escHtml(p.name)}</option>`))
    .join("");
}

const _VENDOR_NAMES = {
  home_assistant: "Home Assistant",
  shelly_gen2: "Shelly Gen2",
  shelly_gen1: "Shelly Gen1",
};
// Targets found by Detect, keyed by "vendor|address". In memory only: the
// list is a convenience for the open editor, not state the server keeps.
const _powerTargets = {};

function _powerTargetKey(vendor, baseUrl) {
  return `${vendor || ""}|${(baseUrl || "").trim().replace(/\/+$/, "")}`;
}

function _targetLabel(t) {
  // Home Assistant names are not unique ("Plug" twice is common), so the
  // entity id rides along; a Shelly channel number would only be noise.
  return String(t.id).includes(".") ? `${t.name} — ${t.id}` : t.name;
}

function _looksLikeHaSwitch(url) {
  return typeof url === "string" && url.includes("/api/services/switch/");
}

function _buttonEditorHtml(b) {
  const kind = b.kind === "power" ? "power" : "webhook";
  const vendor = b.vendor || "custom";
  const isVendor = vendor !== "custom";
  const placement = b.placement == null ? "" : b.placement;
  const idleDisabled = placement === "" ? " disabled" : "";
  const vendorOption = (value, text) =>
    `<option value="${value}"${vendor === value ? " selected" : ""}>${text}</option>`;
  const targets = _powerTargets[_powerTargetKey(vendor, b.base_url)] || [];
  // A saved target stays selectable before Detect has listed anything.
  const targetOptions = (targets.some(t => t.id === b.target)
    ? "" : (b.target
        ? `<option value="${escAttr(b.target)}" selected>${escHtml(b.target)}</option>`
        : ""))
    + targets.map(t =>
      `<option value="${escAttr(t.id)}"${t.id === b.target ? " selected" : ""}>${escHtml(_targetLabel(t))}</option>`).join("");
  const convert = b.id && !isVendor && _looksLikeHaSwitch(b.url)
    ? `<button class="btn btn-secondary" data-act="convert">Convert to Home Assistant</button>` : "";
  return `
    <div class="webhook-editor">
      <label class="input-label">Label<input class="input" data-field="label" maxlength="40" placeholder="Power printer" value="${escAttr(b.label || "")}" /></label>
      <label class="input-label">Type
        <select class="input" data-field="kind">
          <option value="webhook"${kind === "webhook" ? " selected" : ""}>Button in the card row</option>
          <option value="power"${kind === "power" ? " selected" : ""}>Power button (icon next to Stop)</option>
        </select>
        <span class="input-hint">A power button shows only an icon next to Stop, or alone while idle; its label is the tooltip.</span>
      </label>
      <label class="input-label">Switch
        <select class="input" data-field="vendor">
          ${vendorOption("custom", "Detect or custom HTTP request")}
          ${vendorOption("home_assistant", "Home Assistant")}
          ${vendorOption("shelly_gen2", "Shelly Gen2")}
          ${vendorOption("shelly_gen1", "Shelly Gen1")}
        </select>
        <span class="input-hint">A built-in vendor reads the switch state and toggles it for you; Custom sends exactly the request you write below.</span>
      </label>
      <div class="vendor-fields">
        <label class="input-label">Address<input class="input" data-field="base_url" placeholder="http://192.0.2.10:8123" value="${escAttr(b.base_url || "")}" /></label>
        <div class="vendor-token">
          <label class="input-label">API token (required)<input class="input" type="password" data-field="token" autocomplete="new-password" placeholder="Home Assistant long-lived access token" value="${escAttr(b.token || "")}" /></label>
          <span class="input-hint">Home Assistant: Profile → Security → Long-lived access tokens.</span>
        </div>
        <div class="shelly-auth">
          <label class="input-label">Username (optional)<input class="input" data-field="username" autocomplete="off" value="${escAttr(b.username || "")}" /></label>
          <label class="input-label">Password (optional)<input class="input" type="password" data-field="password" autocomplete="new-password" value="${escAttr(b.password || "")}" /></label>
          <span class="input-hint">Only if the Shelly asks for a login; basic and digest both work.</span>
        </div>
        <div class="modal-actions">
          <button class="btn btn-secondary" data-act="detect">${isVendor ? "Load switches" : "Detect vendor"}</button>
          <button class="btn btn-secondary" data-act="test-power">Test</button>
        </div>
        <label class="input-label">Find a switch
          <input class="input" data-role="target-filter" placeholder="Filter by name or entity id" />
        </label>
        <label class="input-label">Switch to control
          <select class="input" data-field="target">
            <option value="">${targets.length ? "Choose a switch" : "Press Load switches to list them"}</option>
            ${targetOptions}
          </select>
        </label>
        <span class="input-hint">Every Home Assistant switch is listed, including helpers and adaptive-lighting entries; type above to narrow it down.</span>
        <div class="notif-row option-row">
          <div class="notif-info">
            <span class="notif-label">Switch off after the print</span>
            <span class="notif-desc">Once the nozzle has cooled below the notification threshold, switch the plug off</span>
          </div>
          <label class="toggle-switch">
            <input type="checkbox" data-field="auto_off"${b.auto_off ? " checked" : ""} />
            <span class="toggle-slider"></span>
          </label>
        </div>
        <label class="input-label">Wait after cooling (minutes)<input class="input" type="number" min="1" max="240" data-field="auto_off_delay_min" value="${escAttr(b.auto_off_delay_min ?? 5)}" /></label>
      </div>
      <div class="custom-fields">
        <label class="input-label">Webhook URL<input class="input" data-field="url" placeholder="https://home.example/api/webhook/…" value="${escAttr(b.url || "")}" /></label>
        <div class="modal-actions">
          <button class="btn btn-secondary" data-act="detect">Detect vendor</button>
        </div>
        <span class="input-hint">If this address is a Home Assistant or a Shelly, Detect fills the form in for you.</span>
        <label class="input-label">API token (optional)<input class="input" type="password" data-field="token_custom" autocomplete="new-password" placeholder="Bearer token for an authenticated API" value="${escAttr(b.token || "")}" /></label>
        <span class="input-hint">Sent as an Authorization: Bearer header.</span>
        <label class="input-label">Method
          <select class="input" data-field="method">
            <option${b.method === "GET" ? "" : " selected"}>POST</option>
            <option${b.method === "GET" ? " selected" : ""}>GET</option>
          </select>
        </label>
        <label class="input-label">JSON body (POST only, optional)<textarea class="input" data-field="body" rows="3" placeholder='{"plug":"on"}'>${escHtml(b.body || "")}</textarea></label>
      </div>
      <label class="input-label">Placement
        <select class="input" data-field="placement">${_buttonPlacementOptions(placement, kind === "power")}</select>
        <span class="input-hint">A global button sits in the sidebar and fires without a printer; a printer button appears on that printer's card.</span>
      </label>
      <label class="input-label">Run only while the printer is idle
        <select class="input" data-field="when">
          <option value="any"${b.when === "idle" ? "" : " selected"}>Any time</option>
          <option value="idle"${b.when === "idle" ? " selected" : ""}${idleDisabled}>Only while idle</option>
        </select>
      </label>
      <div class="notif-row option-row">
        <div class="notif-info">
          <span class="notif-label">Ask before sending</span>
          <span class="notif-desc">Show a confirmation prompt when this button is pressed</span>
        </div>
        <label class="toggle-switch">
          <input type="checkbox" data-field="confirm"${b.confirm ? " checked" : ""} />
          <span class="toggle-slider"></span>
        </label>
      </div>
      <div class="modal-actions">
        ${convert}
        <button class="btn btn-primary" data-act="save">Save</button>
        ${b.id
          ? `<button class="btn btn-danger" data-act="delete">Delete</button>`
          : `<button class="btn btn-secondary" data-act="cancel-new">Cancel</button>`}
      </div>
    </div>`;
}

function _buttonRowHtml(b) {
  const key = b.id || "__new__";
  const open = !b.id || _openButtonEditors.has(key);
  const placement = _buttonPlacementName(b.placement);
  const isPower = b.kind === "power";
  return `
    <details class="notif-group notif-group-events webhook-button"${b.id ? ` data-button-id="${escAttr(b.id)}"` : ` data-new="1"`}${open ? " open" : ""}>
      <summary>
        <span class="notif-group-text"><strong>${escHtml(b.label || "New button")}</strong>
          <small>${isPower ? "power · " : ""}${escHtml(b.method || "POST")} · ${b.when === "idle" ? "idle only" : "any time"} · ${escHtml(placement)}</small></span>
        <span class="notif-group-pill">${isPower ? "power" : escHtml(placement)}</span>
        <svg class="notif-group-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M9 18l6-6-6-6"/></svg>
      </summary>
      <div class="notif-group-body">${_buttonEditorHtml(b)}</div>
    </details>`;
}

// A background refresh (tab focus alone re-fetches the button list) must not
// wipe what someone is typing. Every open editor's fields are carried across
// the re-render; collapsed rows take the fresh server data.
function _renderSettingsButtons() {
  const box = document.getElementById("settings-button-list");
  if (!box) return;
  const typed = {};
  box.querySelectorAll("details.webhook-button[open]").forEach(d => {
    const fields = {};
    d.querySelectorAll("[data-field]").forEach(el => {
      fields[el.dataset.field] = el.type === "checkbox" ? el.checked : el.value;
    });
    typed[d.dataset.buttonId || "__new__"] = fields;
  });
  const rows = [];
  if (_newButtonDraft) rows.push(_buttonRowHtml(_newButtonDraft));
  rows.push(...buttons.map(_buttonRowHtml));
  box.innerHTML = rows.length ? rows.join("") : `<p class="me-note">No buttons yet.</p>`;
  box.querySelectorAll("details.webhook-button").forEach(d => {
    const keep = typed[d.dataset.buttonId || "__new__"];
    if (!keep) return;
    d.querySelectorAll("[data-field]").forEach(el => {
      if (!(el.dataset.field in keep)) return;
      if (el.type === "checkbox") el.checked = keep[el.dataset.field];
      else el.value = keep[el.dataset.field];
    });
  });
  box.querySelectorAll("details.webhook-button").forEach(d => {
    const key = d.dataset.buttonId || "__new__";
    d.addEventListener("toggle", () => {
      d.open ? _openButtonEditors.add(key) : _openButtonEditors.delete(key);
    });
    const placement = d.querySelector('[data-field="placement"]');
    const kind = d.querySelector('[data-field="kind"]');
    const when = d.querySelector('[data-field="when"]');
    const method = d.querySelector('[data-field="method"]');
    const body = d.querySelector('[data-field="body"]');
    const vendorSel = d.querySelector('[data-field="vendor"]');
    const vendorToken = d.querySelector('.vendor-fields [data-field="token"]');
    const customToken = d.querySelector('.custom-fields [data-field="token_custom"]');
    const syncVendor = () => {
      const vendor = vendorSel.value;
      const isVendor = vendor !== "custom";
      const isShelly = vendor.startsWith("shelly");
      d.querySelector(".vendor-fields").style.display = isVendor ? "" : "none";
      d.querySelector(".custom-fields").style.display = isVendor ? "none" : "";
      d.querySelector(".shelly-auth").style.display = isShelly ? "" : "none";
      // A Shelly authenticates with a username/password, not a bearer token.
      d.querySelector(".vendor-token").style.display = isShelly ? "none" : "";
      // The button follows the vendor: "Detect vendor" only while the type is
      // still unknown, "Load switches" once one is chosen.
      d.querySelectorAll('[data-act="detect"]').forEach(btn => {
        btn.textContent = isVendor ? "Load switches" : "Detect vendor";
      });
    };
    vendorSel.addEventListener("change", () => {
      // The token field moved with the vendor; carry the value across so it
      // does not have to be retyped.
      if (vendorSel.value === "custom") {
        if (!customToken.value) customToken.value = vendorToken.value;
      } else if (!vendorToken.value) {
        vendorToken.value = customToken.value;
      }
      syncVendor();
    });
    syncVendor();
    d.querySelector('[data-role="target-filter"]').addEventListener("input", () => _fillTargets(d));
    const syncBody = () => { body.disabled = method.value === "GET"; };
    syncBody();
    method.addEventListener("change", syncBody);
    const syncIdle = () => {
      const idle = when.querySelector('option[value="idle"]');
      idle.disabled = placement.value === "";
      if (idle.disabled && when.value === "idle") when.value = "any";
    };
    const syncPlacement = () => {
      // A power button cannot be global: its whole point is the card toolbar.
      const selected = placement.value;
      placement.innerHTML = _buttonPlacementOptions(selected, kind.value === "power");
      placement.value = selected;
      if (kind.value === "power" && !placement.value && Object.keys(printers).length) {
        placement.value = Object.keys(printers)[0];
      }
      syncIdle();
    };
    syncPlacement();
    kind.addEventListener("change", syncPlacement);
    placement.addEventListener("change", syncIdle);
  });
}

function _rowField(row, field) {
  return row.querySelector(`[data-field="${field}"]`);
}

function _saveButtonRow(row) {
  const id = row.dataset.buttonId || null;
  const kind = _rowField(row, "kind").value;
  const placement = _rowField(row, "placement").value || null;
  const when = _rowField(row, "when").value;
  const vendor = _rowField(row, "vendor").value || "custom";
  const isVendor = vendor !== "custom";
  const method = _rowField(row, "method").value;
  const bodyText = method === "POST" ? _rowField(row, "body").value.trim() : "";
  if (kind === "power" && placement === null) {
    toast("A power button belongs to one printer; choose it under Placement.", true);
    return;
  }
  if (when === "idle" && placement === null) {
    toast("The idle guard needs a printer; a global button cannot use it.", true);
    return;
  }
  if (!isVendor && bodyText) {
    try {
      JSON.parse(bodyText);
    } catch {
      // The body is sent as application/json; invalid JSON makes the receiver
      // (e.g. Home Assistant's webhook trigger) error before the action runs.
      toast("The JSON body is not valid JSON.", true);
      return;
    }
  }
  if (isVendor && !_rowField(row, "target").value) {
    toast("Pick the switch this button should control.", true);
    return;
  }
  if (id) _openButtonEditors.add(id);
  // The draft row stays as-is until the server confirms: a rejected save
  // (bad URL, caps, unknown printer) must not throw the typed values away.
  send({
    action: "save_button", id: id || undefined,
    label: _rowField(row, "label").value,
    url: isVendor ? null : _rowField(row, "url").value.trim(),
    method: isVendor ? null : method,
    body: isVendor ? null : (bodyText || null),
    when,
    kind,
    confirm: _rowField(row, "confirm").checked,
    placement,
    vendor,
    base_url: isVendor ? _rowField(row, "base_url").value.trim() : null,
    target: isVendor ? _rowField(row, "target").value : null,
    username: isVendor ? (_rowField(row, "username").value.trim() || null) : null,
    password: isVendor ? (_rowField(row, "password").value || null) : null,
    token: (_rowField(row, isVendor ? "token" : "token_custom").value.trim() || null),
    auto_off: isVendor ? _rowField(row, "auto_off").checked : false,
    auto_off_delay_min: isVendor ? _rowField(row, "auto_off_delay_min").value : null,
  });
}

function _rowPowerFields(row) {
  return {
    vendor: _rowField(row, "vendor").value,
    base_url: _rowField(row, "base_url").value.trim(),
    target: _rowField(row, "target").value,
    token: _rowField(row, "token").value.trim() || null,
    username: _rowField(row, "username").value.trim() || null,
    password: _rowField(row, "password").value || null,
  };
}

function _origin(url) {
  try {
    const parsed = new URL(url);
    return `${parsed.protocol}//${parsed.host}`;
  } catch {
    return "";
  }
}

function _detectPowerVendor(row) {
  const f = _rowPowerFields(row);
  // Custom has no address field: the origin of its URL is what to probe.
  const address = f.vendor === "custom"
    ? _origin(_rowField(row, "url").value.trim())
    : f.base_url;
  if (!address) {
    toast("Enter the switch's address first.", true);
    return;
  }
  send({ action: "detect_power_vendor", base_url: address, token: f.token,
         username: f.username, password: f.password });
}

function _listPowerTargets(row) {
  const f = _rowPowerFields(row);
  if (!f.base_url) {
    toast("Enter the switch's address first.", true);
    return;
  }
  send({ action: "list_power_targets", vendor: f.vendor, base_url: f.base_url,
         token: f.token, username: f.username, password: f.password });
}

function _testPowerButton(row) {
  const f = _rowPowerFields(row);
  if (!f.base_url || !f.target) {
    toast("Pick a switch first.", true);
    return;
  }
  send({ action: "test_power_button", ...f });
}

// Answers to Detect / Test. The server runs these off the event loop, so the
// result arrives as its own message while the editor stays open.
function _onPowerVendor(msg) {
  if (msg.error) { toast(msg.error, true); return; }
  if (!msg.vendor) {
    toast("Nothing answered as Home Assistant or Shelly — pick the vendor yourself.", true);
    return;
  }
  const rows = document.querySelectorAll('#settings-button-list details.webhook-button[open]');
  let changed = false;
  rows.forEach(d => {
    const sel = d.querySelector('[data-field="vendor"]');
    if (sel.value !== msg.vendor) {
      sel.value = msg.vendor;
      sel.dispatchEvent(new Event("change"));
      changed = true;
    }
    // A custom button probed through its URL has no address yet; the vendor
    // form needs the one that answered.
    const address = d.querySelector('[data-field="base_url"]');
    if (msg.base_url && address && !address.value) address.value = msg.base_url;
    // Detecting is only useful with the switch list next to it.
    _listPowerTargets(d);
  });
  const name = _VENDOR_NAMES[msg.vendor] || msg.vendor;
  toast(changed ? `Detected ${name}` : `Connected to ${name}`);
}

function _fillTargets(row) {
  const query = row.querySelector('[data-role="target-filter"]').value.trim().toLowerCase();
  const select = row.querySelector('[data-field="target"]');
  const key = _powerTargetKey(row.querySelector('[data-field="vendor"]').value,
                              row.querySelector('[data-field="base_url"]').value);
  const all = _powerTargets[key] || [];
  const shown = query
    ? all.filter(t => t.name.toLowerCase().includes(query) || String(t.id).toLowerCase().includes(query))
    : all;
  const current = select.value;
  // A chosen switch must not vanish just because the filter hides it: keep it
  // pinned above the matches until the filter is cleared.
  const pinned = current && !shown.some(t => t.id === current)
    ? all.filter(t => t.id === current) : [];
  const options = pinned.concat(shown);
  const placeholder = shown.length ? "Choose a switch"
    : (all.length ? "No switch matches the filter" : "Press Load switches to list them");
  select.innerHTML = `<option value="">${placeholder}</option>`
    + options.map(t =>
      `<option value="${escAttr(t.id)}"${t.id === current ? " selected" : ""}>${escHtml(_targetLabel(t))}</option>`).join("");
}

function _onPowerTargets(msg) {
  if (msg.error) toast(msg.error, true);
  const targets = msg.targets || [];
  _powerTargets[_powerTargetKey(msg.vendor, msg.base_url)] = targets;
  // Fill every open editor pointing at this address. The row's own fields are
  // used, not the saved button's: the user may have picked a vendor or typed
  // an address without saving yet, and that is the row Detect ran for.
  document.querySelectorAll('#settings-button-list details.webhook-button[open]').forEach(d => {
    const key = _powerTargetKey(d.querySelector('[data-field="vendor"]').value,
                                d.querySelector('[data-field="base_url"]').value);
    if (key !== _powerTargetKey(msg.vendor, msg.base_url)) return;
    _fillTargets(d);
  });
}

function _onPowerTest(msg) {
  if (msg.error) { toast(msg.error, true); return; }
  toast(msg.state ? `The switch is ${msg.state}` : "The switch did not report a state");
}

// Called by app-core when the server confirms a save (including the first
// save of a draft row): the pending draft is dropped and the saved row opens.
function _onButtonSaved(button) {
  if (!button) return;
  _openButtonEditors.add(button.id);
  _newButtonDraft = null;
  _renderSettingsButtons();
}

function _openButtons() {
  _showSettingsPage(_settingsButtonsPage);
  _renderSettingsButtons();
}

document.getElementById("btn-settings-goto-buttons")?.addEventListener("click", _openButtons);
document.getElementById("btn-settings-back-buttons")?.addEventListener("click", () => _backToSettingsMenu());
document.getElementById("btn-settings-add-button")?.addEventListener("click", () => {
  _newButtonDraft = {
    label: "", url: "", method: "POST", body: null,
    when: "any", confirm: false, placement: null, token: null, vendor: "custom",
  };
  _renderSettingsButtons();
});
document.getElementById("settings-button-list")?.addEventListener("click", e => {
  const act = e.target.closest("[data-act]");
  if (!act) return;
  const row = act.closest("details.webhook-button");
  if (!row) return;
  if (act.dataset.act === "save") {
    _saveButtonRow(row);
  } else if (act.dataset.act === "detect") {
    _detectPowerVendor(row);
  } else if (act.dataset.act === "test-power") {
    _testPowerButton(row);
  } else if (act.dataset.act === "convert") {
    send({ action: "convert_button", button_id: row.dataset.buttonId });
  } else if (act.dataset.act === "delete") {
    if (confirm("Delete this button?")) send({ action: "delete_button", button_id: row.dataset.buttonId });
  } else {
    _newButtonDraft = null;
    _renderSettingsButtons();
  }
});
