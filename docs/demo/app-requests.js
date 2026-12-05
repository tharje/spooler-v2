// Print requests: anyone with "print.request" (the Family role) asks for a
// print with a link and/or a model file or picture, and follows it to the
// end. Those with "requests.manage" get a board: New → Approved → In queue →
// Printing → Done (and Declined), where they approve or decline, and link an
// approved request to a queue job. From then on the card moves by itself as
// the job goes through the queue.
"use strict";
const requestsPanel = document.getElementById("panel-requests");
let _reqs = [];
let _reqManage = false;
let _reqJobs = [];
let _reqTimer = null;
let _reqSending = false;
let _reqLoaded = false;

const _REQ_STAGES = [
  { key: "new",      label: "New" },
  { key: "approved", label: "Approved" },
  { key: "queued",   label: "In queue" },
  { key: "printing", label: "Printing" },
  { key: "done",     label: "Done" },
  { key: "declined", label: "Declined" },
];
const _REQ_LABEL = Object.fromEntries(_REQ_STAGES.map(s => [s.key, s.label]));
const _REQ_FILE_TYPES = ".stl,.3mf,.step,.stp,.obj,.zip,.png,.jpg,.jpeg,.webp";
const _REQ_IMAGE = /\.(png|jpe?g|webp)$/i;
// Done and declined cards pile up; the board shows the newest few.
const _REQ_BOARD_TAIL = 12;

const _reqPerms = () => window.SPOOLER_PERMS || [];
const canAskForPrints = () => _reqPerms().includes("print.request") || _reqPerms().includes("requests.manage");

async function _reqCall(method, path, body) {
  const r = await fetch(path, {
    method, headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || "Something went wrong");
  return d;
}

function _reqUpload(url, file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.upload.onprogress = e => { if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total); };
    xhr.onload = () => {
      let body = {};
      try { body = JSON.parse(xhr.responseText); } catch (_) {}
      if (xhr.status === 200 && body.ok) resolve(body);
      else reject(new Error(body.error || `Upload failed (HTTP ${xhr.status})`));
    };
    xhr.onerror = () => reject(new Error("Network error"));
    xhr.send(file);
  });
}

async function loadRequests() {
  if (!featureEnabled("print_requests") || !canAskForPrints()) return;
  try {
    const d = await _reqCall("GET", "/api/requests");
    _reqs = d.requests || [];
    _reqManage = !!d.manage;
    _reqLoaded = true;
    if (_reqManage && featureEnabled("job_queue")) {
      _reqJobs = (await _reqCall("GET", "/api/queue").catch(() => ({ jobs: [] }))).jobs || [];
    }
    _setRequestsBadge();
    if (requestsPanel.classList.contains("open")) renderRequests();
    if (typeof renderQueue === "function" && queuePanel.classList.contains("open")) renderQueue();
  } catch (_) { /* server not ready, or the feature was just turned off */ }
}

function _setRequestsBadge() {
  const b = document.getElementById("requests-badge");
  if (!b) return;
  const waiting = _reqManage ? _reqs.filter(r => r.stage === "new").length : 0;
  b.hidden = !waiting;
  b.textContent = waiting || "";
}

function _reqWhen(iso) {
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleString([], { dateStyle: "short", timeStyle: "short" });
}

function _reqHost(link) {
  try { return new URL(link).hostname.replace(/^www\./, ""); } catch (_) { return link; }
}

// Who asked: a Spooler user, or a name given on the request page outside.
function _reqWho(r) {
  return r.owner || (r.name ? `${r.name} (outside)` : "someone");
}

function _reqDay(sec, withTime) {
  const d = new Date(sec * 1000);
  return d.toLocaleString([], withTime ? { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }
                                       : { weekday: "short", day: "numeric", month: "short" });
}

