// T20: print queue. A flat list of jobs with requirements; a free, matching
// printer gets a job "assigned" to it, and the queue panel is where you
// confirm the plate is clear and send it -- nothing is ever sent by itself.
"use strict";
const queuePanel = document.getElementById("panel-queue");
const btnQueue    = document.getElementById("btn-queue");
let _queueJobs = [];
let _queueUploading = false;
// How urgent a job is: the queue's own priority number (higher goes sooner).
// Normal (0) shows no badge.
const _PRIORITIES = [[2, "Urgent"], [1, "High"], [0, "Normal"], [-1, "Low"]];
function _priorityLevel(n) {
  n = Number(n) || 0;
  return n >= 2 ? 2 : n <= -1 ? -1 : n;
}
function _priorityOptionsHtml(cur) {
  return _PRIORITIES.map(([v, label]) => `<option value="${v}"${v === _priorityLevel(cur) ? " selected" : ""}>${label}</option>`).join("");
}
function _priorityBadgeHtml(j) {
  const lvl = _priorityLevel(j.priority);
  if (!lvl || !["queued", "assigned"].includes(j.status)) return "";
  const label = _PRIORITIES.find(([v]) => v === lvl)[1];
  return `<span class="queue-prio queue-prio-${lvl > 0 ? "up" : "down"}${lvl === 2 ? " is-urgent" : ""}">${label}</span>`;
}

