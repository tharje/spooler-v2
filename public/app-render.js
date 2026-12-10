/* Spooler frontend: Printer cards and user actions. Plain scripts sharing one global scope; load order is in index.html. */
"use strict";

// Why a printer is unreachable, as printers/base.py classifies it. Short
// enough for the camera placeholder at 360 px; unknown codes stay quiet.
const OFFLINE_TEXT = {
  refused:   "connection refused",
  timeout:   "not answering",
  unreachable: "no route",
  auth:      "access code refused",
  silent:    "stopped reporting",
  error:     "connection error",
};

function offlineNotice(printer) {
  if (printer.connected) return "";
  const why = OFFLINE_TEXT[printer.offline_reason];
  return why ? `Printer offline — ${why}` : "Printer offline";
}

// ─── Rendering ─────────────────────────────────────────────────────────────────
function renderPrinter(printer) {
  const grid = document.getElementById("printer-grid");
  const cardId = `card-${printer.id}`;
  let card = document.getElementById(cardId);

  if (!card) {
    card = document.createElement("div");
    card.className = "printer-card";
    card.id = cardId;
    grid.appendChild(card);
  }

  const status   = getPrintStatus(printer);
  const sc       = statusClass(status);
  const progress = getProgress(printer);
  const filename = getFilename(printer);
  const printing = isActivelyPrinting(printer);
  const paused   = isPaused(printer);
  const connected = printer.connected;
  const stale     = isStale(printer);
  card.classList.toggle("card-stale", stale);

  // An offline printer's last temperatures are history, not a reading: show "--".
  const nozzle     = !connected ? 0 : printer.status?.TempOfNozzle    ?? printer.status?.NozzleTemp    ?? 0;
  const nozzleTgt  = !connected ? 0 : printer.status?.TempTargetNozzle?? printer.status?.NozzleTempTarget ?? 0;
  const bed        = !connected ? 0 : printer.status?.TempOfHotbed     ?? printer.status?.BedTemp       ?? 0;
  const bedTgt     = !connected ? 0 : printer.status?.TempTargetHotbed ?? printer.status?.BedTempTarget ?? 0;
  const chamber    = !connected ? 0 : printer.status?.TempOfBox        ?? printer.status?.ChamberTemp   ?? 0;
  const chamberTgt = !connected ? 0 : printer.status?.TempTargetBox    ?? 0;

  const curLayer   = printer.status?.PrintInfo?.CurrentLayer ?? 0;
  const totalLayer = printer.status?.PrintInfo?.TotalLayer   ?? 0;
  const layerLabel = totalLayer > 0 ? `Layer ${curLayer} / ${totalLayer}` : (curLayer > 0 ? `Layer ${curLayer}` : "");
  const elapsed   = printer.status?.PrintInfo?.PrintTime  ?? 0;
  const remaining = printer.status?.PrintInfo?.RemainTime ?? 0;
  const filamentMm = printer.filament_mm ?? 0;
  const filamentG  = printer.filament_g  ?? 0;
  // One decimal for both, so a whole gram reads "10.0" next to "49.9".
  const usedG      = Number(filamentG).toFixed(1);
  // An estimate, for a printer that reports no extrusion counter (the CC1 on 1.4.x): marked with a ~.
  const about      = printer.filament_estimated ? "~" : "";
  // The slicer's total for the file on the bed; 0 when Spooler never saw it.
  const plannedG   = Number(printer.filament_planned_g) || 0;
  // Pauses the slicer put in the file (a layer to drop an insert in). The
  // slicer's own time position (pct, from its M73 P lines) is what the
  // time-based progress bar needs; without it fall back to the layer share,
  // which is only right when every layer takes the same time.
  const gcodePauses = Array.isArray(printer.gcode_pauses) ? printer.gcode_pauses : [];
  const pauseTotal  = totalLayer || (Number(printer.gcode_layers) || 0);
  const pausePos    = p => Number.isFinite(p.pct) ? p.pct
    : (Number.isInteger(p.layer) && pauseTotal > 0 ? p.layer / pauseTotal * 100 : null);
  const pauseTicks  = gcodePauses
    .map(p => ({ p, pos: pausePos(p) }))
    .filter(x => x.pos != null && x.pos > 0 && x.pos < 100)
    .map(x => `<div class="progress-pause" style="left:${x.pos.toFixed(2)}%"
                    title="Pause at layer ${x.p.layer + 1}"></div>`)
    .join("");
  const timedPauses = gcodePauses.filter(p => Number.isFinite(p.pct));
  const usePct      = timedPauses.length > 0 && Number.isFinite(progress);
  const nextPause   = usePct
    ? timedPauses.filter(p => p.pct > progress).sort((a, b) => a.pct - b.pct)[0]
    : gcodePauses.filter(p => Number.isInteger(p.layer) && p.layer > curLayer)
                  .sort((a, b) => a.layer - b.layer)[0];
  const pauseEta    = nextPause && remaining > 0 && (usePct ? progress < 100 : pauseTotal > curLayer)
    ? (usePct
        ? Math.round(remaining * (nextPause.pct - progress) / (100 - progress))
        : Math.round(remaining * (nextPause.layer - curLayer) / (pauseTotal - curLayer)))
    : null;
  const lightOn    = getLightOn(printer);

  const cameraUrl = printer.connected && printer.camera_url && featureEnabled("camera")
                     && printer.camera_connected !== false
    ? `/api/camera/${encodeURIComponent(printer.id)}`
    : null;

  // Preserve the existing camera img element so its MJPEG stream connection
  // survives innerHTML replacement (every printer_update would kill it otherwise)
  const prevCameraImg = card.querySelector('.card-camera img');

  const stateLabel = STATE_LABEL[sc] || STATE_LABEL.unknown;
  const badgeText  = (sc === "error" && printer.state_reason?.code)
    ? `${status} (${printer.state_reason.code})`
    : (printer.phase && ["preparing", "error", "printing"].includes(sc) ? printer.phase : status);

  card.innerHTML = `
    <!-- Header -->
    <div class="card-header">
      <div class="status-dot ${sc}" role="img" aria-label="${escAttr(stateLabel)}" title="${escAttr(stateLabel)}"></div>
      <div class="card-header-info">
        <div class="card-title">${escHtml(printer.name)}</div>
        <div class="card-subtitle">${escHtml(printer.ip)}${printer.firmware_version ? ` · fw ${escHtml(printer.firmware_version)}` : ""}${firmwareBadgeHtml(printer)}${featureEnabled("service_log") ? serviceBadgeHtml(printer) : ""}</div>
      </div>
      <span class="status-badge ${sc}">${escHtml(badgeText)}</span>
      <button class="card-files-btn" onclick="openFileBrowser('${escAttr(printer.id)}')" title="Browse files">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>
        </svg>
      </button>
    </div>

    ${renderReasonBox(printer)}
    ${renderStandaloneFaultBox(printer)}
    ${stale ? `<div class="stale-notice">Last updated ${formatAgo(printer.last_seen)}</div>` : ""}

    <!-- Camera -->
    <div class="card-camera">
      <div class="camera-placeholder" style="display:flex">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1">
          <path d="M23 7l-7 5 7 5V7z"/>
          <rect x="1" y="5" width="15" height="14" rx="2" ry="2"/>
        </svg>
        <span>${!connected ? offlineNotice(printer) : printer.camera_connected === false ? "Camera not connected on printer" : "No camera feed"}</span>
      </div>
    </div>

    <!-- Progress (only when printing/paused) -->
    ${(printing || paused) ? `
    <div class="card-progress-wrap">
      <div class="progress-header">
        <span class="progress-filename" title="${escAttr(filename)}">${escHtml(filename || "Unknown file")}</span>
        <span class="progress-pct">${progress ?? 0}%</span>
      </div>
      <div class="progress-bar-bg">
        <div class="progress-bar-fill" style="width:${progress ?? 0}%"></div>
        ${pauseTicks}
      </div>
      <div class="progress-info">
        <span>Elapsed: ${formatTime(elapsed)}</span>
        ${layerLabel ? `<span class="progress-layer">${escHtml(layerLabel)}</span>` : ""}
        <span>Remaining: ${formatTime(remaining)}</span>
      </div>
      ${nextPause ? `<div class="progress-pause-note">Pause at layer ${nextPause.layer + 1}${
        pauseEta != null ? ` · ~${formatTime(pauseEta)}` : ""}${
        nextPause.z ? ` · z ${escHtml(nextPause.z)}` : ""}</div>` : ""}
      ${paused
        ? `<div class="finish-time">Paused — finish time updates when print resumes</div>`
        : (() => {
            const finishLabel = formatFinishAt(remaining);
            return finishLabel ? `<div class="finish-time">${escHtml(finishLabel)}</div>` : "";
          })()
      }
      ${filamentMm > 0 ? `
      <div class="filament-info">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="3"/>
        </svg>
        <span${printer.filament_estimated ? ' title="An estimate: this printer reports no extrusion counter, so it is the file\'s filament scaled to the layers printed"' : ""}>${about}${(filamentMm / 1000).toFixed(2)} m &nbsp;·&nbsp; ${plannedG > 0
          ? `${about}${usedG} / ${plannedG.toFixed(1)} g`
          : `~${usedG} g`}</span>
      </div>` : ""}
    </div>
    ` : ""}

    ${printing ? spaghettiRowHtml(printer) : ""}
    ${printing ? datasetRowHtml(printer) : ""}

    <!-- Spool (hidden when Spooler knows the printer's slots — tray linking
         handles assignment; no slots known keeps this one reel) -->
    ${!_canvasTrays(printer).length && !_fallbackCanvasSlots(printer) ? _singleSpoolHtml(printer) : ""}

    <!-- Canvas / multi-material trays (CC2 with canvas unit) -->
    ${_fallbackCanvasHtml(printer)}
    ${(() => {
      const ci = printer.status?.canvas_info;
      if (!ci || !ci.canvas_list?.length) return "";
      const activeTrayId = ci.active_tray_id ?? -1;
      const trays = _canvasTrays(printer);
      if (!trays.length) return "";
      const pid = printer.id;
      const trayHtml = trays.map(t => {
        const color      = t.filament_color || "#888888";
        const active     = t.tray_id === activeTrayId;
        const fullName   = [t.brand, t.filament_name].filter(Boolean).join(" ");
        const linked     = linkedSpoolView(printer, t.tray_id);
        const remaining  = linked && Number.isFinite(linked.remaining)
          ? ` · ${Math.round(linked.remaining)} g` : "";
        const label      = (t.filament_type || "?") + remaining;
        // Canvas auto-link asks which spool is in the slot: several match its
        // new record, or the linked one only differs in color.
        const ask        = (printer.tray_choices || {})[String(t.tray_id)] || [];
        // Filament is loaded but no spool is linked: a print isn't booked anywhere.
        const unlinked   = !ask.length && !linked && (t.status === 1 || t.status === 2) && featureEnabled("spoolman");
        const linkedChip = ask.length
          ? `<div class="canvas-tray-spool canvas-tray-warn-text">Which spool?</div>`
          : unlinked
          ? `<div class="canvas-tray-spool canvas-tray-warn-text">No spool linked</div>`
          : linked
          ? `<div class="canvas-tray-spool" title="${escAttr(linked.name)}">
               <span class="canvas-tray-spool-name"><span class="canvas-tray-spool-dot" style="background:${escAttr(linked.color)}"></span>${escHtml(linked.name)}</span>
             </div>`
          : `<div class="canvas-tray-spool canvas-tray-spool-empty">No spool</div>`;
        return `<div class="canvas-tray${active ? " canvas-tray-active" : ""}${ask.length || unlinked ? " canvas-tray-warn" : ""}"
                     title="${escAttr(ask.length ? `Which spool is in slot ${t.tray_id + 1}? Pick it`
                       : unlinked ? `Slot ${t.tray_id + 1} is loaded, but no spool is linked: its filament isn't tracked`
                       : fullName || label)}"
                     onclick="openTrayPicker('${escAttr(pid)}', ${t.tray_id})">
          ${spoolGauge(color, linked?.pct, t.tray_id + 1)}
          <div class="canvas-tray-label">${escHtml(label)}</div>
          ${linkedChip}
        </div>`;
      }).join("");
      return `<div class="card-canvas">
        <div class="canvas-header">Canvas <span class="canvas-tray-count">${trays.length} slots</span></div>
        <div class="canvas-trays">${trayHtml}</div>
      </div>`;
    })()}

    <!-- Temperatures -->
    <div class="card-temps">
      <div class="temp-block">
        <div class="temp-label">Nozzle</div>
        <div class="temp-value ${tempColor(nozzle)}">${nozzle ? nozzle.toFixed(0) : "--"}<span style="font-size:12px;font-weight:400">°C</span></div>
        <div class="temp-target">Target: ${nozzleTgt ? nozzleTgt.toFixed(0) + "°C" : "--"}</div>
      </div>
      <div class="temp-block">
        <div class="temp-label">Bed</div>
        <div class="temp-value ${tempColor(bed)}">${bed ? bed.toFixed(0) : "--"}<span style="font-size:12px;font-weight:400">°C</span></div>
        <div class="temp-target">Target: ${bedTgt ? bedTgt.toFixed(0) + "°C" : "--"}</div>
      </div>
      <div class="temp-block">
        <div class="temp-label">Chamber</div>
        <div class="temp-value ${tempColor(chamber)}">${chamber ? chamber.toFixed(0) : "--"}<span style="font-size:12px;font-weight:400">°C</span></div>
        <div class="temp-target">Target: ${chamberTgt ? chamberTgt.toFixed(0) + "°C" : "--"}</div>
      </div>
    </div>

    <!-- Controls -->
    <div class="card-controls">
      ${printing ? `
        <button class="btn btn-secondary btn-sm" onclick="printerAction('${escAttr(printer.id)}','pause')">
          <svg viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/></svg>
          Pause
        </button>
        <button class="btn btn-danger btn-sm" onclick="confirmStop('${escAttr(printer.id)}')">
          <svg viewBox="0 0 24 24" fill="currentColor"><rect x="4" y="4" width="16" height="16" rx="2"/></svg>
          Stop
        </button>
      ` : ""}
      ${paused ? `
        <button class="btn btn-primary btn-sm" onclick="printerAction('${escAttr(printer.id)}','resume')">
          <svg viewBox="0 0 24 24" fill="currentColor"><polygon points="5,3 19,12 5,21"/></svg>
          Resume
        </button>
        <button class="btn btn-danger btn-sm" onclick="confirmStop('${escAttr(printer.id)}')">
          <svg viewBox="0 0 24 24" fill="currentColor"><rect x="4" y="4" width="16" height="16" rx="2"/></svg>
          Stop
        </button>
      ` : ""}
      ${printerPowerButtonHtml(printer)}
      <div class="controls-spacer"></div>
      <button class="btn btn-sm btn-secondary${lightOn ? " btn-light-on" : ""}"
              onclick="printerAction('${escAttr(printer.id)}','${lightOn ? "light_off" : "light_on"}')"
              title="${lightOn ? "Light on" : "Light off"}"
              aria-label="${lightOn ? "Light on" : "Light off"}"
              aria-pressed="${lightOn}"
              ${!connected ? "disabled" : ""}>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="12" cy="12" r="5"/>
          <path d="M12 1v2M12 21v2M4.22 4.22l1.42 1.42M18.36 18.36l1.42 1.42M1 12h2M21 12h2M4.22 19.78l1.42-1.42M18.36 5.64l1.42-1.42"/>
        </svg>
      </button>
      ${controlButtonHtml(printer)}
      ${(printing || paused) ? (() => {
        const sf = printer.printer_type === "cc2"
          ? (printer.status?.SpeedFactor ?? 100)
          : (printer.status?.PrintInfo?.PrintSpeedPct ?? 100);
        const sid = `speed-val-${printer.id}`;
        if (printer.printer_type === "cc2") {
          // CC2 only knows four speed modes (method 1031)
          const modes = [[50, "Silent"], [100, "Normal"], [130, "Sport"], [160, "Ludicrous"]];
          return `<div class="card-speed">
            <span class="speed-label">Speed: ${sf}%</span>
            <div class="speed-modes">${modes.map(([pct, label]) =>
              `<button class="btn btn-sm ${Math.round(sf) === pct ? "btn-primary" : "btn-secondary"}"
                       onclick="setSpeed('${escAttr(printer.id)}',${pct})">${label}</button>`).join("")}</div>
          </div>`;
        }
        return `<div class="card-speed">
          <span class="speed-label">Speed: <span id="${escAttr(sid)}">${sf}%</span></span>
          <input type="range" class="speed-slider" min="10" max="200" step="5" value="${sf}"
                 oninput="document.getElementById('${escAttr(sid)}').textContent=this.value+'%'"
                 onchange="setSpeed('${escAttr(printer.id)}',+this.value)">
        </div>`;
      })() : ""}
    </div>
    ${printerButtonsHtml(printer)}
  `;

  const cameraDiv = card.querySelector('.card-camera');
  const placeholder = cameraDiv.querySelector('.camera-placeholder');
  if (cameraUrl) {
    if (prevCameraImg) {
      // Re-attach preserved stream; clear src first if printer just came back online
      // to force reconnect (avoids stale broken stream from a prior disconnect)
      if (!prevCameraImg._connected && connected) {
        prevCameraImg.src = cameraUrl;
      }
      prevCameraImg._connected = connected;
      prevCameraImg._baseUrl = cameraUrl;
      cameraDiv.insertBefore(prevCameraImg, cameraDiv.firstChild);
      placeholder.style.display = 'none';
      prevCameraImg.style.display = '';
    } else {
      const img = document.createElement('img');
      img.src = cameraUrl;
      img.alt = 'Camera feed';
      img._connected = connected;
      img._baseUrl = cameraUrl;
      // Chrome/Chromium does not reliably re-fire "load" for each part of a
      // multipart/x-mixed-replace MJPEG stream (only Firefox does), so load
      // timing can't be used as a per-frame staleness signal across browsers
      // -- it caused "Camera image not updated" to fire constantly on Chrome
      // even while the stream was actively working. The "error" event still
      // fires correctly when the stream genuinely drops, so that's all we
      // rely on here.
      img.addEventListener('load',  () => { placeholder.style.display = 'none'; });
      img.addEventListener('error', () => {
        img.style.display = 'none'; placeholder.style.display = 'flex';
        const label = placeholder.querySelector('span');
        // The CC2's camera service can stop until the printer is power cycled.
        if (label && label.textContent === 'No camera feed') {
          label.textContent = "No camera feed. If it stays dark, the printer's camera service may have stopped: power cycle the printer.";
        }
      });
      cameraDiv.insertBefore(img, cameraDiv.firstChild);
    }
  }

  // Only CC2 currently reports LightStatus -- printers that never report it
  // (CC1) must not show this, since getLightOn() falling back to "off" for
  // them would make the overlay permanently cover a working camera feed.
  const lightKnown = printer.status?.LightStatus != null;
  let lightOverlay = cameraDiv.querySelector('.camera-light-overlay');
  if (cameraUrl && connected && lightKnown && !lightOn) {
    if (!lightOverlay) {
      lightOverlay = document.createElement('div');
      lightOverlay.className = 'camera-light-overlay';
      lightOverlay.innerHTML = `
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="12" cy="12" r="5"/>
          <path d="M12 1v2M12 21v2M4.22 4.22l1.42 1.42M18.36 18.36l1.42 1.42M1 12h2M21 12h2M4.22 19.78l1.42-1.42M18.36 5.64l1.42-1.42"/>
        </svg>
        <span>Light off</span>
      `;
      lightOverlay.addEventListener('click', () => printerAction(printer.id, 'light_on'));
      cameraDiv.appendChild(lightOverlay);
    }
  } else if (lightOverlay) {
    lightOverlay.remove();
  }
}