// When it's needed, and when the queue's schedule says it will be printed.
function _reqDatesHtml(r) {
  const out = [];
  const e = r.estimate;
  if (r.stage === "printing" && e && e.end) out.push(`Printing, done about ${_reqDay(e.end, true)}`);
  else if (r.stage === "queued" && e) {
    out.push(e.start && e.end ? `Should be printed ${_reqDay(e.start, true)}, done about ${_reqDay(e.end, true)}`
      : e.start ? `Should start about ${_reqDay(e.start, true)}` : "No time estimate yet");
  }
  if (r.needed_by) {
    const late = !["done", "declined"].includes(r.stage) && (e && e.end ? e.end > r.needed_by : r.needed_by * 1000 < Date.now());
    out.push(`<span class="${late ? "req-late" : ""}">Needed by ${escHtml(_reqDay(r.needed_by, false))}</span>`);
  }
  return out.length ? `<div class="req-dates">${out.map(t => t.startsWith("<span") ? t : escHtml(t)).join(" · ")}</div>` : "";
}

function _reqFileUrl(r, f) {
  return `/api/requests/${encodeURIComponent(r.id)}/files/${encodeURIComponent(f.name)}`;
}

// Everything interpolated below is escaped with escHtml/escAttr: titles,
// notes, links, file names and replies are typed by people. Links are only
// shown as links when they are http(s) (the server refuses anything else too).
function _reqDetailsHtml(r) {
  const chips = [r.colour, r.material, r.quantity > 1 ? `×${r.quantity}` : ""].filter(Boolean);
  const pics = (r.files || []).filter(f => _REQ_IMAGE.test(f.name));
  const others = (r.files || []).filter(f => !_REQ_IMAGE.test(f.name));
  const job = r.job ? `${r.job.filename}${r.stage === "printing" && r.job.printer_id
    ? ` on ${(printers[r.job.printer_id] || {}).name || r.job.printer_id}` : ""}` : "";
  const link = /^https?:\/\//i.test(r.link || "") ? r.link : "";
  return `
    ${_reqDatesHtml(r)}
    ${link ? `<div class="req-link"><a href="${escAttr(link)}" target="_blank" rel="noopener noreferrer">${escHtml(_reqHost(link))} ↗</a></div>` : ""}
    ${chips.length ? `<div class="req-chips">${chips.map(c => `<span class="req-chip">${escHtml(c)}</span>`).join("")}</div>` : ""}
    ${r.note ? `<div class="req-note">${escHtml(r.note)}</div>` : ""}
    ${pics.length ? `<div class="req-pics">${pics.map(f => `<a href="${escAttr(_reqFileUrl(r, f))}" target="_blank" rel="noopener">
        <img src="${escAttr(_reqFileUrl(r, f))}" alt="${escAttr(f.name)}" loading="lazy" /></a>`).join("")}</div>` : ""}
    ${others.length ? `<div class="req-files">${others.map(f => `<a href="${escAttr(_reqFileUrl(r, f))}" download>${escHtml(f.name)}</a>`).join("")}</div>` : ""}
    ${job ? `<div class="req-job">Queue: ${escHtml(job)}</div>` : ""}
    ${r.reply ? `<div class="req-reply">“${escHtml(r.reply)}”</div>` : ""}
    ${r.problem ? `<div class="req-problem">${escHtml(r.problem)}</div>` : ""}`;
}

function _reqLinkableJobs() {
  const linked = new Set(_reqs.map(r => r.job_id).filter(Boolean));
  return _reqJobs.filter(j => !j.run_of && !linked.has(j.id) && ["queued", "assigned", "printing"].includes(j.status));
}

function _reqManageActionsHtml(r) {
  const id = escAttr(r.id);
  const b = (act, label, cls = "btn-secondary") =>
    `<button class="btn ${cls} btn-sm" data-req-act="${act}" data-req="${id}">${label}</button>`;
  const out = [];
  if (r.stage === "new") out.push(b("approve", "Approve", "btn-primary"), b("decline", "Decline"));
  if (r.stage === "approved") {
    if (featureEnabled("job_queue")) {
      const jobs = _reqLinkableJobs();
      out.push(`<label class="btn btn-primary btn-sm req-upload">Add g-code to queue
          <input type="file" accept=".gcode,.gco,.bgcode" data-req-gcode="${id}" hidden /></label>`);
      if (jobs.length) {
        out.push(`<select class="req-linker" data-req-job="${id}" aria-label="Link a queue job">
            <option value="">Link a queue job…</option>
            ${jobs.map(j => `<option value="${escAttr(j.id)}">${escHtml(j.filename)}</option>`).join("")}
          </select>`);
      }
    }
    out.push(b("done", "Mark done"), b("decline", "Decline"));
  }
  if (r.stage === "queued" || r.stage === "printing") out.push(b("unlink", "Unlink"));
  if (r.stage === "done" || r.stage === "declined") out.push(b("reopen", "Reopen"));
  if (r.stage !== "queued" && r.stage !== "printing") out.push(b("delete", "Delete"));
  return out.join("");
}

