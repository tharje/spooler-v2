// T20: print queue. A flat list of jobs with requirements; a free, matching
// printer gets a job "assigned" to it, and the queue panel is where you
// confirm the plate is clear and send it -- nothing is ever sent by itself.
"use strict";
const queuePanel = document.getElementById("panel-queue");
const btnQueue    = document.getElementById("btn-queue");
let _queueJobs = [];
let _queueUploading = false;
// The note and project being written, kept here so a re-render (a print ending) doesn't lose them.
let _noteEdit = null;   // { id, text, project, reference }
// Whether "Add to queue" is folded out, kept across re-renders.
let _queueFormOpen = true;
// Show only this project's jobs (null: all of them).
let _queueProject = null;

async function _queueCall(method, path, body) {
  const r = await fetch(path, {
    method, headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || "Something went wrong");
  return d;
}

async function loadQueue() {
  try {
    const d = await _queueCall("GET", "/api/queue");
    _queueJobs = d.jobs || [];
    _setQueueBadge();
    if (queuePanel.classList.contains("open")) renderQueue();
  } catch (_) { /* server may not be ready, or the feature is off */ }
}

function _setQueueBadge() {
  const ready = _queueJobs.filter(j => j.status === "assigned").length;
  const b = document.getElementById("queue-badge");
  b.hidden = !ready;
  b.textContent = ready || "";
}

const _STATUS_LABEL = {
  queued: "In queue", assigned: "Ready", printing: "Printing", done: "Done", error: "Error",
  stopped: "Stopped", cancelled: "Cancelled",
};
const _FINISHED = ["done", "error", "stopped", "cancelled"];

// When each job still in the queue should be done, if the printers work through
// it in order with no time between prints (clearing the plate isn't counted).
// A printer busy now is free when its print is; a job that could go to several
// printers goes to the one free first. Offline printers take nothing.
// Returns { jobs: {id: {printer, end}}, printers: {id: {count, secs, end, unsure}} },
// times in ms; a job with no print time in its file has no end, and every job
// after it on that printer is marked unsure.
function queueSchedule(jobs, printers, now) {
  const free = {}, out = { jobs: {}, printers: {} };
  for (const p of Object.values(printers)) {
    if (p.connected === false || p.state === "offline") continue;
    const busy = ["preparing", "printing", "pausing", "paused", "stopping"].includes(p.state);
    const left = busy ? (p.time_remaining || p.status?.PrintInfo?.RemainTime || 0) : 0;
    free[p.id] = now + left * 1000;
    out.printers[p.id] = { count: 0, secs: 0, end: free[p.id], unsure: false };
  }
  for (const j of jobs) {
    if (j.status === "printing" && free[j.assigned_printer_id] != null) {
      out.jobs[j.id] = { printer: j.assigned_printer_id, end: free[j.assigned_printer_id] };
    }
  }
  for (const j of jobs) {
    if (j.status !== "queued" && j.status !== "assigned") continue;
    const ids = j.status === "assigned" ? [j.assigned_printer_id]
      : Object.keys(free).filter(id => (!j.printer_id || id === j.printer_id)
          && (!j.printer_type || (printers[id] || {}).printer_type === j.printer_type));
    const usable = ids.filter(id => free[id] != null);
    if (!usable.length) continue;
    const pid = usable.reduce((a, b) => (free[b] < free[a] ? b : a));
    const secs = (j.print_info?.print_time || 0) * (j.quantity || 1);
    const sum = out.printers[pid];
    sum.count += 1;
    if (!secs) sum.unsure = true;
    sum.secs += secs;
    free[pid] += secs * 1000;
    sum.end = free[pid];
    out.jobs[j.id] = { printer: pid, end: sum.unsure ? null : free[pid] };
  }
  return out;
}

// "Done ~14:30", "Done tomorrow 02:10" for a time in ms.
function _doneAt(ms) { return formatFinishAt(Math.max(60, (ms - Date.now()) / 1000)); }

// One line per printer with something to do: "CC1 · 3 jobs · 3h 59m · Done ~15:10".
function _queueTimesHtml(plan) {
  const rows = Object.entries(plan.printers).filter(([, s]) => s.count);
  if (!rows.length) return "";
  return `<div class="queue-times">${rows.map(([id, s]) => `<div class="queue-times-row">
      <span class="queue-times-name">${escHtml(_printerName(id))}</span>
      <span>${s.count} job${s.count === 1 ? "" : "s"} · ${escHtml(formatTime(s.secs))}${s.unsure ? " +?" : ""}</span>
      <span class="queue-times-end">${escHtml(_doneAt(s.end) || "")}${s.unsure ? " or later" : ""}</span></div>`).join("")}</div>`;
}

function _printerName(id) { return (printers[id] || {}).name || id; }

function _jobRequirementsText(j) {
  const bits = [];
  if (j.printer_id) bits.push(_printerName(j.printer_id));
  else if (j.printer_type) bits.push(j.printer_type.toUpperCase());
  if (j.material) bits.push(j.material);
  if (j.colour) bits.push(j.colour);
  if (j.quantity > 1) bits.push(`×${j.quantity}`);
  return bits.join(" · ") || "Any printer";
}

// Who put the job in the queue, and when ("Added by anna · 16.11.2026, 20:23").
// The owner is empty when login is off.
function _jobAddedText(j) {
  const d = new Date(j.added_at);
  const when = isNaN(d) ? "" : d.toLocaleString([], { dateStyle: "short", timeStyle: "short" });
  if (j.owner) return when ? `Added by ${j.owner} · ${when}` : `Added by ${j.owner}`;
  return when ? `Added ${when}` : "";
}

// What the slicer wrote into the file: "55m · 27.0 g · 9.02 m · PETG · 200 layers · 0.20 mm".
function _jobInfoText(j) {
  const pi = j.print_info || {};
  const bits = [];
  if (pi.print_time) {
    const h = Math.floor(pi.print_time / 3600), m = Math.round((pi.print_time % 3600) / 60);
    bits.push(h ? `${h}h ${String(m).padStart(2, "0")}m` : `${m}m`);
  }
  if (pi.filament_g != null) bits.push(`${Number(pi.filament_g).toFixed(1)} g`);
  if (pi.filament_m != null) bits.push(`${Number(pi.filament_m).toFixed(2)} m`);
  const types = [...new Set(_usedTools(j).map(t => t.name).filter(Boolean))];
  if (types.length) bits.push(types.join(" + "));
  if (pi.layers) bits.push(`${pi.layers} layers`);
  if (pi.layer_height) bits.push(`${Number(pi.layer_height).toFixed(2)} mm`);
  return bits.join(" · ");
}

// The filaments the slice uses: a project's filament with 0 g isn't printed.
function _usedTools(j) {
  return (j.print_info?.color_map || []).filter(t => t.g == null || t.g > 0);
}

// A multicolour print: one square per filament with its type and grams.
function _jobColoursHtml(j) {
  const tools = _usedTools(j);
  if (tools.length < 2) return "";
  return `<div class="queue-job-tools">${tools.map(t => `<span class="queue-job-tool">
      <span class="queue-job-swatch" style="background:${escAttr(t.color || "transparent")}"></span>${
      escHtml([t.name, t.g != null ? `${Number(t.g).toFixed(1)} g` : ""].filter(Boolean).join(" "))}</span>`).join("")}</div>`;
}

// The slicer's preview picture, or an empty square when the file has none
// (or the job is a file on the printer's own storage). A single filament's
// colour shows as a dot on it; several get their own line (_jobColoursHtml).
// The picture taken when a queued print ended, from its history entry, if one was kept.
function _jobEndPicture(j) {
  if (!j.history_id || !featureEnabled("print_snapshot")) return null;
  const e = (typeof history !== "undefined" ? history : []).find(x => x.id === j.history_id);
  return e && e.snapshot ? j.history_id : null;
}

function _jobThumbHtml(j) {
  const shot = _jobEndPicture(j);
  if (shot) {
    return `<button class="queue-job-thumb queue-job-shot" data-snapshot="${escAttr(shot)}"
      title="Picture taken when the print ended" aria-label="Picture taken when the print ended">
      <img src="/api/snapshot/${encodeURIComponent(shot)}" alt="" loading="lazy"></button>`;
  }
  const tools = _usedTools(j);
  const swatches = tools.length === 1 && tools[0].color
    ? `<span class="queue-job-colours"><span class="queue-job-colour"
        style="background:${escAttr(tools[0].color)}"></span></span>` : "";
  const img = j.thumbnail
    ? `<img src="/api/queue/${encodeURIComponent(j.id)}/thumbnail" alt="" loading="lazy">` : "";
  return `<div class="queue-job-thumb${j.thumbnail ? "" : " queue-job-thumb-empty"}">${img}${swatches}</div>`;
}

// The job's own note may be written by whoever may cancel it, or manage the
// queue (the server checks the same). With login off everybody may.
function _canWriteNote(j) {
  const perms = window.SPOOLER_PERMS || [];
  if (!window.SPOOLER_USER) return true;
  return perms.includes("queue.manage") || perms.includes("job.cancel_any")
    || (perms.includes("job.cancel_own") && j.owner === window.SPOOLER_USER);
}

// The projects in use, most used first, for the filter and the suggestions.
function _queueProjects() {
  const count = {};
  _queueJobs.forEach(j => { if (j.project) count[j.project] = (count[j.project] || 0) + 1; });
  return Object.keys(count).sort((a, b) => count[b] - count[a] || a.localeCompare(b));
}

// A project's colour, the same every time for the same name.
function _projectColour(name) {
  let h = 0;
  for (const ch of name.toLowerCase()) h = (h * 31 + ch.codePointAt(0)) % 360;
  return `hsl(${h} 65% 55%)`;
}

function _projectChipHtml(name, extra = "") {
  return `<button class="queue-project${extra}" data-project-filter="${escAttr(name)}"
    style="--proj:${_projectColour(name)}" title="Show only ${escAttr(name)}">${escHtml(name)}</button>`;
}

function _projectFilterHtml() {
  const names = _queueProjects();
  if (!names.length) return "";
  return `<div class="queue-project-filter">
    <button class="queue-project queue-project-all${_queueProject ? "" : " is-on"}" data-project-filter="">All</button>
    ${names.map(n => _projectChipHtml(n, _queueProject === n ? " is-on" : "")).join("")}</div>`;
}

function _jobNoteHtml(j) {
  if (_noteEdit && _noteEdit.id === j.id) {
    return `<div class="queue-note-edit">
      <div class="queue-edit-row">
        <input class="queue-project-input" type="text" maxlength="40" list="queue-project-list"
          placeholder="Project, e.g. Calibration" value="${escAttr(_noteEdit.project)}" />
        <input class="queue-reference-input" type="text" maxlength="40"
          placeholder="Reference no." value="${escAttr(_noteEdit.reference)}" />
      </div>
      <textarea class="queue-note-input" maxlength="500" rows="3"
        placeholder="e.g. Support in the tunnel; start after the flow test">${escHtml(_noteEdit.text)}</textarea>
      <div class="queue-note-buttons">
        <button class="btn btn-primary btn-sm" data-note-save="${escAttr(j.id)}">Save</button>
        <button class="btn btn-secondary btn-sm" data-note-cancel="1">Cancel</button>
      </div></div>`;
  }
  return j.note ? `<div class="queue-job-note">${escHtml(j.note)}</div>` : "";
}

// The schedule renderQueue() worked out, for the job cards.
let _queuePlan = { jobs: {}, printers: {} };

function _jobEtaHtml(j) {
  const at = _queuePlan.jobs[j.id];
  if (!at || !at.end) return "";
  const where = j.status === "queued" && !j.printer_id ? ` on ${_printerName(at.printer)}` : "";
  return `<div class="queue-job-eta">${escHtml(_doneAt(at.end) + where)}</div>`;
}

// All text interpolated below is escaped with escHtml/escAttr (same helpers
// used by app-service.js and app-stats.js for the same kind of user-entered
// strings: filenames, free-text requirement fields).
// place/count: where a job is in the list of those still in the queue (0-based)
// and how many there are, for the move buttons; left out for finished jobs.
function _jobHtml(j, place, count) {
  const canMove = count > 1 && (window.SPOOLER_PERMS || []).includes("queue.manage");
  const canCancel = j.status === "queued" || j.status === "assigned";
  const canRemove = _FINISHED.includes(j.status);
  const info = _jobInfoText(j);
  return `<div class="queue-job" data-job="${escAttr(j.id)}">
    ${_jobThumbHtml(j)}
    <div class="queue-job-main">
      ${j.project ? _projectChipHtml(j.project) : ""}
      <div class="queue-job-name">${escHtml(j.filename)}${j.reference
        ? ` <span class="ref-badge" title="Reference number">#${escHtml(j.reference)}</span>` : ""}</div>
      ${info ? `<div class="queue-job-info">${escHtml(info)}</div>` : ""}
      ${_jobColoursHtml(j)}
      <div class="queue-job-reqs">${escHtml(j.status === "printing"
        ? `On ${_printerName(j.assigned_printer_id)}` : _jobRequirementsText(j))}</div>
      ${_jobEtaHtml(j)}
      ${_jobAddedText(j) ? `<div class="queue-job-added">${escHtml(_jobAddedText(j))}</div>` : ""}
      ${j.error ? `<div class="queue-job-error">${escHtml(j.error)}</div>` : ""}
      ${j.filament_warning ? `<div class="queue-job-warn">⚠ ${escHtml(j.filament_warning)}</div>` : ""}
      ${_jobNoteHtml(j)}
    </div>
    <div class="queue-job-status queue-status-${j.status}">${_STATUS_LABEL[j.status] || j.status}</div>
    <div class="queue-job-actions">
      ${canMove ? `<button class="btn btn-secondary btn-sm" data-move="up" data-job-id="${escAttr(j.id)}"
          title="Move up" aria-label="Move up"${place === 0 ? " disabled" : ""}>▲</button>
        <button class="btn btn-secondary btn-sm" data-move="down" data-job-id="${escAttr(j.id)}"
          title="Move down" aria-label="Move down"${place === count - 1 ? " disabled" : ""}>▼</button>` : ""}
      ${j.status === "assigned"
        ? `<button class="btn btn-primary btn-sm" data-start="${escAttr(j.id)}">Plate clear – start</button>`
        : ""}
      ${_canWriteNote(j) && !(_noteEdit && _noteEdit.id === j.id)
        ? `<button class="btn btn-secondary btn-sm" data-note="${escAttr(j.id)}">Details</button>` : ""}
      ${canCancel ? `<button class="btn btn-secondary btn-sm" data-cancel="${escAttr(j.id)}">Cancel</button>` : ""}
      ${canRemove && _canWriteNote(j) ? `<button class="btn btn-sm queue-verdict${j.result === "ok" ? " is-ok" : " btn-secondary"}"
          data-result="ok" data-job-id="${escAttr(j.id)}" aria-pressed="${j.result === "ok"}" title="The print came out fine">✓ OK</button>
        <button class="btn btn-sm queue-verdict${j.result === "failed" ? " is-failed" : " btn-secondary"}"
          data-result="failed" data-job-id="${escAttr(j.id)}" aria-pressed="${j.result === "failed"}"
          title="The print didn't come out right">✗ Failed</button>` : ""}
      ${canRemove && (window.SPOOLER_PERMS || []).includes("print.queue")
        ? `<button class="btn btn-secondary btn-sm" data-again="${escAttr(j.id)}">Print again</button>` : ""}
      ${canRemove ? `<button class="btn btn-secondary btn-sm" data-remove="${escAttr(j.id)}">Remove</button>` : ""}
    </div>
  </div>`;
}

function _printerOptionsHtml() {
  return Object.values(printers).map(p => `<option value="${escAttr(p.id)}">${escHtml(p.name)}</option>`).join("");
}

function renderQueue() {
  const host = document.getElementById("queue-body");
  // the server sends them next-first: what's printing, jobs ready on a printer, then the waiting ones in order
  if (_queueProject && !_queueProjects().includes(_queueProject)) _queueProject = null;
  const shown = _queueJobs.filter(j => !_queueProject || j.project === _queueProject);
  _queuePlan = queueSchedule(_queueJobs, printers, Date.now());
  const printing = shown.filter(j => j.status === "printing");
  const active = shown.filter(j => j.status === "queued" || j.status === "assigned");
  const finished = shown.filter(j => _FINISHED.includes(j.status));
  host.innerHTML = `
    <details class="queue-form"${_queueFormOpen ? " open" : ""}>
      <summary>Add to queue</summary>
      <div class="queue-dropzone" id="queue-dropzone">Drop a .gcode file here, or
        <button class="btn btn-secondary btn-sm" id="btn-queue-pick">choose a file</button>
        <input type="file" id="queue-file-input" accept=".gcode,.gco,.bgcode" hidden />
      </div>
      <div class="queue-form-grid">
        <label>Printer type<select id="q-printer-type"><option value="">Any</option>
          <option value="cc1">CC1</option><option value="cc2">CC2</option>
          <option value="moonraker">Klipper/Moonraker</option><option value="prusa">Prusa</option></select></label>
        <label>Specific printer<select id="q-printer-id"><option value="">Any matching</option>${_printerOptionsHtml()}</select></label>
        <label>Material<input id="q-material" type="text" maxlength="40" placeholder="e.g. PLA" /></label>
        <label>Colour<input id="q-colour" type="text" maxlength="40" placeholder="e.g. Black" /></label>
        <label>Quantity<input id="q-quantity" type="number" min="1" value="1" /></label>
        <label>Project<input id="q-project" type="text" maxlength="40" list="queue-project-list"
          placeholder="e.g. Calibration" /></label>
        <label>Reference no.<input id="q-reference" type="text" maxlength="40"
          placeholder="Optional" /></label>
        <label class="queue-form-wide">Note<textarea id="q-note" maxlength="500" rows="2"
          placeholder="Optional, e.g. start after the flow test"></textarea></label>
      </div>
      <datalist id="queue-project-list">${_queueProjects().map(n =>
        `<option value="${escAttr(n)}"></option>`).join("")}</datalist>
      <div id="queue-upload-progress" class="files-upload-progress" style="display:none">
        <div id="queue-upload-bar" class="files-upload-bar"></div>
        <span id="queue-upload-status"></span>
      </div>
    </details>
    ${_queueTimesHtml(_queuePlan)}
    ${_projectFilterHtml()}
    ${printing.length ? `<div class="service-h">Printing</div>
      <div class="service-card">${printing.map(j => _jobHtml(j)).join("")}</div>` : ""}
    <div class="service-h">In queue</div>
    <div class="service-card">${active.length ? active.map((j, n) => _jobHtml(j, n, active.length)).join("")
        : '<p class="service-empty">Nothing queued.</p>'}</div>
    ${finished.length ? `<div class="service-h">Finished</div>
      <div class="service-card">${finished.map(j => _jobHtml(j)).join("")}</div>` : ""}`;
}

function _uploadToQueue(file) {
  if (_queueUploading) return;
  const v = (id) => document.getElementById(id).value;
  const params = new URLSearchParams({
    name: file.name, printer_type: v("q-printer-type"), printer_id: v("q-printer-id"),
    material: v("q-material"), colour: v("q-colour"), quantity: v("q-quantity"), note: v("q-note"), project: v("q-project"),
    reference: v("q-reference"),
  });
  const prog = document.getElementById("queue-upload-progress");
  const bar = document.getElementById("queue-upload-bar");
  const status = document.getElementById("queue-upload-status");
  _queueUploading = true;
  prog.style.display = "";
  bar.style.width = "0";
  status.textContent = "0%";
  const xhr = new XMLHttpRequest();
  xhr.open("POST", `/api/queue/upload?${params.toString()}`);
  xhr.setRequestHeader("Content-Type", "application/octet-stream");
  xhr.upload.onprogress = (e) => {
    if (!e.lengthComputable) return;
    const pct = Math.round((e.loaded / e.total) * 100);
    bar.style.width = pct + "%";
    status.textContent = pct < 100 ? `${pct}%` : "Checking file…";
  };
  xhr.onload = () => {
    _queueUploading = false;
    let body = {};
    try { body = JSON.parse(xhr.responseText); } catch (_) {}
    if (xhr.status === 200 && body.ok) {
      status.textContent = "Added to queue";
      document.getElementById("q-note").value = "";
      document.getElementById("q-reference").value = "";
      toast(`Added to queue: ${file.name}`);
      loadQueue();
    } else {
      status.textContent = body.error || `Could not add to the queue (HTTP ${xhr.status})`;
      status.style.color = "var(--red)";
    }
  };
  xhr.onerror = () => { _queueUploading = false; status.textContent = "Network error"; status.style.color = "var(--red)"; };
  xhr.send(file);
}

document.getElementById("queue-body").addEventListener("click", (ev) => {
  const t = ev.target.closest("button");
  if (!t) return;
  if (t.id === "btn-queue-pick") {
    document.getElementById("queue-file-input").click();
  } else if (t.dataset.start) {
    // the start dialog: filament slot per tool, leveling, timelapse, plate
    const job = _queueJobs.find(j => j.id === t.dataset.start);
    if (job) openQueueStartOpts(job);
  } else if (t.dataset.move) {
    _queueCall("PATCH", `/api/queue/${encodeURIComponent(t.dataset.jobId)}`, { move: t.dataset.move })
      .then(loadQueue).catch(e => toast(e.message, true));
  } else if (t.dataset.cancel) {
    _queueCall("PATCH", `/api/queue/${encodeURIComponent(t.dataset.cancel)}`, { status: "cancelled" })
      .then(loadQueue).catch(e => toast(e.message, true));
  } else if (t.dataset.note) {
    const job = _queueJobs.find(j => j.id === t.dataset.note);
    _noteEdit = { id: t.dataset.note, text: (job && job.note) || "", project: (job && job.project) || "",
                  reference: (job && job.reference) || "" };
    renderQueue();
    const input = document.querySelector(".queue-note-input");
    if (input) input.focus();
  } else if (t.dataset.result) {
    const job = _queueJobs.find(j => j.id === t.dataset.jobId);
    const value = job && job.result === t.dataset.result ? null : t.dataset.result;   // tap again to clear
    _queueCall("PATCH", `/api/queue/${encodeURIComponent(t.dataset.jobId)}`, { result: value })
      .then(loadQueue).catch(e => toast(e.message, true));
  } else if (t.dataset.again) {
    _queueCall("POST", `/api/queue/${encodeURIComponent(t.dataset.again)}/again`)
      .then(d => { toast(`Queued again: ${d.job.filename}`); return loadQueue(); })
      .catch(e => toast(e.message, true));
  } else if (t.dataset.snapshot) {
    openSnapshot(t.dataset.snapshot);
  } else if (t.dataset.projectFilter !== undefined) {
    _queueProject = t.dataset.projectFilter || null;
    renderQueue();
  } else if (t.dataset.noteCancel) {
    _noteEdit = null;
    renderQueue();
  } else if (t.dataset.noteSave) {
    const edit = _noteEdit || { text: "", project: "", reference: "" };
    _queueCall("PATCH", `/api/queue/${encodeURIComponent(t.dataset.noteSave)}`,
               { note: edit.text, project: edit.project, reference: edit.reference })
      .then(() => { _noteEdit = null; return loadQueue(); }).catch(e => toast(e.message, true));
  } else if (t.dataset.remove) {
    _queueCall("DELETE", `/api/queue/${encodeURIComponent(t.dataset.remove)}`)
      .then(loadQueue).catch(e => toast(e.message, true));
  }
});

document.getElementById("queue-body").addEventListener("toggle", (ev) => {
  if (ev.target.classList.contains("queue-form")) _queueFormOpen = ev.target.open;
}, true);

document.getElementById("queue-body").addEventListener("input", (ev) => {
  if (ev.target.classList.contains("queue-note-input") && _noteEdit) _noteEdit.text = ev.target.value;
  if (ev.target.classList.contains("queue-project-input") && _noteEdit) _noteEdit.project = ev.target.value;
  if (ev.target.classList.contains("queue-reference-input") && _noteEdit) _noteEdit.reference = ev.target.value;
});

document.getElementById("queue-body").addEventListener("change", (ev) => {
  if (ev.target.id === "queue-file-input" && ev.target.files[0]) {
    _uploadToQueue(ev.target.files[0]);
    ev.target.value = "";
  }
});

const openQueue = () => {
  queuePanel.classList.add("open");
  renderQueue();
  loadQueue();
};
const closeQueue = () => {
  queuePanel.classList.remove("open");
};