// ─── Webhook buttons on the printer card ─────────────────────────────────────
// Plain buttons in the card's control row: they must line up with Pause/Stop
// and the light/advanced controls, not sit in a padded row of their own.
const _POWER_ICON = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 2v10"/><path d="M18.4 6.6a9 9 0 1 1-12.8 0"/></svg>`;

// The dedicated power button: icon-only, next to Stop (or alone while idle).
// It stays clickable while the printer is offline — powering it on is the use.
function printerPowerButtonHtml(printer) {
  if (!featureEnabled("webhook_buttons")) return "";
  const b = buttons.find(x => x.kind === "power" && x.placement === printer.id);
  if (!b) return "";
  const label = b.label || "Power";
  const state = buttonStates[b.id] || "unknown";
  const pending = autoOffStates[b.id] || "";
  const hint = state === "on" ? "on" : state === "off" ? "off" : "state unknown";
  const pendingHint = pending === "armed" ? "will switch off once the nozzle has cooled"
    : pending === "cooling" ? "switching off after the cooldown"
    : pending === "switching_off" ? "switching off now" : "";
  const pressed = state === "on" ? "true" : state === "off" ? "false" : "mixed";
  return `<button class="btn btn-sm btn-secondary card-power-btn power-${state}${pending ? " auto-off-pending" : ""}"
            onclick="runButton('${escAttr(b.id)}','${escAttr(printer.id)}')"
            title="${escAttr(label)} — ${hint}${pendingHint ? " · " + pendingHint : ""}" aria-label="${escAttr(label)}"
            aria-pressed="${pressed}">${_POWER_ICON}${pending ? '<span class="auto-off-badge" aria-hidden="true">⏱</span>' : ""}</button>`;
}