// ── In the queue's Inbox ─────────────────────────────────────────────────────
// Whoever handles requests meets the new and approved ones in the queue's
// Inbox, beside the files sent from a slicer: approve or decline a new one,
// then give an approved one its g-code, which puts it in the queue.
function reqInboxItems() {
  if (!_reqManage || !featureEnabled("print_requests")) return [];
  return _reqs.filter(r => r.stage === "new" || r.stage === "approved");
}

function _reqInboxActionsHtml(r) {
  const id = escAttr(r.id);
  const b = (act, label, cls = "btn-secondary") =>
    `<button class="btn ${cls} btn-sm" data-req-act="${act}" data-req="${id}">${label}</button>`;
  if (r.stage === "new") return b("approve", "Approve", "btn-primary") + b("decline", "Decline");
  const jobs = _reqLinkableJobs();
  return `<label class="btn btn-primary btn-sm req-upload">Add g-code
      <input type="file" accept=".gcode,.gco,.bgcode" data-req-gcode="${id}" hidden /></label>
    ${jobs.length ? `<select class="req-linker" data-req-job="${id}" aria-label="Link a queue job">
        <option value="">Or link a job…</option>
        ${jobs.map(j => `<option value="${escAttr(j.id)}">${escHtml(j.filename)}</option>`).join("")}
      </select>` : ""}
    ${b("decline", "Decline")}`;
}

function reqInboxCardHtml(r) {
  return `<div class="queue-job queue-req" data-req-card="${escAttr(r.id)}">
    <div class="queue-job-main">
      <div class="queue-job-name"><span class="queue-req-tag${r.stage === "approved" ? " is-approved" : ""}">${
        r.stage === "new" ? "Request" : "Approved"}</span>${escHtml(r.title)}</div>
      <div class="queue-job-reqs">${escHtml(`From ${_reqWho(r)} · ${_reqWhen(r.created_at)}`)}${r.email
        ? ` · <a href="mailto:${escAttr(r.email)}">${escHtml(r.email)}</a>` : ""}</div>
      ${_reqDetailsHtml(r)}
      ${r.stage === "approved" ? '<div class="queue-job-reqs">Slice it and add the g-code: it goes into the queue</div>' : ""}
    </div>
    <div class="queue-job-actions">${_reqInboxActionsHtml(r)}</div>
  </div>`;
}

function _reqCardHtml(r) {
  return `<div class="req-card req-stage-${escAttr(r.stage)}" data-req-card="${escAttr(r.id)}">
    <div class="req-title">${escHtml(r.title)}</div>
    <div class="req-meta">${escHtml(r.owner || "")}${r.owner ? " · " : ""}${escHtml(_reqWhen(r.created_at))}</div>
    ${_reqDetailsHtml(r)}
    <div class="req-actions">${_reqManageActionsHtml(r)}</div>
  </div>`;
}

function _reqBoardHtml() {
  return `<div class="req-board">${_REQ_STAGES.map(s => {
    const all = _reqs.filter(r => r.stage === s.key);
    const tail = s.key === "done" || s.key === "declined";
    const cards = tail ? all.slice(0, _REQ_BOARD_TAIL) : all;
    const more = all.length - cards.length;
    return `<section class="req-col req-col-${s.key}">
      <h4>${s.label} <span class="req-count">${all.length}</span></h4>
      ${cards.map(_reqCardHtml).join("") || '<p class="service-empty">Nothing here.</p>'}
      ${more ? `<p class="service-empty">and ${more} older</p>` : ""}
    </section>`;
  }).join("")}</div>`;
}