// Due dates are epoch seconds on the server, "YYYY-MM-DDTHH:MM" local time in the inputs.
function _dueToInput(sec) {
  if (!sec) return "";
  const d = new Date(sec * 1000), p = n => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
function _dueFromInput(v) {
  const t = v ? new Date(v).getTime() : NaN;
  return isNaN(t) ? "" : Math.round(t / 1000);
}
function _jobDueHtml(j) {
  if (!j.due) return "";
  const d = new Date(j.due * 1000);
  const when = d.toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const late = ["queued", "assigned", "printing"].includes(j.status) && d.getTime() < Date.now();
  return `<div class="queue-job-due${late ? " is-late" : ""}">${late ? "Late · " : ""}Due ${escHtml(when)}</div>`;
}

// The note and project being written, kept here so a re-render (a print ending) doesn't lose them.
let _noteEdit = null;   // { id, text, project, reference, priority, due }
// Whether "Add to queue" is folded out, kept across re-renders.
let _queueFormOpen = false;
// List or board (kanban) view, remembered on this device.
let _queueView = localStorage.getItem("spooler.queueView") === "board" ? "board" : "list";
// Show only this project's jobs (null: all of them).
let _queueProject = null;
// Filament and printer filters above the list and board ("" = all).
let _queueMaterial = "", _queuePrinter = "";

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
    if ((j.status !== "queued" && j.status !== "assigned") || j.inbox) continue;    // the inbox isn't in line yet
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

// The filament types a job uses: its own requirement, else what the slicer wrote.
function _jobMaterials(j) {
  if (j.material) return [j.material.trim().toUpperCase()];
  const used = _usedTools(j).map(t => (t.name || "").trim().toUpperCase()).filter(Boolean);
  if (used.length) return [...new Set(used)];
  return j.gcode_filament_type ? [j.gcode_filament_type.trim().toUpperCase()] : [];
}

// Whether a job belongs with this printer: on it, ready on it, tied to it, or
// still free for any printer of its type.
function _jobForPrinter(j, pid) {
  if (j.assigned_printer_id) return j.assigned_printer_id === pid;
  if (j.printer_id) return j.printer_id === pid;
  if (j.status !== "queued") return false;
  const p = printers[pid];
  return !j.printer_type || (p && p.printer_type === j.printer_type);
}

// Pure, for the tests: the jobs that pass the project, filament and printer filters.
function queueFiltered(jobs, project, material, printerId) {
  return jobs.filter(j => (!project || j.project === project)
    && (!material || _jobMaterials(j).includes(material))
    && (!printerId || _jobForPrinter(j, printerId)));
}

function _queueFilterBarHtml() {
  const mats = [...new Set(_queueJobs.flatMap(_jobMaterials))].sort();
  const opt = (v, label, cur) => `<option value="${escAttr(v)}"${v === cur ? " selected" : ""}>${escHtml(label)}</option>`;
  const on = _queueMaterial || _queuePrinter || _queueProject;
  return `<div class="queue-filters">
    <label>Filament<select id="q-filter-material">${opt("", "All", _queueMaterial)}${mats.map(m => opt(m, m, _queueMaterial)).join("")}</select></label>
    <label>Printer<select id="q-filter-printer">${opt("", "All", _queuePrinter)}${Object.values(printers)
      .map(p => opt(p.id, p.name, _queuePrinter)).join("")}</select></label>
    ${on ? '<button class="btn btn-secondary btn-sm" data-filters-reset="1">Reset filters</button>' : ""}
  </div>`;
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
      <label class="queue-prio-edit">Due<input class="queue-due-input" type="datetime-local" value="${escAttr(_noteEdit.due)}" /></label>
      ${["queued", "assigned"].includes(j.status) && (window.SPOOLER_PERMS || []).includes("queue.manage")
        ? (_noteEdit.due
          ? '<div class="queue-prio-edit">Priority: set from the due date</div>'
          : `<label class="queue-prio-edit">Priority<select class="queue-priority-input">${_priorityOptionsHtml(_noteEdit.priority)}</select></label>`)
        : ""}
      <textarea class="queue-note-input" maxlength="500" rows="3"
        placeholder="e.g. Support in the tunnel; start after the flow test">${escHtml(_noteEdit.text)}</textarea>
      <div class="queue-note-buttons">
        <button class="btn btn-primary btn-sm" data-note-save="${escAttr(j.id)}">Save</button>
        <button class="btn btn-secondary btn-sm" data-note-cancel="1">Close</button>
      </div></div>`;
  }
  return j.note ? `<div class="queue-job-note">${escHtml(j.note)}</div>` : "";
}

// The schedule renderQueue() worked out, for the job cards.
let _queuePlan = { jobs: {}, printers: {} };

// A printing job's progress bar, from its printer's live status (the same
// percentage as the printer card); updateQueueProgress() keeps it moving.
function _jobProgressHtml(j) {
  if (j.status !== "printing") return "";
  const p = printers[j.assigned_printer_id];
  const pct = p ? getProgress(p) : null;
  return `<div class="queue-progress" data-progress-printer="${escAttr(j.assigned_printer_id)}"
      role="progressbar" aria-valuemin="0" aria-valuemax="100"${pct == null ? "" : ` aria-valuenow="${pct}"`}>
    <div class="queue-progress-bar"><div class="queue-progress-fill" style="width:${pct || 0}%"></div></div>
    <span class="queue-progress-text">${pct == null ? "Starting…" : `${pct} %`}</span></div>`;
}

// A printer's status came in: move the bars of the jobs printing on it, without
// redrawing the whole queue (a note being written stays as it is).
function updateQueueProgress(p) {
  document.querySelectorAll(`.queue-progress[data-progress-printer="${CSS.escape(p.id)}"]`).forEach(el => {
    const pct = getProgress(p);
    el.querySelector(".queue-progress-fill").style.width = `${pct || 0}%`;
    el.querySelector(".queue-progress-text").textContent = pct == null ? "Starting…" : `${pct} %`;
    if (pct != null) el.setAttribute("aria-valuenow", pct);
  });
}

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
function _jobHtml(j, place, count, draggable = false) {
  const canMove = count > 1 && (window.SPOOLER_PERMS || []).includes("queue.manage");
  const canCancel = j.status === "queued" || j.status === "assigned";
  const canRemove = _FINISHED.includes(j.status);
  const info = _jobInfoText(j);
  const tied = j.status === "queued" && j.printer_id && j.source !== "printer_file"
    && (window.SPOOLER_PERMS || []).includes("queue.manage");
  const prioClass = ["queued", "assigned"].includes(j.status) ? ` queue-prio-line-${_priorityLevel(j.priority) + 1}` : "";
  return `<div class="queue-job${prioClass}" data-job="${escAttr(j.id)}"${draggable ? ' data-drag="1"' : ""}>
    ${_jobThumbHtml(j)}
    <div class="queue-job-main">
      ${j.project ? _projectChipHtml(j.project) : ""}
      <div class="queue-job-name">${j.inbox ? '<span class="queue-new">New</span>' : ""}${_priorityBadgeHtml(j)}${escHtml(j.filename)}${j.reference
        ? ` <span class="ref-badge" title="Reference number">#${escHtml(j.reference)}</span>` : ""}</div>
      ${info ? `<div class="queue-job-info">${escHtml(info)}</div>` : ""}
      ${_jobColoursHtml(j)}
      <div class="queue-job-reqs">${escHtml(j.status === "printing"
        ? `On ${_printerName(j.assigned_printer_id)}` : _jobRequirementsText(j))}</div>
      ${j.status === "assigned" ? `<div class="queue-job-ready">Ready on ${escHtml(_printerName(j.assigned_printer_id))}</div>` : ""}
      ${_jobProgressHtml(j)}
      ${_jobEtaHtml(j)}
      ${_jobDueHtml(j)}
      ${_jobAddedText(j) ? `<div class="queue-job-added">${escHtml(_jobAddedText(j))}</div>` : ""}
      ${j.error ? `<div class="queue-job-error">${escHtml(j.error)}</div>` : ""}
      ${j.filament_warning ? `<div class="queue-job-warn">⚠ ${escHtml(j.filament_warning)}</div>` : ""}
      ${_jobNoteHtml(j)}
    </div>
    <div class="queue-job-status queue-status-${j.status}">${_STATUS_LABEL[j.status] || j.status}</div>
    <div class="queue-job-actions"${_noteEdit && _noteEdit.id === j.id ? " hidden" : ""}>
      ${canMove ? `<button class="btn btn-secondary btn-sm" data-move="up" data-job-id="${escAttr(j.id)}"
          title="Move up" aria-label="Move up"${place === 0 ? " disabled" : ""}>▲</button>
        <button class="btn btn-secondary btn-sm" data-move="down" data-job-id="${escAttr(j.id)}"
          title="Move down" aria-label="Move down"${place === count - 1 ? " disabled" : ""}>▼</button>` : ""}
      ${j.status === "assigned"
        ? `<button class="btn btn-primary btn-sm" data-start="${escAttr(j.id)}">Plate clear – start</button>`
        : ""}
      ${_canWriteNote(j) && !(_noteEdit && _noteEdit.id === j.id)
        ? `<button class="btn btn-secondary btn-sm" data-note="${escAttr(j.id)}">Details</button>` : ""}
      ${tied ? `<button class="btn btn-secondary btn-sm" data-any-printer="${escAttr(j.id)}"
          title="Let any matching printer take it">Any printer</button>` : ""}
      ${j.inbox && _canWriteNote(j) ? `<button class="btn btn-primary btn-sm" data-to-queue="${escAttr(j.id)}">To queue</button>` : ""}
      ${canCancel ? `<button class="btn btn-secondary btn-sm" data-cancel="${escAttr(j.id)}" title="Take this job out of the queue">Cancel job</button>` : ""}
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
  if (_queuePrinter && !printers[_queuePrinter]) _queuePrinter = "";
  const shown = queueFiltered(_queueJobs, _queueProject, _queueMaterial, _queuePrinter);
  _queuePlan = queueSchedule(_queueJobs, printers, Date.now());
  const printing = shown.filter(j => j.status === "printing");
  const inbox = shown.filter(j => j.status === "queued" && j.inbox);
  const active = shown.filter(j => (j.status === "queued" || j.status === "assigned") && !j.inbox);
  const finished = shown.filter(j => _FINISHED.includes(j.status));
  const reqs = _queueRequests();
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
        <label>Priority<select id="q-priority">${_priorityOptionsHtml(0)}</select></label>
        <label>Due<input id="q-due" type="datetime-local" title="With a due date the priority is set from it" /></label>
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
    ${_queueFilterBarHtml()}
    ${_projectFilterHtml()}
    <div class="queue-view-switch" role="tablist" aria-label="Queue view">
      <button class="queue-view-btn${_queueView === "list" ? " is-on" : ""}" data-view="list" role="tab"
        aria-selected="${_queueView === "list"}">List</button>
      <button class="queue-view-btn${_queueView === "board" ? " is-on" : ""}" data-view="board" role="tab"
        aria-selected="${_queueView === "board"}">Board</button>
    </div>
    ${_queueView === "board" ? _boardHtml(shown, reqs) : _listHtml(printing, active, finished, inbox, reqs)}`;
}

// Print requests waiting for a decision or for their g-code (app-requests.js),
// shown in the Inbox to whoever handles them. A filter on the queue's jobs
// hides them, since a request has no file, project or printer yet.
function _queueRequests() {
  if (typeof reqInboxItems !== "function" || _queueProject || _queueMaterial || _queuePrinter) return [];
  return reqInboxItems();
}

function _listHtml(printing, active, finished, inbox, reqs = []) {
  return `
    ${inbox.length || reqs.length ? `<div class="service-h queue-inbox-h">Inbox · ${_inboxWhat(inbox, reqs)}</div>
      <div class="service-card queue-inbox">${reqs.map(reqInboxCardHtml).join("")}${inbox.map(j => _jobHtml(j)).join("")}</div>` : ""}
    ${printing.length ? `<div class="service-h">Printing</div>
      <div class="service-card">${printing.map(j => _jobHtml(j)).join("")}</div>` : ""}
    <div class="service-h">In queue</div>
    <div class="service-card">${active.length ? active.map((j, n) => _jobHtml(j, n, active.length)).join("")
        : '<p class="service-empty">Nothing queued.</p>'}</div>
    ${finished.length ? `<div class="service-h">Finished</div>
      <div class="service-card">${finished.map(j => _jobHtml(j)).join("")}</div>` : ""}`;
}

// ── Board (kanban) ───────────────────────────────────────────────────────────
// Waiting (the job ready on a printer first, then the queue in order) →
// Printing (one lane per printer) → Check it (printed, no verdict yet) →
// Finished. A waiting card can be dragged to another place, or onto a printer
// to start it there: it becomes that printer's job and the start dialog opens
// (filament slot, levelling, time-lapse …); a busy printer gets it next. A card
// dragged from Check it to Finished is marked OK. Every move also has a button.

function _boardCol(key, title, count, body, hint = "") {
  return `<section class="board-col" data-drop="${key}">
    <header class="board-col-h"><span>${escHtml(title)}</span><span class="board-count">${count}</span></header>
    ${hint ? `<div class="board-hint">${escHtml(hint)}</div>` : ""}
    <div class="board-cards">${body}</div></section>`;
}

// What the Inbox holds, for its heading.
function _inboxWhat(inbox, reqs) {
  if (reqs.length && inbox.length) return "requests to decide on, and files from a slicer to sort";
  return reqs.length ? "requests to decide on, then give them their g-code" : "sent from a slicer, sort before it's queued";
}

function _boardHtml(shown, reqs = []) {
  const inbox = shown.filter(j => j.status === "queued" && j.inbox);
  const waiting = [...shown.filter(j => j.status === "assigned"), ...shown.filter(j => j.status === "queued" && !j.inbox)];
  const check = shown.filter(j => ["done", "error", "stopped"].includes(j.status) && !j.result);
  const finished = shown.filter(j => j.status === "cancelled" || (_FINISHED.includes(j.status) && j.result));
  const perms = window.SPOOLER_PERMS || [];
  const canMove = perms.includes("queue.manage");
  const canStart = perms.includes("print.start");
  const lanes = Object.values(printers).map(p => {
    const here = shown.filter(j => j.status === "printing" && j.assigned_printer_id === p.id);
    const off = p.connected === false || p.state === "offline";
    return `<div class="board-lane${off ? " is-off" : ""}" data-drop="printer" data-printer="${escAttr(p.id)}">
      <div class="board-lane-h">${escHtml(p.name)}<span>${escHtml(off ? "offline" : (p.state || ""))}</span></div>
      ${here.map(j => _jobHtml(j)).join("") || `<div class="board-empty">${canStart && !off ? "Drop a job here to start it" : "Nothing printing"}</div>`}
    </div>`;
  }).join("");
  const inInbox = inbox.length + reqs.length;
  return `<div class="queue-board${inInbox ? " has-inbox" : ""}">
    ${inInbox ? _boardCol("inbox", "Inbox", inInbox,
      reqs.map(reqInboxCardHtml).join("") + inbox.map(j => _jobHtml(j, undefined, undefined, _canWriteNote(j))).join(""),
      inbox.length && !reqs.length ? "Sent from a slicer: set what it needs, then drag it to Waiting or press To queue"
        : reqs.length && !inbox.length ? "Requests: approve or decline, then add the g-code"
        : "Requests to decide on, and files from a slicer to sort") : ""}
    ${_boardCol("waiting", "Waiting", waiting.length,
      waiting.map((j, n) => _jobHtml(j, n, waiting.length,
        canMove || (j.status === "assigned" && canStart))).join("") || '<div class="board-empty">Nothing waiting.</div>')}
    ${_boardCol("printers", "Printing", shown.filter(j => j.status === "printing").length, lanes)}
    ${_boardCol("check", "Check it", check.length, check.map(j => _jobHtml(j, undefined, undefined, _canWriteNote(j))).join("") || '<div class="board-empty">Nothing to check.</div>',
      check.length ? "Take it off the plate and say how it came out" : "")}
    ${_boardCol("finished", "Finished", finished.length, finished.slice(0, 20).map(j => _jobHtml(j)).join("") || '<div class="board-empty">—</div>')}
  </div>`;
}

// Where a waiting card dropped at this height lands: the job it goes before.
function _boardDropBefore(col, y, dragId) {
  const cards = [...col.querySelectorAll(".queue-job[data-job]")].filter(c => c.dataset.job !== dragId);
  const next = cards.find(c => { const r = c.getBoundingClientRect(); return y < r.top + r.height / 2; });
  return next ? next.dataset.job : null;
}

async function _boardDrop(jobId, target, beforeId, printerId) {
  const job = _queueJobs.find(j => j.id === jobId);
  if (!job) return;
  const id = encodeURIComponent(jobId);
  try {
    if (target === "waiting" && job.inbox) {
      await _queueCall("PATCH", `/api/queue/${id}`, { inbox: false });
    } else if (target === "waiting" && (job.status === "queued" || job.status === "assigned")) {
      // the place in the whole queue as the server counts it: ready jobs first, then the waiting ones
      const order = [..._queueJobs.filter(j => j.status === "assigned"), ..._queueJobs.filter(j => j.status === "queued" && !j.inbox)]
        .filter(j => j.id !== jobId);
      const at = beforeId ? order.findIndex(j => j.id === beforeId) : order.length;
      await _queueCall("PATCH", `/api/queue/${id}`, { move_to: Math.max(0, at) });
    } else if (target === "printer" && printerId && (job.status === "queued" || job.status === "assigned")) {
      if (job.inbox) await _queueCall("PATCH", `/api/queue/${id}`, { inbox: false });   // sorted by being dropped there
      let ready = job;
      if (!(job.status === "assigned" && job.assigned_printer_id === printerId)) {
        // tie it to that printer and put it first, so the printer takes it if it is free
        await _queueCall("PATCH", `/api/queue/${id}`, { printer_id: printerId });
        ready = (await _queueCall("PATCH", `/api/queue/${id}`, { move_to: 0 })).job || job;
      }
      await loadQueue();
      if (ready.status === "assigned" && ready.assigned_printer_id === printerId) {
        openQueueStartOpts(ready);          // the usual start dialog; nothing starts until Start in it
      } else {
        toast(`${_printerName(printerId)} is busy: ${job.filename} prints there next`);
      }
      return;
    } else if (target === "finished" && _FINISHED.includes(job.status) && !job.result && job.status !== "cancelled") {
      await _queueCall("PATCH", `/api/queue/${id}`, { result: "ok" });
    } else {
      return;
    }
  } catch (e) { toast(e.message, true); }
  loadQueue();
}

// Pointer dragging, for mouse and touch alike: a mouse drags once it has moved
// a little, a finger after holding the card for a moment (so the page still scrolls).
let _drag = null;
function _dragStart(ev) {
  const card = ev.target.closest(".queue-job[data-drag]");
  if (!card || ev.button > 0 || ev.target.closest("button, input, textarea, select, a")) return;
  _drag = { card, id: card.dataset.job, x: ev.clientX, y: ev.clientY, on: false, pointer: ev.pointerId,
            timer: ev.pointerType === "touch" ? setTimeout(() => _dragBegin(), 350) : null };
}
function _dragBegin() {
  if (!_drag || _drag.on) return;
  _drag.on = true;
  const r = _drag.card.getBoundingClientRect();
  const ghost = _drag.card.cloneNode(true);
  ghost.classList.add("board-ghost");
  ghost.style.width = `${r.width}px`;
  document.body.appendChild(ghost);
  _drag.ghost = ghost; _drag.dx = _drag.x - r.left; _drag.dy = _drag.y - r.top;
  _drag.card.classList.add("is-dragging");
  _dragMoveTo(_drag.x, _drag.y);
  if (navigator.vibrate) navigator.vibrate(15);
}
function _dragMoveTo(x, y) {
  _drag.ghost.style.transform = `translate(${x - _drag.dx}px, ${y - _drag.dy}px)`;
  document.querySelectorAll(".is-drop").forEach(e => e.classList.remove("is-drop"));
  const under = document.elementFromPoint(x, y);
  const zone = under && (under.closest(".board-lane[data-drop]") || under.closest(".board-col[data-drop]"));
  if (zone) zone.classList.add("is-drop");
  _drag.zone = zone;
}
document.addEventListener("pointermove", (ev) => {
  if (!_drag || ev.pointerId !== _drag.pointer) return;
  if (!_drag.on) {
    const far = Math.hypot(ev.clientX - _drag.x, ev.clientY - _drag.y) > 6;
    if (far && _drag.timer) { clearTimeout(_drag.timer); _drag = null; return; }   // a finger scrolling
    if (far) _dragBegin(); else return;
  }
  _dragMoveTo(ev.clientX, ev.clientY);
});
document.addEventListener("touchmove", (ev) => { if (_drag && _drag.on) ev.preventDefault(); }, { passive: false });
function _dragEnd(ev) {
  if (!_drag) return;
  clearTimeout(_drag.timer);
  const d = _drag; _drag = null;
  if (!d.on) return;
  d.ghost.remove();
  d.card.classList.remove("is-dragging");
  document.querySelectorAll(".is-drop").forEach(e => e.classList.remove("is-drop"));
  const zone = d.zone;
  if (!zone) return;
  const target = zone.dataset.drop;
  const before = target === "waiting" ? _boardDropBefore(zone, ev.clientY, d.id) : null;
  _boardDrop(d.id, target, before, zone.dataset.printer);
}
document.addEventListener("pointerup", _dragEnd);
document.addEventListener("pointercancel", _dragEnd);
document.getElementById("queue-body").addEventListener("pointerdown", _dragStart);
// The browser's own drag of a card's picture would cancel ours (pointercancel).
document.getElementById("queue-body").addEventListener("dragstart", (ev) => {
  if (ev.target.closest && ev.target.closest(".queue-job[data-drag]")) ev.preventDefault();
});

function _uploadToQueue(file) {
  if (_queueUploading) return;
  const v = (id) => document.getElementById(id).value;
  const params = new URLSearchParams({
    name: file.name, printer_type: v("q-printer-type"), printer_id: v("q-printer-id"),
    material: v("q-material"), colour: v("q-colour"), quantity: v("q-quantity"), note: v("q-note"), project: v("q-project"),
    reference: v("q-reference"), priority: v("q-priority"), due: _dueFromInput(v("q-due")),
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
      document.getElementById("q-due").value = "";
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
                  priority: _priorityLevel(job && job.priority),
                  due: _dueToInput(job && job.due),
                  reference: (job && job.reference) || "" };
    renderQueue();
    const input = document.querySelector(".queue-note-input");
    if (input) input.focus();
  } else if (t.dataset.view) {
    _queueView = t.dataset.view;
    localStorage.setItem("spooler.queueView", _queueView);
    renderQueue();
  } else if (t.dataset.anyPrinter) {
    _queueCall("PATCH", `/api/queue/${encodeURIComponent(t.dataset.anyPrinter)}`, { printer_id: "" })
      .then(loadQueue).catch(e => toast(e.message, true));
  } else if (t.dataset.toQueue) {
    _queueCall("PATCH", `/api/queue/${encodeURIComponent(t.dataset.toQueue)}`, { inbox: false })
      .then(loadQueue).catch(e => toast(e.message, true));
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
  } else if (t.dataset.filtersReset) {
    _queueMaterial = ""; _queuePrinter = ""; _queueProject = null;
    renderQueue();
  } else if (t.dataset.projectFilter !== undefined) {
    _queueProject = t.dataset.projectFilter || null;
    renderQueue();
  } else if (t.dataset.noteCancel) {
    _noteEdit = null;
    renderQueue();
  } else if (t.dataset.noteSave) {
    const edit = _noteEdit || { text: "", project: "", reference: "" };
    const id = encodeURIComponent(t.dataset.noteSave);
    const job = _queueJobs.find(x => x.id === t.dataset.noteSave);
    // the labels are the job owner's to write; the priority is queue.manage's, so it goes on its own
    const prio = !edit.due && edit.priority != null && job && _priorityLevel(job.priority) !== edit.priority
      ? _queueCall("PATCH", `/api/queue/${id}`, { priority: edit.priority }) : Promise.resolve();
    prio.then(() => _queueCall("PATCH", `/api/queue/${id}`, { note: edit.text, project: edit.project, reference: edit.reference,
                                                          due: _dueFromInput(edit.due) || null }))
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
  if (ev.target.classList.contains("queue-priority-input") && _noteEdit) _noteEdit.priority = Number(ev.target.value);
  if (ev.target.classList.contains("queue-due-input") && _noteEdit) {
    const had = !!_noteEdit.due;
    _noteEdit.due = ev.target.value;
    if (had !== !!_noteEdit.due) renderQueue();        // priority turns automatic, or back to a choice
  }
});

// A g-code file dropped anywhere on the queue page goes into the queue with what
// the Add to queue form says (it may be folded: its fields are there all the same).
// Only file drags count; dragging a card on the board uses pointer events.
const _isFileDrag = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
["dragenter", "dragover"].forEach(type => queuePanel.addEventListener(type, (e) => {
  if (!_isFileDrag(e)) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = "copy";
  document.getElementById("queue-dropzone")?.classList.add("dragover");
  queuePanel.classList.add("queue-file-over");
}));
queuePanel.addEventListener("dragleave", (e) => {
  if (e.relatedTarget && queuePanel.contains(e.relatedTarget)) return;
  document.getElementById("queue-dropzone")?.classList.remove("dragover");
  queuePanel.classList.remove("queue-file-over");
});
queuePanel.addEventListener("drop", (e) => {
  if (!_isFileDrag(e)) return;
  e.preventDefault();
  document.getElementById("queue-dropzone")?.classList.remove("dragover");
  queuePanel.classList.remove("queue-file-over");
  const f = e.dataTransfer.files[0];
  if (!f) return;
  if (!/\.(gcode|gco|bgcode)$/i.test(f.name)) { toast("Only .gcode files can go in the queue", true); return; }
  if (!_queueFormOpen) { _queueFormOpen = true; renderQueue(); }    // show the progress while it uploads
  _uploadToQueue(f);
});

document.getElementById("queue-body").addEventListener("change", (ev) => {
  if (ev.target.id === "q-filter-material" || ev.target.id === "q-filter-printer") {
    if (ev.target.id === "q-filter-material") _queueMaterial = ev.target.value;
    else _queuePrinter = ev.target.value;
    renderQueue();
    return;
  }
  if (ev.target.id === "queue-file-input" && ev.target.files[0]) {
    _uploadToQueue(ev.target.files[0]);
    ev.target.value = "";
  }
});

const openQueue = () => {
  queuePanel.classList.add("open");
  renderQueue();
  loadQueue();
  if (typeof loadRequests === "function") loadRequests();
};
const closeQueue = () => {
  queuePanel.classList.remove("open");
};