function printerButtonsHtml(printer) {
  if (!featureEnabled("webhook_buttons")) return "";
  const list = buttons.filter(b => (b.kind || "webhook") !== "power" && buttonAppliesTo(b, printer.id));
  if (!list.length) return "";
  // Their own row: mixed into the control row they pushed Pause/Stop aside
  // while printing (the speed selector makes that row tall).
  return `<div class="card-buttons">${list.map(b =>
    `<button class="btn btn-sm btn-secondary" onclick="runButton('${escAttr(b.id)}','${escAttr(printer.id)}')"
             title="${b.confirm ? "Asks for confirmation" : ""}">${escHtml(b.label)}</button>`).join("")}</div>`;
}

function syncEmptyState() {
  const empty = document.getElementById("empty-state");
  const grid  = document.getElementById("printer-grid");
  const has   = Object.keys(printers).length > 0;
  empty.style.display = has ? "none" : "";
  grid.style.display  = has ? ""     : "none";
}

// ─── User actions ──────────────────────────────────────────────────────────────
const _lightPending = {}; // printerId → { on: bool, until: ms timestamp }

function getLightOn(printer) {
  const p = _lightPending[printer.id];
  if (p && Date.now() < p.until) return p.on;
  return !!printer.status?.LightStatus?.SecondLight;
}