// The requester's view: where each of their requests is on the way to done.
function _reqStepsHtml(r) {
  if (r.stage === "declined") return '<div class="req-steps"><span class="req-step req-step-declined">Declined</span></div>';
  const order = ["new", "approved", "queued", "printing", "done"];
  const at = order.indexOf(r.stage);
  return `<div class="req-steps">${order.map((k, i) =>
    `<span class="req-step${i < at ? " req-step-past" : ""}${i === at ? " req-step-now" : ""}">${_REQ_LABEL[k]}</span>`).join("")}</div>`;
}

function _reqMineHtml() {
  if (!_reqs.length) return '<div class="service-card"><p class="service-empty">You haven\'t asked for anything yet.</p></div>';
  return _reqs.map(r => `<div class="service-card req-mine" data-req-card="${escAttr(r.id)}">
    <div class="req-title">${escHtml(r.title)}</div>
    <div class="req-meta">${escHtml(_reqWhen(r.created_at))}</div>
    ${_reqStepsHtml(r)}
    ${_reqDetailsHtml(r)}
    <div class="req-actions">
      <label class="notif-chip"><input type="checkbox" data-req-notify="${escAttr(r.id)}"${r.notify ? " checked" : ""} />
        <span>Tell me when it moves along</span></label>
      ${r.stage === "new" ? `<button class="btn btn-secondary btn-sm" data-req-act="withdraw" data-req="${escAttr(r.id)}">Withdraw</button>` : ""}
      ${r.stage === "declined" ? `<button class="btn btn-secondary btn-sm" data-req-act="withdraw" data-req="${escAttr(r.id)}">Remove</button>` : ""}
    </div>
  </div>`).join("");
}

