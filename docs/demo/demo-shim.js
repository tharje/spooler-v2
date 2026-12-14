// Spooler web demo: stands in for the Spooler server, so the real frontend runs
// as plain files (GitHub Pages). Everything comes from demo-data.js, recorded
// from a demo setup with made-up printers, spools, jobs and users. Nothing is
// sent anywhere and nothing can be changed. Loaded before the app's scripts by
// every page that scripts/build_demo.py writes.
(function () {
  "use strict";
  const D = window.DEMO;
  // The demo's folder (…/spooler-v2/demo/): the pages sit at different depths,
  // so the data's own files are found from here, not from the page.
  const HERE = new URL(".", document.currentScript.src).href;
  const own = (p) => new URL(p, HERE).href;
  window.SPOOLER_WS_PORT = 8765;
  window.SPOOLER_WSS_PORT = 8766;
  window.SPOOLER_WS_HOST = "";
  const NOT_HERE = "This is a demo: nothing can be changed here.";

  // ── Move the recorded times to now ─────────────────────────────────────────
  // The data was recorded on one day; every date in it moves by the same
  // number of whole days, so "3 days ago" stays 3 days ago.
  const shiftDays = Math.max(0, Math.round((Date.now() / 1000 - D.recorded_at) / 86400));
  const shiftS = shiftDays * 86400;
  const pad = n => String(n).padStart(2, "0");
  const isoLocal = d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  const DATE_TIME = /^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(.*)$/;
  const DATE = /^(\d{4})-(\d\d)-(\d\d)$/;
  function shift(v) {
    if (!shiftS) return v;
    if (Array.isArray(v)) return v.map(shift);
    if (v && typeof v === "object") {
      const o = {};
      for (const k in v) o[shift(k)] = shift(v[k]);
      return o;
    }
    if (typeof v === "number" && v > 1.6e9 && v < 2.2e9) return v + shiftS;
    if (typeof v === "string") {
      let m = v.match(DATE_TIME);
      if (m) return isoLocal(new Date(+m[1], m[2] - 1, +m[3] + shiftDays, +m[4], +m[5], +m[6])) + m[7];
      m = v.match(DATE);
      if (m) return isoLocal(new Date(+m[1], m[2] - 1, +m[3] + shiftDays)).slice(0, 10);
    }
    return v;
  }
  const API = shift(D.api);

  // ── fetch ──────────────────────────────────────────────────────────────────
  const realFetch = window.fetch.bind(window);
  function json(body, status = 200) {
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  }
  // The stats the app asks for are for a period; give the recorded one closest in length.
  function periodDays(url) {
    const q = new URL(url, location.href).searchParams;
    return q.get("from") && q.get("to") ? (new Date(q.get("to")) - new Date(q.get("from"))) / 864e5 : 1e9;
  }
  function stats(url) {
    const want = periodDays(url);
    let best = null, bestDiff = Infinity;
    for (const k in API) {
      if (!k.startsWith("/api/stats")) continue;
      const diff = Math.abs(periodDays(k) - want);
      if (diff < bestDiff) { best = k; bestDiff = diff; }
    }
    return API[best];
  }
  function answer(path) {
    const v = path.startsWith("/api/stats") ? stats(path) : (API[path] ?? API[path.split("?")[0]]);
    if (v === undefined) return json({ error: "Not part of the demo." }, 404);
    if (v && v.__file) return realFetch(own(v.__file));
    if (v && v.__text !== undefined) return new Response(v.__text, { headers: { "Content-Type": v.__ct } });
    return json(v);
  }
  window.fetch = async function (input, init) {
    const url = typeof input === "string" ? input : input.url;
    const u = new URL(url, location.href);
    const path = u.origin === location.origin && u.pathname.includes("/api/")
      ? u.pathname.slice(u.pathname.indexOf("/api/")) + u.search : null;
    if (!path) {
      // the app asks for its changelog at the site root; here it sits in the demo's folder
      if (u.origin === location.origin && u.pathname === "/changelog.json") return realFetch(own("changelog.json") + u.search);
      return realFetch(input, init);
    }
    const method = ((init && init.method) || (typeof input === "object" && input.method) || "GET").toUpperCase();
    if (method !== "GET" && method !== "HEAD") return json({ error: NOT_HERE }, 403);
    return answer(path);
  };

  // ── Pictures: camera, finished prints, queue previews ──────────────────────
  let tick = 0;
  setInterval(() => { tick++; }, 4000);
  const API_PATH = /^(?:https?:\/\/[^/]+)?(?:\/[^?]*)?\/api\/(.*)$/;
  function picture(src) {
    if (typeof src !== "string") return src;
    const m = src.match(API_PATH);
    if (!m) return src;
    const cam = m[1].match(/^camera\/([^/?]+)/);
    if (cam) {
      const frames = D.camera[decodeURIComponent(cam[1])] || [];
      return frames.length ? own(frames[tick % frames.length]) : src;
    }
    const v = API["/api/" + m[1].split("?")[0]];
    return v && v.__file ? own(v.__file) : src;
  }
  const srcProp = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, "src");
  Object.defineProperty(HTMLImageElement.prototype, "src", {
    get() { return srcProp.get.call(this); },
    set(v) { srcProp.set.call(this, picture(v)); },
    configurable: true,
  });
  const fixImg = img => {
    const s = img.getAttribute("src");
    const p = picture(s);
    if (p !== s) img.setAttribute("src", p);
  };
  new MutationObserver(list => {
    for (const r of list) {
      if (r.type === "attributes") { if (r.target.tagName === "IMG") fixImg(r.target); continue; }
      for (const n of r.addedNodes) {
        if (n.nodeType !== 1) continue;
        if (n.tagName === "IMG") fixImg(n);
        if (n.querySelectorAll) n.querySelectorAll("img[src*='/api/']").forEach(fixImg);
      }
    }
  }).observe(document.documentElement, { childList: true, subtree: true, attributes: true, attributeFilter: ["src"] });

  // ── The WebSocket: two printers that keep printing ─────────────────────────
  const started = Date.now();
  function printerNow(p) {
    p = JSON.parse(JSON.stringify(p));
    const pi = p.status.PrintInfo;
    const total = pi.TotalTicks;
    const el = (pi.CurrentTicks + (Date.now() - started) / 1000) % total;
    const progress = Math.floor(el / total * 100);
    const layer = Math.floor(p.total_layer * el / total);
    Object.assign(pi, { CurrentTicks: el, PrintTime: el, RemainTime: total - el, Progress: progress, CurrentLayer: layer });
    const g = Math.round(p.filament_planned_g * el / total * 10) / 10;
    Object.assign(p, { progress, layer, time_elapsed: el, time_remaining: total - el, filament_g: g,
                       filament_mm: Math.round(g / 0.00298 * 10) / 10, server_time: Date.now() / 1000, last_seen: Date.now() / 1000 });
    return p;
  }
  class DemoSocket {
    constructor() {
      this.readyState = 0;
      setTimeout(() => {
        this.readyState = 1;
        if (this.onopen) this.onopen({});
        for (const m of D.ws) this._recv(m);
      }, 50);
      this._timer = setInterval(() => this._printers(), 5000);
    }
    _recv(m) { if (this.onmessage) this.onmessage({ data: JSON.stringify(m) }); }
    _printers() { for (const p of D.printers) this._recv({ type: "printer_update", printer: printerNow(p) }); }
    send(raw) {
      let msg = {};
      try { msg = JSON.parse(raw); } catch (_) { return; }
      if (msg.action === "list_printers") this._printers();
      else if (msg.action === "list_buttons") { const b = D.ws.find(x => x.type === "buttons"); if (b) this._recv(b); }
      else this._recv({ type: "error", message: NOT_HERE });
    }
    close() { clearInterval(this._timer); this.readyState = 3; }
  }
  DemoSocket.CONNECTING = 0; DemoSocket.OPEN = 1; DemoSocket.CLOSING = 2; DemoSocket.CLOSED = 3;
  window.WebSocket = DemoSocket;

  // No server, so no installed app and no push: the page carries on without a service worker.
  if (navigator.serviceWorker) {
    navigator.serviceWorker.register = () => Promise.reject(new Error(NOT_HERE));
    navigator.serviceWorker.getRegistration = () => Promise.resolve(undefined);
  }

  // ── Downloads (the stats CSV): a link, so not through fetch ────────────────
  document.addEventListener("click", async (e) => {
    const a = e.target.closest && e.target.closest("a[href]");
    if (!a) return;
    const u = new URL(a.getAttribute("href"), location.href);
    if (u.origin !== location.origin || !u.pathname.includes("/api/")) return;
    e.preventDefault();
    const r = await answer(u.pathname.slice(u.pathname.indexOf("/api/")) + u.search);
    const save = document.createElement("a");
    save.href = URL.createObjectURL(await r.blob());
    save.download = a.getAttribute("download") || u.pathname.split("/").pop();
    save.click();
    setTimeout(() => URL.revokeObjectURL(save.href), 1000);
  }, true);

  // ── A note on the page ─────────────────────────────────────────────────────
  function link(text, href) {
    const a = document.createElement("a");
    a.href = href; a.textContent = text;
    return a;
  }
  document.addEventListener("DOMContentLoaded", () => {
    const bar = document.createElement("div");
    bar.className = "demo-bar";
    const long = document.createElement("span");
    long.className = "demo-bar-long";
    long.textContent = "Spooler demo: made-up printers and data, nothing is saved. ";
    const short = document.createElement("span");
    short.className = "demo-bar-short";
    short.textContent = "Demo · ";
    bar.append(long, short, link("About Spooler", own("../")), " · ", link("Install it", "https://github.com/spooler-v2/spooler-v2#quick-start"));
    document.body.prepend(bar);
  });
})();