function printerAction(id, action) {
  if (action === "light_on" || action === "light_off") {
    _lightPending[id] = { on: action === "light_on", until: Date.now() + 3000 };
    if (printers[id]) renderPrinter(printers[id]);
  }
  send({ action, printer_id: id });
}

function setSpeed(id, speed) {
  send({ action: "set_speed", printer_id: id, speed });
}

function confirmStop(id) {
  if (confirm("Stop the current print? This cannot be undone.")) {
    send({ action: "stop", printer_id: id });
  }
}

function removePrinter(id) {
  if (confirm("Remove this printer?")) {
    send({ action: "remove_printer", printer_id: id });
  }
}

function openPrinterSettings(id) {
  const p = printers[id];
  if (!p) return;
  _editingPrinterId = id;

  document.getElementById("input-name").value = p.name || "";
  document.getElementById("input-ip").value = p.ip || "";
  inputType.value = p.printer_type || "cc1";
  inputType.style.display = "none";
  document.getElementById("input-type-readonly").style.display = "";
  const typeLabels = {
    cc1:       "CC1 – Centauri Carbon 1 (WebSocket/SDCP)",
    cc2:       "CC2 – Centauri Carbon 2 (MQTT)",
    prusa:     "Prusa – PrusaLink HTTP API",
    moonraker: "Klipper – Moonraker HTTP API",
  };
  document.getElementById("input-type-readonly").textContent = typeLabels[p.printer_type] || typeLabels.cc1;
  const needsKey = p.printer_type === "cc2" || p.printer_type === "prusa" || p.printer_type === "moonraker";
  const keyLabel = p.printer_type === "cc2" ? "MQTT Password" : "API Key";
  const keyHint  = p.printer_type === "moonraker"
    ? "API key (optional)"
    : p.printer_type === "prusa" ? "API key from PrusaLink settings" : "12345";
  inputAccessCode.value = "";
  inputAccessCode.placeholder = p.has_access_code ? "Leave blank to keep current" : keyHint;
  document.getElementById("label-access-code-text").textContent = keyLabel;
  labelAccessCode.style.display = needsKey ? "flex" : "none";

  document.getElementById("printer-panel-title").textContent = p.name || "Edit Printer";
  document.getElementById("printer-discover-section").style.display = "none";
  document.getElementById("printer-panel-divider").style.display = "none";
  document.getElementById("printer-form-label").textContent = "Printer details";
  document.getElementById("btn-modal-confirm").innerHTML = "Save Changes";
  document.getElementById("btn-remove-printer").style.display = "";

  openPrinters();
  document.getElementById("input-name").focus();
}