// Everyone's requests, for whoever handles them, newest first: where each one
// is. New and approved ones are handled in the queue's Inbox; what is left
// here is following them, and reopening, unlinking or deleting.
function _reqAllHtml() {
  const waiting = reqInboxItems().length;
  const head = `<div class="service-card req-inbox-note">
    <span>${waiting ? `${waiting} waiting in the queue's Inbox` : "New requests land in the queue's Inbox"}:
      approve or decline them there, and add the g-code to queue them.</span>
    <button class="btn btn-secondary btn-sm" data-req-open-queue="1">Open the queue</button>
  </div>`;
  if (!_reqs.length) return head + '<div class="service-card"><p class="service-empty">No requests yet.</p></div>';
  return head + '<div class="service-h">All requests</div>' + _reqs.map(r => {
    const id = escAttr(r.id);
    const b = (act, label) => `<button class="btn btn-secondary btn-sm" data-req-act="${act}" data-req="${id}">${label}</button>`;
    const acts = [];
    if (r.stage === "approved") acts.push(b("done", "Mark done"));
    if (r.stage === "queued" || r.stage === "printing") acts.push(b("unlink", "Unlink"));
    if (r.stage === "done" || r.stage === "declined") acts.push(b("reopen", "Reopen"));
    if (r.stage !== "queued" && r.stage !== "printing") acts.push(b("delete", "Delete"));
    return `<div class="service-card req-mine" data-req-card="${id}">
      <div class="req-title">${escHtml(r.title)}</div>
      <div class="req-meta">${escHtml(_reqWho(r))} · ${escHtml(_reqWhen(r.created_at))}</div>
      ${_reqStepsHtml(r)}
      ${_reqDetailsHtml(r)}
      <div class="req-actions">${acts.join("")}</div>
    </div>`;
  }).join("");
}

function _reqFormHtml(open) {
  return `<details class="queue-form" id="req-form"${open ? " open" : ""}>
    <summary>Ask for a print</summary>
    <div class="queue-form-grid">
      <label class="req-wide">What would you like?<input id="req-title" type="text" maxlength="120" placeholder="e.g. Dragon for my shelf" /></label>
      <label class="req-wide">Link (Printables, Thingiverse, MakerWorld …)<input id="req-link" type="url" maxlength="500" placeholder="https://" /></label>
      <label>Colour<input id="req-colour" type="text" maxlength="60" placeholder="e.g. Red" /></label>
      <label>Material<input id="req-material" type="text" maxlength="60" placeholder="Don't know? Leave it" /></label>
      <label>How many<input id="req-quantity" type="number" min="1" max="100" value="1" /></label>
      <label>Needed by (optional)<input id="req-needed-by" type="date" /></label>
      <label class="req-wide">Anything else?<textarea id="req-note" maxlength="2000" rows="3" placeholder="Size, who it's for, when you need it …"></textarea></label>
      <label class="req-wide">Model files or pictures (optional)<input id="req-files" type="file" multiple accept="${_REQ_FILE_TYPES}" /></label>
    </div>
    <label class="notif-chip req-notify-new"><input type="checkbox" id="req-notify" />
      <span>Tell me when it moves along (on my own devices and channels)</span></label>
    <div class="req-send-row">
      <button class="btn btn-primary" id="btn-req-send">Send request</button>
      <span id="req-send-status" class="req-send-status"></span>
    </div>
  </details>`;
}

// A refresh while someone is typing must not wipe the form.
const _REQ_FORM_IDS = ["req-title", "req-link", "req-colour", "req-material", "req-quantity", "req-needed-by", "req-note", "req-notify"];
function _reqKeepForm() {
  const out = {};
  for (const id of _REQ_FORM_IDS) {
    const el = document.getElementById(id);
    if (el) out[id] = el.type === "checkbox" ? el.checked : el.value;
  }
  return out;
}
function _reqRestoreForm(vals) {
  for (const [id, v] of Object.entries(vals)) {
    const el = document.getElementById(id);
    if (el) el[el.type === "checkbox" ? "checked" : "value"] = v;
  }
}

function renderRequests() {
  const host = document.getElementById("requests-body");
  if (!_reqLoaded) { host.textContent = "Loading…"; return; }
  // Don't redraw under someone picking files or typing in a card's select.
  if (host.contains(document.activeElement) && document.activeElement.matches("select, input[type=file]")) return;
  // The form starts open for someone who hasn't asked for anything yet, closed otherwise.
  const formOpen = document.getElementById("req-form")?.open
    ?? (!_reqManage && !_reqs.length);
  const files = document.getElementById("req-files")?.files;
  const keep = _reqKeepForm();
  host.innerHTML = _reqFormHtml(formOpen)
    + (_reqManage ? (featureEnabled("job_queue") ? _reqAllHtml() : _reqBoardHtml())
                  : `<div class="service-h">My requests</div>${_reqMineHtml()}`);
  _reqRestoreForm(keep);
  if (files?.length) document.getElementById("req-files").files = files;
}

async function _reqSend() {
  if (_reqSending) return;
  const v = id => document.getElementById(id).value.trim();
  const status = document.getElementById("req-send-status");
  const files = [...(document.getElementById("req-files").files || [])];
  status.style.color = "";
  if (!v("req-title")) { status.textContent = "Say what you'd like first."; return; }
  _reqSending = true;
  status.textContent = "Sending…";
  try {
    const d = await _reqCall("POST", "/api/requests", {
      title: v("req-title"), link: v("req-link"), colour: v("req-colour"), material: v("req-material"),
      quantity: v("req-quantity") || 1, note: v("req-note"), notify: document.getElementById("req-notify").checked,
      needed_by: v("req-needed-by") ? Math.round(new Date(v("req-needed-by") + "T23:59").getTime() / 1000) : null,
    });
    for (const [n, f] of files.entries()) {
      await _reqUpload(`/api/requests/${encodeURIComponent(d.request.id)}/files?name=${encodeURIComponent(f.name)}`, f,
        p => { status.textContent = `Sending file ${n + 1} of ${files.length}: ${Math.round(p * 100)}%`; });
    }
    ["req-title", "req-link", "req-colour", "req-material", "req-needed-by", "req-note", "req-files"].forEach(id => { document.getElementById(id).value = ""; });
    document.getElementById("req-quantity").value = 1;
    toast("Request sent");
    status.textContent = "";
  } catch (e) {
    status.textContent = e.message;
    status.style.color = "var(--red)";
  } finally {
    _reqSending = false;
    loadRequests();
  }
}

async function _reqAct(id, act) {
  const path = `/api/requests/${encodeURIComponent(id)}`;
  if (act === "delete" || act === "withdraw") {
    if (!confirm(act === "delete" ? "Delete this request and its files?" : "Withdraw this request?")) return;
    await _reqCall("DELETE", path);
    return;
  }
  let reply = "";
  if (act === "approve" || act === "decline") {
    reply = prompt(act === "approve" ? "A short note for them (optional):" : "Why not? (optional, they will see it)", "");
    if (reply === null) return;
  }
  await _reqCall("PATCH", path, { action: act, reply });
}

// The approved request's g-code goes into the queue with the request's colour,
// material and quantity, and the new job is linked to it.
async function _reqQueueGcode(r, file) {
  const params = new URLSearchParams({ name: file.name, material: r.material || "", colour: r.colour || "",
                                       quantity: r.quantity || 1, due: r.needed_by || "",
                                       note: `Request from ${_reqWho(r)}: ${r.title}`.slice(0, 500) });
  toast(`Uploading ${file.name}…`);
  const d = await _reqUpload(`/api/queue/upload?${params}`, file);
  await _reqCall("PATCH", `/api/requests/${encodeURIComponent(r.id)}`, { action: "link", job_id: d.job.id });
  toast(`In the queue: ${file.name}`);
  if (typeof loadQueue === "function") loadQueue();
}

// The same buttons work on the Requests page and on the request cards in the queue's Inbox.
function _reqOnClick(ev) {
  const t = ev.target.closest("button");
  if (!t) return;
  if (t.id === "btn-req-send") _reqSend();
  else if (t.dataset.reqOpenQueue) showPage("queue");
  else if (t.dataset.reqAct) _reqAct(t.dataset.req, t.dataset.reqAct).then(loadRequests).catch(e => toast(e.message, true));
}

function _reqOnChange(ev) {
  const t = ev.target;
  if (t.dataset.reqNotify) {
    _reqCall("PATCH", `/api/requests/${encodeURIComponent(t.dataset.reqNotify)}`, { notify: t.checked })
      .then(() => toast(t.checked ? "You'll be told when it moves along" : "No more updates for this one"))
      .catch(e => { t.checked = !t.checked; toast(e.message, true); });
  } else if (t.dataset.reqJob && t.value) {
    t.blur();
    _reqCall("PATCH", `/api/requests/${encodeURIComponent(t.dataset.reqJob)}`, { action: "link", job_id: t.value })
      .then(loadRequests).catch(e => toast(e.message, true));
  } else if (t.dataset.reqGcode && t.files[0]) {
    const r = _reqs.find(x => x.id === t.dataset.reqGcode);
    const file = t.files[0];
    t.value = "";
    t.blur();
    if (r) _reqQueueGcode(r, file).then(loadRequests).catch(e => toast(e.message, true));
  }
}

for (const id of ["requests-body", "queue-body"]) {
  document.getElementById(id).addEventListener("click", _reqOnClick);
  document.getElementById(id).addEventListener("change", _reqOnChange);
}

// The menu button: when the feature is on and you may ask for (or handle) requests.
// Called when the features or your permissions arrive.
function updateRequestsNav() {
  const btn = document.getElementById("btn-requests");
  const show = featureEnabled("print_requests") && canAskForPrints();
  if (btn) btn.style.display = show ? "" : "none";
  if (show) loadRequests();
}

const openRequests = () => {
  requestsPanel.classList.add("open");
  renderRequests();
  loadRequests();
};
const closeRequests = () => {
  requestsPanel.classList.remove("open");
};
// New requests show up on the Requests page and in the queue's Inbox while either is open.
_reqTimer = setInterval(() => {
  if (requestsPanel.classList.contains("open") || queuePanel.classList.contains("open")) loadRequests();
}, 20000);