// A printer without a Canvas has one spool: the one Spoolman has at the
// printer. Drawn as a Canvas slot is, the same reel and labels, so every
// printer card shows its filament the same way.
function _singleSpoolHtml(printer) {
  const s = spools.find(sp => printerByLocation(spoolAssignedTo(sp))?.id === printer.id);
  const pid = escAttr(printer.id);
  if (!s) {
    return `<div class="card-canvas">
      <div class="canvas-header">Spool</div>
      <div class="canvas-trays">
        <div class="canvas-tray canvas-tray-single canvas-tray-unlinked" title="Assign a spool"
             onclick="openSpoolPicker('${pid}')">
          ${spoolGauge("var(--border)", undefined)}
          <div class="canvas-tray-single-info">
            <div class="canvas-tray-spool canvas-tray-spool-empty">No spool assigned</div>
            <div class="canvas-tray-label">Click to assign one</div>
          </div>
        </div>
      </div>
    </div>`;
  }
  const pct = spoolPct(s);
  const remaining = spoolRemaining(s);
  const total = spoolTotal(s);
  const isEmpty = remaining === 0;
  const isLow = !isEmpty && total > 0 && pct < 10;
  const tag = isEmpty ? ' <span class="spool-tag empty">Empty</span>'
            : isLow ? ' <span class="spool-tag low">Low</span>' : "";
  const material = s.filament?.material || "?";
  return `<div class="card-canvas">
    <div class="canvas-header">Spool <span class="canvas-tray-count">${Math.round(pct)}% left</span></div>
    <div class="canvas-trays">
      <div class="canvas-tray canvas-tray-single${isEmpty ? " spool-empty" : isLow ? " spool-low" : ""}"
           title="${escAttr(spoolName(s))} · click to change spool"
           onclick="openSpoolPicker('${pid}')">
        ${spoolGauge(spoolColorHex(s), pct)}
        <div class="canvas-tray-single-info">
          <div class="canvas-tray-spool">
            <span class="canvas-tray-spool-name"><span class="canvas-tray-spool-dot" style="background:${escAttr(spoolColorHex(s))}"></span>${escHtml(spoolName(s))}${tag}</span>
          </div>
          <div class="canvas-tray-label">${escHtml(material)} · ${Math.round(remaining)} g / ${Math.round(total)} g</div>
        </div>
      </div>
    </div>
  </div>`;
}

// Every tray across the printer's Canvas units. Empty for a single-material
// printer, and also while a Canvas has not reported its trays yet.
function _canvasTrays(printer) {
  const list = printer.status?.canvas_info?.canvas_list;
  if (!Array.isArray(list)) return [];
  return list.flatMap(c => (c && Array.isArray(c.tray_list)) ? c.tray_list : []);
}

// Spooler knows a printer's slots from the Canvas report (rendered above) or
// from its tray links, which survive while the printer is offline or its
// Canvas is not reporting. With only links known, show every slot — empty
// ones included — instead of the single-spool row, which can show at most one.
// Returns the number of slots to show, or 0 when there is nothing to show.
function _fallbackCanvasSlots(printer) {
  // Reported Canvas trays are rendered by the Canvas block above.
  if (_canvasTrays(printer).length) return 0;
  const linked = Object.keys(trayMap[printer.id] || {}).map(Number).filter(n => Number.isInteger(n) && n >= 0);
  if (!linked.length) return 0;
  return Math.max(4, Math.max(...linked) + 1);         // a Canvas unit has four slots
}

function _fallbackCanvasHtml(printer) {
  const count = _fallbackCanvasSlots(printer);
  if (!count) return "";
  const pid = printer.id;
  // The Canvas may report which tray is feeding without reporting its trays
  // (canvas_list). Keep the active tray outlined in that case too.
  const activeTrayId = printer.status?.canvas_info?.active_tray_id ?? -1;
  const slots = Array.from({ length: count }, (_, trayId) => {
    const linked = linkedSpoolView(printer, trayId);
    const active = trayId === activeTrayId;
    const chip = linked
      ? `<div class="canvas-tray-spool" title="${escAttr(linked.name)}">
           <span class="canvas-tray-spool-name"><span class="canvas-tray-spool-dot" style="background:${escAttr(linked.color)}"></span>${escHtml(linked.name)}</span>
         </div>`
      : `<div class="canvas-tray-spool canvas-tray-spool-empty">No spool</div>`;
    const dot = linked ? linked.color : "var(--border)";
    const remaining = linked && Number.isFinite(linked.remaining)
      ? ` · ${Math.round(linked.remaining)} g` : "";
    const label = (linked?.material || "–") + remaining;
    return `<div class="canvas-tray canvas-tray-offline${active ? " canvas-tray-active" : ""}${linked ? "" : " canvas-tray-unlinked"}" onclick="openTrayPicker('${escAttr(pid)}', ${trayId})">
      ${spoolGauge(dot, linked?.pct, trayId + 1)}
      <div class="canvas-tray-label">${escHtml(label)}</div>
      ${chip}
    </div>`;
  }).join("");
  const note = printer.connected ? "linked spools · no tray data" : "linked spools · printer not reporting";
  return `<div class="card-canvas${printer.connected ? "" : " canvas-offline"}">
    <div class="canvas-header">Canvas <span class="canvas-tray-count">${note}</span></div>
    <div class="canvas-trays">${slots}</div>
  </div>`;
}
