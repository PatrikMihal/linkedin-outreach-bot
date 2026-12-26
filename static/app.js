/* Outreach Console: vanilla JS dashboard for the local LinkedIn outreach bot. */
"use strict";

// ---------- helpers ------------------------------------------------------------
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtUsd = (n) => "$" + (Number(n) || 0).toFixed(n >= 10 ? 2 : 3);
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;

async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: {} };
  if (opts.body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.body); }
  const res = await fetch(path, init);
  let data = null;
  try { data = await res.json(); } catch { /* empty */ }
  if (!res.ok) throw new Error((data && (data.detail || data.error)) || `Request failed (${res.status})`);
  return data;
}

async function waitJob(job, onTick) {
  for (;;) {
    const j = await api(`/api/jobs/${job.id}`);
    if (j.state !== "running") { if (j.state === "failed") throw new Error(j.error); return j.result; }
    onTick && onTick(j);
    await new Promise((r) => setTimeout(r, 1500));
  }
}

function timeAgo(iso) {
  if (!iso) return "-";
  const d = new Date(iso), s = (Date.now() - d) / 1000;
  if (s < 0) return "in " + timeUntil(iso);
  if (s < 60) return "just now";
  if (s < 3600) return Math.floor(s / 60) + "m ago";
  if (s < 86400) return Math.floor(s / 3600) + "h ago";
  return Math.floor(s / 86400) + "d ago";
}
function timeUntil(iso) {
  const s = Math.max(0, (new Date(iso) - Date.now()) / 1000);
  if (s < 60) return Math.ceil(s) + "s";
  if (s < 3600) return Math.ceil(s / 60) + " min";
  return new Date(iso).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });
}
const clock = (iso) => iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
const dayLabel = (iso) => new Date(iso + "T00:00").toLocaleDateString([], { month: "short", day: "numeric" });
const fullTime = (iso) => iso ? new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "-";

// ---------- icons (Lucide, MIT) -------------------------------------------------
const ICONS = {
  overview: '<rect width="7" height="9" x="3" y="3" rx="1"/><rect width="7" height="5" x="14" y="3" rx="1"/><rect width="7" height="9" x="14" y="12" rx="1"/><rect width="7" height="5" x="3" y="16" rx="1"/>',
  campaigns: '<path d="m3 11 18-5v12L3 14v-3z"/><path d="M11.6 16.8a3 3 0 1 1-5.8-1.6"/>',
  leads: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
  activity: '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
  session: '<circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3L22 7l-3-3"/>',
  autopilot: '<path d="M12 8V4H8"/><rect width="16" height="12" x="4" y="8" rx="2"/><path d="M2 14h2"/><path d="M20 14h2"/><path d="M15 13v2"/><path d="M9 13v2"/>',
  plus: '<path d="M5 12h14"/><path d="M12 5v14"/>',
  play: '<polygon points="6 3 20 12 6 21 6 3"/>',
  pause: '<rect x="14" y="4" width="4" height="16" rx="1"/><rect x="6" y="4" width="4" height="16" rx="1"/>',
  refresh: '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>',
  trash: '<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/>',
  external: '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
  x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  alert: '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  info: '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
  sparkles: '<path d="M12 3l1.9 5.8L20 10l-6.1 1.2L12 17l-1.9-5.8L4 10l6.1-1.2z"/><path d="M19 17v4"/><path d="M17 19h4"/>',
  send: '<path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/>',
  edit: '<path d="M17 3a2.85 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/>',
  upload: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" x2="12" y1="3" y2="15"/>',
  login: '<path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4"/><polyline points="10 17 15 12 10 7"/><line x1="15" x2="3" y1="12" y2="12"/>',
  shield: '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/>',
  coins: '<circle cx="8" cy="8" r="6"/><path d="M18.09 10.37A6 6 0 1 1 10.34 18"/><path d="M7 6h1v4"/>',
  eye: '<path d="M2.06 12.35a1 1 0 0 1 0-.7 10.75 10.75 0 0 1 19.88 0 1 1 0 0 1 0 .7 10.75 10.75 0 0 1-19.88 0"/><circle cx="12" cy="12" r="3"/>',
  message: '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/>',
  clock: '<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>',
  table: '<path d="M12 3v18"/><rect width="18" height="18" x="3" y="3" rx="2"/><path d="M3 9h18"/><path d="M3 15h18"/>',
  chart: '<path d="M3 3v16a2 2 0 0 0 2 2h16"/><path d="M18 17V9"/><path d="M13 17V5"/><path d="M8 17v-3"/>',
};
const icon = (n, cls = "") => `<svg class="i ${cls}" viewBox="0 0 24 24" aria-hidden="true">${ICONS[n] || ""}</svg>`;

// ---------- toasts & modal -----------------------------------------------------
function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.innerHTML = `${icon(kind === "bad" ? "alert" : kind === "ok" ? "check" : "info")}<p>${esc(msg)}</p>`;
  $("#toasts").append(el);
  setTimeout(() => el.remove(), kind === "bad" ? 7000 : 4000);
}

let modalReturnFocus = null;
function openModal({ title, body, foot = "", wide = false, onMount }) {
  closeModal();
  modalReturnFocus = document.activeElement;
  const ov = document.createElement("div");
  ov.className = "overlay";
  ov.id = "overlay";
  ov.innerHTML = `<div class="modal ${wide ? "wide" : ""}" role="dialog" aria-modal="true" aria-labelledby="modal-title">
    <div class="modal-head"><h2 id="modal-title">${esc(title)}</h2>
      <button class="btn ghost icon" data-close aria-label="Close dialog">${icon("x")}</button></div>
    <div class="modal-body">${body}</div>
    ${foot ? `<div class="modal-foot">${foot}</div>` : ""}</div>`;
  document.body.append(ov);
  ov.addEventListener("mousedown", (e) => { if (e.target === ov) closeModal(); });
  $$("[data-close]", ov).forEach((b) => b.addEventListener("click", closeModal));
  ov.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeModal();
    if (e.key === "Tab") {
      const f = $$("button, input, select, textarea, a[href]", ov).filter((x) => !x.disabled && x.offsetParent);
      if (!f.length) return;
      if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f.at(-1).focus(); }
      else if (!e.shiftKey && document.activeElement === f.at(-1)) { e.preventDefault(); f[0].focus(); }
    }
  });
  onMount && onMount(ov);
  const first = $("input, textarea, select", $(".modal-body", ov)) || $("[data-close]", ov);
  first && first.focus();
  return ov;
}
function closeModal() {
  const ov = $("#overlay");
  if (!ov) return;
  ov.remove();
  modalReturnFocus && modalReturnFocus.focus && modalReturnFocus.focus();
}
function confirmDialog({ title, message, confirm = "Confirm", danger = false }) {
  return new Promise((resolve) => {
    const ov = openModal({
      title, body: `<p>${message}</p>`,
      foot: `<button class="btn" data-close>Cancel</button><button class="btn ${danger ? "danger solid" : "primary"}" id="cf-ok">${esc(confirm)}</button>`,
    });
    $$("[data-close]", ov).forEach((b) => b.addEventListener("click", () => resolve(false)));
    $("#cf-ok", ov).addEventListener("click", () => { closeModal(); resolve(true); });
    $("#cf-ok", ov).focus();
  });
}
async function busy(btn, fn) {
  if (!btn) return fn();
  btn.setAttribute("aria-busy", "true"); btn.disabled = true;
  try { return await fn(); } finally { btn.removeAttribute("aria-busy"); btn.disabled = false; }
}

// ---------- shared bits ------------------------------------------------------------
const STATUS_STYLE = {
  new: ["", "New"], invited: ["blue", "Invited"], connected: ["green", "Connected"], messaged: ["blue", "Messaged"],
  replied: ["green", "Replied"], done: ["", "Sequence done"], stale: ["amber", "No answer"], skipped: ["", "Skipped"], failed: ["red", "Failed"],
};
const OUTCOME_STYLE = { potential: "green", later: "amber", rejected: "red", other: "" };
// Reply column: what they answered, sorted into an outcome you can change.
function replyCell(l, outcomes) {
  if (l.status !== "replied" && !l.reply_outcome && !l.reply_text) return `<span class="muted">-</span>`;
  const who = esc(l.name || "this lead");
  const last = (l.reply_text || "").split("\n").filter(Boolean).pop() || "";
  return `<div class="reply ${OUTCOME_STYLE[l.reply_outcome] || ""}">
    <select class="reply-pick" data-outcome="${l.id}" aria-label="Reply from ${who}">
      <option value="">Not sorted yet</option>${Object.entries(outcomes || {}).map(([k, v]) => `<option value="${k}" ${k === l.reply_outcome ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>
    ${l.reply_note ? `<div class="reply-note">${esc(l.reply_note)}</div>` : ""}
    ${!l.reply_note && last ? `<div class="sub">${esc(last.slice(0, 140))}${last.length > 140 ? "..." : ""}</div>` : ""}
    ${l.reply_text ? `<details class="reply-full"><summary>What they wrote</summary><div class="sub">${esc(l.reply_text)}</div></details>` : ""}</div>`;
}
const statusPill = (s, dry) => {
  const [c, l] = STATUS_STYLE[s] || ["", s];
  return `<span class="pill ${c}">${esc(l)}</span>${dry ? ' <span class="pill amber plain" title="Only progressed in dry-run mode">dry</span>' : ""}`;
};
const ACTION_STYLE = {
  ok: ["green", "Done"], dry: ["amber", "Dry run"], fail: ["red", "Failed"], skip: ["", "Skipped"], info: ["blue", "Info"],
};
const actionPill = (s) => { const [c, l] = ACTION_STYLE[s] || ["", s]; return `<span class="pill ${c}">${l}</span>`; };
const ACTION_ICON = { view: "eye", invite: "send", message: "message", sync: "refresh", import: "upload", session: "session", ai: "sparkles", system: "info" };
const ACTION_NAME = { view: "Profile view", invite: "Invitation", message: "Message", sync: "Acceptance check", import: "Import", session: "Session", ai: "AI writer", system: "System" };

function sessionBadge(st) {
  const s = st?.state || "unknown";
  if (s === "ok") return `<span class="pill green">Connected</span>`;
  if (s === "missing") return `<span class="pill red">Not set up</span>`;
  if (s === "invalid") return `<span class="pill red">Expired</span>`;
  if (s === "challenge") return `<span class="pill red">Security check</span>`;
  return `<span class="pill amber">Not verified</span>`;
}

// ---------- router -------------------------------------------------------------------
const ROUTES = [
  ["overview", "Overview"], ["campaigns", "Campaigns"], ["leads", "Leads"],
  ["activity", "Activity"], ["session", "Session"], ["autopilot", "Autopilot & limits"],
];
let current = null, refreshTimer = null, lastState = null, meta = null;

function renderNav() {
  const route = (location.hash.slice(2) || "overview").split("?")[0];
  $("#nav").innerHTML = ROUTES.map(([k, l]) =>
    `<a href="#/${k}" ${route === k ? 'aria-current="page"' : ""}>${icon(k === "autopilot" ? "autopilot" : k)}<span class="lbl">${l}</span></a>`).join("");
}
function renderFoot(st) {
  if (!st) return;
  const ap = st.autopilot;
  $("#sidebar-foot").innerHTML = `
    <div class="foot-row"><span>Session</span>${sessionBadge(st.session)}</div>
    <div class="foot-row"><span>Mode</span>${st.settings.dry_run ? '<span class="pill amber">Dry run</span>' : '<span class="pill orange">Live</span>'}</div>
    <div class="foot-row"><span>Autopilot</span><span class="row" style="gap:6px"><span class="dot ${st.settings.autopilot ? (ap.state === "error" || ap.state === "blocked" ? "warn" : "on") : ""}" aria-hidden="true"></span>${st.settings.autopilot ? "On" : "Off"}</span></div>`;
}

async function route() {
  const [name, qs] = (location.hash.slice(2) || "overview").split("?");
  const page = PAGES[name] ? name : "overview";
  current = page;
  renderNav();
  clearInterval(refreshTimer);
  const main = $("#main");
  const changed = main.dataset.page !== page;
  if (!main.dataset.page || main.dataset.page !== page) main.innerHTML = `<div class="skeleton"></div>`;
  main.dataset.page = page;
  try {
    await PAGES[page](main, new URLSearchParams(qs || ""));
    if (changed) { main.classList.remove("enter"); void main.offsetWidth; main.classList.add("enter"); setTimeout(() => main.classList.remove("enter"), 900); }
  } catch (e) {
    main.innerHTML = `<div class="alert bad">${icon("alert")}<div class="body"><strong>Couldn't load this page</strong>${esc(e.message)}
      <div class="mt"><button class="btn sm" onclick="route()">${icon("refresh", "sm")}Retry</button></div></div></div>`;
  }
  document.title = `${ROUTES.find((r) => r[0] === page)[1]} · Outreach Console`;
}
window.addEventListener("hashchange", () => { route(); $("#main").focus({ preventScroll: true }); });

function autoRefresh(fn, ms = 5000) {
  clearInterval(refreshTimer);
  refreshTimer = setInterval(() => {
    if (document.hidden || $("#overlay") || $(".chart:hover, .table-wrap:hover")) return;
    const a = document.activeElement;
    if (a && /INPUT|TEXTAREA|SELECT/.test(a.tagName)) return;
    fn().catch(() => {});
  }, ms);
}

async function loadState() {
  lastState = await api("/api/state");
  renderFoot(lastState);
  return lastState;
}

// ---------- chart --------------------------------------------------------------------
const SERIES = [["invite", "Invitations", "var(--series-1)"], ["message", "Messages", "var(--series-2)"], ["view", "Profile views", "var(--series-3)"]];

function barChart(series) {
  const W = 720, H = 220, L = 34, R = 8, T = 10, B = 26;
  const max = Math.max(4, ...series.flatMap((d) => SERIES.map(([k]) => d[k])));
  const step = Math.ceil(max / 4);
  const top = step * 4;
  const gw = (W - L - R) / series.length;
  const bw = Math.min(10, (gw - 10) / 3 - 2);
  const y = (v) => T + (H - T - B) * (1 - v / top);
  let s = "";
  for (let i = 0; i <= 4; i++) {
    const v = step * i, yy = y(v);
    s += `<line class="gridline" x1="${L}" x2="${W - R}" y1="${yy}" y2="${yy}"/><text class="axis" x="${L - 8}" y="${yy + 4}" text-anchor="end">${v}</text>`;
  }
  series.forEach((d, i) => {
    const gx = L + i * gw;
    const start = gx + (gw - (bw * 3 + 4)) / 2;
    SERIES.forEach(([k, , color], j) => {
      const v = d[k];
      if (!v) return;
      const x = start + j * (bw + 2), yy = y(v), h = y(0) - yy, r = Math.min(4, bw / 2, h);
      // rounded data-end, square at the baseline
      s += `<path fill="${color}" d="M${x},${y(0)} V${yy + r} Q${x},${yy} ${x + r},${yy} H${x + bw - r} Q${x + bw},${yy} ${x + bw},${yy + r} V${y(0)} Z"/>`;
    });
    if (i % 2 === 0 || series.length <= 7) s += `<text class="axis" x="${gx + gw / 2}" y="${H - 6}" text-anchor="middle">${dayLabel(d.date)}</text>`;
    s += `<rect class="hit" data-i="${i}" x="${gx}" y="${T}" width="${gw}" height="${H - T - B}" rx="4"/>`;
  });
  const total = series.reduce((a, d) => a + d.invite, 0);
  return `<div class="chart" id="chart">
    <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Daily invitations, messages and profile views over the last 14 days. ${total} invitations in total.">${s}</svg>
    <div class="tooltip" id="tip" role="presentation"></div></div>`;
}
function bindChart(series) {
  const chart = $("#chart"); if (!chart) return;
  const tip = $("#tip", chart);
  const show = (rect) => {
    const d = series[+rect.dataset.i];
    $$(".hit.on", chart).forEach((r) => r.classList.remove("on"));
    rect.classList.add("on");
    tip.innerHTML = `<strong>${dayLabel(d.date)}</strong>` + SERIES.map(([k, l, c]) =>
      `<div class="tr"><span><i style="width:9px;height:9px;border-radius:3px;background:${c};display:inline-block"></i>${l}</span><span class="num">${d[k]}</span></div>`).join("");
    const cb = chart.getBoundingClientRect(), rb = rect.getBoundingClientRect();
    let left = rb.left - cb.left + rb.width / 2 + 12;
    if (left + 160 > cb.width) left = rb.left - cb.left - 160;
    tip.style.left = Math.max(0, left) + "px"; tip.style.top = "8px";
    tip.classList.add("show");
  };
  $$(".hit", chart).forEach((r) => {
    r.addEventListener("mouseenter", () => show(r));
    r.addEventListener("mouseleave", () => { tip.classList.remove("show"); r.classList.remove("on"); });
  });
}
function chartTable(series) {
  return `<div class="table-wrap"><table><thead><tr><th>Day</th>${SERIES.map(([, l]) => `<th class="num">${l}</th>`).join("")}</tr></thead>
    <tbody>${series.slice().reverse().map((d) => `<tr><td>${dayLabel(d.date)}</td>${SERIES.map(([k]) => `<td class="num">${d[k]}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}

// ---------- pages ------------------------------------------------------------------------
const PAGES = {};

function meterTile(label, ic, used, limit, sub) {
  const pct = limit > 0 ? Math.min(100, (used / limit) * 100) : 100;
  const cls = pct >= 100 ? "full" : pct >= 80 ? "warn" : "";
  return `<div class="card"><div class="kpi-label">${icon(ic, "sm")}${label}</div>
    <div class="kpi-value">${used}<small> / ${limit}</small></div>
    <div class="meter ${cls}" role="meter" aria-label="${esc(label)}" aria-valuemin="0" aria-valuemax="${limit}" aria-valuenow="${used}"><span style="width:${pct}%"></span></div>
    <div class="kpi-sub">${sub}</div></div>`;
}
// "Rest day: Wed, 2 Dec · Invitations unanswered for 10+ days are withdrawn every 2 weeks (next: Mon, 30 Nov)"
function houseLine(h) {
  if (!h) return "";
  const day = (iso) => new Date(iso + "T00:00").toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
  const today = new Date().toISOString().slice(0, 10), parts = [];
  if (h.rest_day) parts.push(h.rest_day === today ? "<strong>Today is a rest day</strong>: only checking replies" : `Next rest day: ${day(h.rest_day)}`);
  if (h.withdraw) parts.push(`invitations unanswered for ${h.older_than_days}+ days are withdrawn every ${Math.round(h.withdraw_every_days / 7)} weeks (next: ${h.withdraw <= today ? "today" : day(h.withdraw)})`);
  return parts.length ? `<br>${parts.join(" · ")}` : "";
}
const pct = (a, b) => (b ? Math.round((a / b) * 100) + "%" : "-");

PAGES.overview = async (main) => {
  let chartMode = "chart";
  const draw = async () => {
    const st = await loadState();
    const s = st.settings, u = st.usage, lim = s.limits, ap = st.autopilot, f = st.funnel;
    const alerts = [];
    if (["missing", "invalid", "challenge"].includes(st.session.state)) {
      const msg = { missing: "Add your LinkedIn session cookie so the bot can act as you.",
        invalid: "Your LinkedIn session expired. Paste a fresh li_at cookie.",
        challenge: "LinkedIn is showing a security check. Open LinkedIn in your own browser, complete it, then re-check the session." }[st.session.state];
      alerts.push(`<div class="alert bad">${icon("alert")}<div class="body"><strong>LinkedIn session needs attention</strong>${msg}</div><a class="btn sm" href="#/session">Open Session</a></div>`);
    }
    if (s.dry_run) {
      alerts.push(`<div class="alert warn">${icon("shield")}<div class="body"><strong>Dry run is on: nothing is sent</strong>The bot visits profiles and writes messages, but never clicks Send.${st.dry_leads ? ` ${plural(st.dry_leads, "lead")} progressed in dry run; reset them before going live so they get contacted for real.` : ""}</div>
        ${st.dry_leads ? `<button class="btn sm" id="reset-dry">Reset dry-run leads</button>` : ""}<a class="btn sm" href="#/autopilot">Settings</a></div>`);
    }
    const apState = !s.autopilot ? ["", "Off"] : { running: ["on", "Working"], sleeping: ["on", "Pausing between actions"], idle: ["warn", "Waiting"], blocked: ["bad", "Blocked"], error: ["bad", "Error"] }[ap.state] || ["on", "On"];
    main.innerHTML = `
      <div class="page-head"><div><h1>Overview</h1><p>Today's outreach, limits and what the bot does next.</p></div>
        <div class="actions"><button class="btn" id="run-once">${icon("play", "sm")}Run next step now</button></div></div>
      ${alerts.join("")}
      <div class="grid g-main">
        <div class="card">
          <div class="card-head"><div class="row"><span class="dot ${apState[0]}" aria-hidden="true"></span><h2>Autopilot: ${apState[1]}</h2></div>
            <label class="switch"><input type="checkbox" id="ap-toggle" ${s.autopilot ? "checked" : ""}><span class="track"></span><span class="sr-only">Autopilot</span></label></div>
          <p>${esc(ap.message || "")}${ap.next_run_at && s.autopilot ? ` · next check in <span class="num">${timeUntil(ap.next_run_at)}</span>` : ""}</p>
          <p class="muted small mt">${icon("clock", "sm")} Works ${esc(fmtDays(s.schedule.days))}, ${esc(s.schedule.start)} to ${esc(s.schedule.end)} · ${s.delay_seconds.min} to ${s.delay_seconds.max}s between actions
            ${st.next_action ? `<br>Next up: <strong>${esc(st.next_action)}</strong>` : "<br>Nothing queued: add leads to an active campaign."}
            ${houseLine(st.housekeeping)}</p>
          ${!ap.owns_worker ? `<p class="small mt" style="color:var(--warning)">Another copy of the bot holds the autopilot lock; this one only shows the dashboard.</p>` : ""}
        </div>
        <div class="card">
          <div class="card-head"><h2>AI credits</h2>${st.ai.available ? '<span class="pill green">API key set</span>' : '<span class="pill amber">No API key</span>'}</div>
          <div class="kpi-value">${fmtUsd(st.ai.today_usd)}<small> / ${fmtUsd(s.ai.daily_usd_cap)} today</small></div>
          <div class="meter ${st.ai.today_usd >= s.ai.daily_usd_cap ? "full" : ""}" role="meter" aria-label="AI spend today" aria-valuemin="0" aria-valuemax="${s.ai.daily_usd_cap}" aria-valuenow="${st.ai.today_usd}"><span style="width:${Math.min(100, (st.ai.today_usd / (s.ai.daily_usd_cap || 1)) * 100)}%"></span></div>
          <div class="kpi-sub">${fmtUsd(st.ai.total_usd)} of ${fmtUsd(s.ai.total_usd_cap)} total · ${fmtUsd(st.ai.remaining_usd)} left · ${plural(st.ai.total_calls, "message")} written</div>
        </div>
      </div>
      <div class="grid g-4 mt">
        ${meterTile("Invitations today", "send", u.invites_today, lim.invites_per_day, `${u.invites_week} / ${lim.invites_per_week} this week`)}
        ${meterTile("Messages today", "message", u.messages_today, lim.messages_per_day, "Follow-ups to new connections")}
        ${meterTile("Profile views today", "eye", u.views_today, lim.profile_views_per_day, "Each action opens one profile")}
        <div class="card"><div class="kpi-label">${icon("leads", "sm")}Leads waiting</div>
          <div class="kpi-value">${st.counts.new || 0}</div><div class="kpi-sub">${st.counts.invited || 0} invitations pending</div></div>
      </div>
      <div class="card mt"><div class="card-head"><h2>Pipeline</h2><p>All campaigns, all time</p></div>
        <div class="funnel">
          <div><div class="kpi-label">Invited</div><div class="kpi-value">${f.invited}</div></div>
          <div><div class="kpi-label">Accepted</div><div class="kpi-value">${f.accepted}</div><div class="kpi-sub">${pct(f.accepted, f.invited)} acceptance</div></div>
          <div><div class="kpi-label">Followed up</div><div class="kpi-value">${f.contacted}</div></div>
          <div><div class="kpi-label">Replied</div><div class="kpi-value">${f.replied}</div><div class="kpi-sub">${pct(f.replied, f.accepted)} of accepted${f.outcomes?.potential ? ` · <a href="#/leads?reply=potential">${f.outcomes.potential} potential</a>` : ""}${f.outcomes?.rejected ? ` · <a href="#/leads?reply=rejected">${f.outcomes.rejected} rejected</a>` : ""}</div></div>
        </div></div>
      <div class="grid g-main mt">
        <div class="card"><div class="card-head"><div><h2>Last 14 days</h2></div>
          <div class="row"><div class="legend">${SERIES.map(([, l, c]) => `<span><i style="background:${c}"></i>${l}</span>`).join("")}</div>
          <button class="btn ghost sm" id="chart-mode" aria-pressed="${chartMode === "table"}">${icon(chartMode === "table" ? "chart" : "table", "sm")}${chartMode === "table" ? "Chart" : "Table"}</button></div></div>
          <div id="chart-slot">${chartMode === "table" ? chartTable(st.series) : barChart(st.series)}</div></div>
        <div class="card"><div class="card-head"><h2>Recent activity</h2><a class="small" href="#/activity">View all</a></div>
          ${st.recent.length ? `<ul class="feed">${st.recent.map(feedItem).join("")}</ul>` : `<p class="muted">No activity yet.</p>`}</div>
      </div>`;
    if (chartMode === "chart") bindChart(st.series);
    $("#chart-mode").onclick = () => { chartMode = chartMode === "chart" ? "table" : "chart"; draw(); };
    $("#ap-toggle").onchange = async (e) => {
      try {
        if (e.target.checked && !s.dry_run && !(await confirmDialog({ title: "Start autopilot in live mode?", message: "The bot will send real invitations and messages from your LinkedIn account within your limits and working hours.", confirm: "Start autopilot" }))) { e.target.checked = false; return; }
        await api("/api/settings", { method: "PUT", body: { autopilot: e.target.checked } });
        toast(e.target.checked ? "Autopilot on" : "Autopilot off", "ok");
      } catch (err) { toast(err.message, "bad"); }
      draw();
    };
    $("#run-once").onclick = (e) => runOnce(e.currentTarget, draw);
    const rd = $("#reset-dry");
    if (rd) rd.onclick = async () => {
      if (!(await confirmDialog({ title: "Reset dry-run leads?", message: `${plural(st.dry_leads, "lead")} go back to <strong>New</strong> and will be contacted for real once dry run is off.`, confirm: "Reset" }))) return;
      const r = await api("/api/leads/reset-dry-run", { method: "POST" });
      toast(`Reset ${plural(r.reset, "lead")}`, "ok"); draw();
    };
  };
  await draw();
  autoRefresh(draw);
};

async function runOnce(btn, after) {
  await busy(btn, async () => {
    try {
      const job = await api("/api/run-once", { method: "POST" });
      const r = await waitJob(job);
      if (!r.ran) toast(r.reason);
      else toast(`${r.label}: ${r.result}`, r.ok ? "ok" : "bad");
    } catch (e) { toast(e.message, "bad"); }
  });
  after && after();
}

function feedItem(a) {
  const who = a.lead_name ? `<a href="${esc(a.profile_url)}" target="_blank" rel="noopener">${esc(a.lead_name)}</a>` : "";
  return `<li><span class="t">${clock(a.ts)}</span>${icon(ACTION_ICON[a.type] || "info", "sm")}
    <span class="d"><strong>${ACTION_NAME[a.type] || esc(a.type)}</strong> ${who ? "· " + who : ""} ${actionPill(a.status)}<br><span class="muted small">${esc((a.detail || "").slice(0, 160))}</span></span></li>`;
}
const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
function fmtDays(days) {
  const d = [...days].sort();
  if (d.join() === "0,1,2,3,4") return "Mon-Fri";
  if (d.length === 7) return "every day";
  return d.map((i) => DAY_NAMES[i]).join(", ") || "no days";
}

// ----- campaigns -----
PAGES.campaigns = async (main) => {
  const draw = async () => {
    const [list] = await Promise.all([api("/api/campaigns"), loadState()]);
    main.innerHTML = `
      <div class="page-head"><div><h1>Campaigns</h1><p>Each campaign is a connection note plus follow-up messages, sent to its own list of leads.</p></div>
        <div class="actions"><button class="btn primary" id="new-camp">${icon("plus", "sm")}New campaign</button></div></div>
      ${list.length ? `<div class="grid g-2">${list.map(campCard).join("")}</div>` :
        `<div class="card empty">${icon("campaigns")}<h3>No campaigns yet</h3><p>Create one, then add leads from a LinkedIn search or a list of profile URLs.</p>
          <button class="btn primary" id="new-camp-2">${icon("plus", "sm")}Create your first campaign</button></div>`}`;
    const open = () => editCampaign(null, draw);
    $("#new-camp").onclick = open;
    const b2 = $("#new-camp-2"); if (b2) b2.onclick = open;
    $$("[data-edit]").forEach((b) => b.onclick = () => editCampaign(list.find((c) => c.id === +b.dataset.edit), draw));
    $$("[data-add]").forEach((b) => b.onclick = () => addLeads(+b.dataset.add, draw));
    $$("[data-toggle]").forEach((b) => b.onclick = async () => {
      const c = list.find((x) => x.id === +b.dataset.toggle);
      await api(`/api/campaigns/${c.id}`, { method: "PUT", body: { status: c.status === "active" ? "paused" : "active" } });
      toast(c.status === "active" ? "Campaign paused" : "Campaign resumed", "ok"); draw();
    });
    $$("[data-del]").forEach((b) => b.onclick = async () => {
      const c = list.find((x) => x.id === +b.dataset.del);
      const n = Object.values(c.counts).reduce((a, x) => a + x, 0);
      if (!(await confirmDialog({ title: `Delete “${esc(c.name)}”?`, message: `This removes the campaign and its ${plural(n, "lead")} from the bot. Nothing changes on LinkedIn. This can't be undone.`, confirm: "Delete campaign", danger: true }))) return;
      await api(`/api/campaigns/${c.id}`, { method: "DELETE" }); toast("Campaign deleted", "ok"); draw();
    });
  };
  await draw();
};

function campCard(c) {
  const n = (k) => c.counts[k] || 0;
  const total = Object.values(c.counts).reduce((a, x) => a + x, 0);
  return `<div class="card"><div class="card-head"><div class="row"><h2>${esc(c.name)}</h2>
      ${c.status === "active" ? '<span class="pill green">Active</span>' : '<span class="pill">Paused</span>'}
      ${c.use_ai ? `<span class="pill orange plain">${icon("sparkles", "sm")}AI</span>` : ""}</div>
      <div class="row" style="gap:4px">
        <button class="btn ghost icon" data-edit="${c.id}" aria-label="Edit ${esc(c.name)}">${icon("edit", "sm")}</button>
        <button class="btn ghost icon" data-del="${c.id}" aria-label="Delete ${esc(c.name)}">${icon("trash", "sm")}</button></div></div>
    <p class="preview small">${esc(c.connect_note || "(invitation without a note)")}</p>
    <p class="muted small mt">${plural(c.followups.length, "follow-up")}${c.followups.length ? " after " + c.followups.map((f) => f.delay_days + "d").join(", ") : ""}</p>
    <div class="funnel mt">
      <div><div class="kpi-label">Leads</div><div class="kpi-value" style="font-size:20px">${total}</div></div>
      <div><div class="kpi-label">Invited</div><div class="kpi-value" style="font-size:20px">${n("invited") + n("connected") + n("messaged") + n("replied") + n("done") + n("stale")}</div></div>
      <div><div class="kpi-label">Accepted</div><div class="kpi-value" style="font-size:20px">${n("connected") + n("messaged") + n("replied") + n("done")}</div></div>
      <div><div class="kpi-label">Replied</div><div class="kpi-value" style="font-size:20px">${n("replied")}</div></div></div>
    <div class="row mt">
      <button class="btn sm primary" data-add="${c.id}">${icon("upload", "sm")}Add leads</button>
      <a class="btn sm" href="#/leads?campaign=${c.id}">View leads</a>
      <button class="btn sm ghost" data-toggle="${c.id}">${icon(c.status === "active" ? "pause" : "play", "sm")}${c.status === "active" ? "Pause" : "Resume"}</button></div></div>`;
}

function varChips(target) {
  return `<div class="chips" role="group" aria-label="Insert variable">${(meta?.variables || []).map((v) =>
    `<button type="button" class="chip" data-var="{${v}}" data-target="${target}">{${v}}</button>`).join("")}</div>`;
}
function bindVarChips(root) {
  let lastFocus = {};
  $$("textarea", root).forEach((t) => t.addEventListener("focus", () => (lastFocus = t)));
  $$("[data-var]", root).forEach((b) => b.addEventListener("click", () => {
    const t = $(b.dataset.target, root) || lastFocus;
    if (!t || !t.setRangeText) return;
    t.setRangeText(b.dataset.var, t.selectionStart, t.selectionEnd, "end");
    t.dispatchEvent(new Event("input")); t.focus();
  }));
}

function editCampaign(c, done) {
  const s = lastState?.settings || { note_max_chars: 200 };
  const max = s.note_max_chars;
  const data = c ? structuredClone(c) : { name: "", status: "active", ideal_profile: "", connect_note: "{Hi|Hey} {first_name}, ", use_ai: false, note_fallback: true, followups: [{ delay_days: 2, template: "Thanks for connecting, {first_name}! " }] };
  const stepHtml = (f, i) => `<div class="step" data-step="${i}"><div class="step-head"><h3>Follow-up ${i + 1}</h3>
      <div class="row" style="gap:6px"><label class="small" for="fd-${i}">Send</label><input class="input num" id="fd-${i}" type="number" min="0" max="60" value="${f.delay_days}" data-delay>
      <span class="small muted">days after ${i ? "the previous message" : "they accept"}</span>
      <button type="button" class="btn ghost icon" data-rm="${i}" aria-label="Remove follow-up ${i + 1}">${icon("trash", "sm")}</button></div></div>
      <textarea class="input" id="ft-${i}" data-tpl aria-label="Follow-up ${i + 1} text">${esc(f.template)}</textarea>
      ${varChips(`#ft-${i}`)}</div>`;
  const ov = openModal({
    title: c ? "Edit campaign" : "New campaign", wide: true,
    body: `<form id="camp-form" class="stack" novalidate>
      <div class="form-grid">
        <div class="field"><label for="c-name">Name <span aria-hidden="true" style="color:var(--danger)">*</span></label>
          <input class="input" id="c-name" required value="${esc(data.name)}" placeholder="e.g. SaaS founders, Berlin"><span class="help" id="c-name-err" role="alert"></span></div>
        <div class="field"><span class="label">Status</span>
          <label class="switch"><input type="checkbox" id="c-active" ${data.status === "active" ? "checked" : ""}><span class="track"></span>Active<span class="sr-only"> campaign</span></label></div>
      </div>
      <div class="field"><label for="c-note">Connection note</label>
        <textarea class="input" id="c-note" aria-describedby="c-note-help c-note-count">${esc(data.connect_note)}</textarea>
        <div class="row between"><span class="help" id="c-note-help">Leave empty to invite without a note. {Hi|Hey} picks one at random. Max ${max} characters (Settings).</span><span class="counter num" id="c-note-count"></span></div>
        ${varChips("#c-note")}</div>
      <div class="field"><label for="c-conn">Message for people you're already connected with</label>
        <textarea class="input" id="c-conn" placeholder="Leave empty to send them follow-up 1 instead">${esc(data.connected_message || "")}</textarea>
        <span class="help">They don't need an invitation, so they get this message right away, then follow-ups 2 onward.</span>
        ${varChips("#c-conn")}</div>
      <div class="card" style="background:var(--surface-2);box-shadow:none">
        <label class="switch"><input type="checkbox" id="c-ai" ${data.use_ai ? "checked" : ""}><span class="track"></span>
          <span>Personalize every message with AI <span class="switch-desc">Claude rewrites your templates around each person's profile. Uses AI credits (about $0.005 to $0.02 per message).</span></span></label>
        <div class="field mt" id="ideal-wrap"><label for="c-ideal">Ideal customer (optional)</label>
          <textarea class="input" id="c-ideal" style="min-height:64px" placeholder="e.g. Founders or heads of growth at B2B SaaS companies with 10-200 employees">${esc(data.ideal_profile)}</textarea>
          <span class="help">With AI on, leads that clearly don't match are skipped instead of invited.</span></div>
      </div>
      <label class="switch"><input type="checkbox" id="c-fallback" ${data.note_fallback ? "checked" : ""}><span class="track"></span>
        <span>Send without a note when the monthly note quota runs out <span class="switch-desc">Free LinkedIn accounts get a few personalized notes per month.</span></span></label>
      <div class="stack"><div class="row between"><h3>Follow-up messages</h3><button type="button" class="btn sm" id="add-step">${icon("plus", "sm")}Add follow-up</button></div>
        <p class="help">Sent only to people who accepted. The sequence stops as soon as they reply.</p>
        <div class="stack" id="steps">${data.followups.map(stepHtml).join("")}</div></div>
      <div class="stack"><div class="row between"><h3>Preview</h3><div class="row">
        <button type="button" class="btn sm" id="pv-plain">${icon("eye", "sm")}Preview note</button>
        <button type="button" class="btn sm" id="pv-ai">${icon("sparkles", "sm")}Preview with AI</button></div></div>
        <div class="preview small" id="pv-out" aria-live="polite">Preview uses a sample lead: Jane Doe, Head of Growth at Acme Analytics.</div></div>
    </form>`,
    foot: `<button class="btn" data-close>Cancel</button><button class="btn primary" id="c-save">${icon("check", "sm")}${c ? "Save changes" : "Create campaign"}</button>`,
  });
  const note = $("#c-note", ov);
  const count = () => { const n = note.value.length; const el = $("#c-note-count", ov); el.textContent = `${n} / ${max}`; el.classList.toggle("over", n > max); };
  note.addEventListener("input", count); count();
  const syncSteps = () => {
    data.followups = $$("[data-step]", ov).map((el) => ({ delay_days: +$("[data-delay]", el).value || 0, template: $("[data-tpl]", el).value }));
  };
  const redrawSteps = () => { $("#steps", ov).innerHTML = data.followups.map(stepHtml).join(""); bindSteps(); };
  const bindSteps = () => {
    $$("[data-rm]", ov).forEach((b) => b.onclick = () => { syncSteps(); data.followups.splice(+b.dataset.rm, 1); redrawSteps(); });
    bindVarChips(ov);
  };
  bindSteps();
  $("#add-step", ov).onclick = () => { syncSteps(); data.followups.push({ delay_days: 3, template: "" }); redrawSteps(); $$("[data-tpl]", ov).at(-1).focus(); };
  const preview = async (btn, useAi) => busy(btn, async () => {
    try {
      const r = await api("/api/campaigns/preview", { method: "POST", body: { template: note.value, use_ai: useAi, ideal_profile: $("#c-ideal", ov).value, kind: "note" } });
      $("#pv-out", ov).textContent = r.skip ? `AI would skip this lead: ${r.skip_reason}` : (r.text || "(no note)") + (r.cost ? `\n\nCost: ${fmtUsd(r.cost)}` : "");
    } catch (e) { $("#pv-out", ov).textContent = e.message; }
  });
  $("#pv-plain", ov).onclick = (e) => preview(e.currentTarget, false);
  $("#pv-ai", ov).onclick = (e) => preview(e.currentTarget, true);
  $("#c-save", ov).onclick = (e) => busy(e.currentTarget, async () => {
    const name = $("#c-name", ov);
    if (!name.value.trim()) { name.setAttribute("aria-invalid", "true"); $("#c-name-err", ov).textContent = "Give the campaign a name."; name.focus(); return; }
    if (note.value.length > max) { note.focus(); toast(`The connection note is over ${max} characters; it would be cut.`, "bad"); return; }
    syncSteps();
    const body = { name: name.value, status: $("#c-active", ov).checked ? "active" : "paused", connect_note: note.value, connected_message: $("#c-conn", ov).value,
      use_ai: $("#c-ai", ov).checked, ideal_profile: $("#c-ideal", ov).value, note_fallback: $("#c-fallback", ov).checked, followups: data.followups };
    try {
      const saved = await api(c ? `/api/campaigns/${c.id}` : "/api/campaigns", { method: c ? "PUT" : "POST", body });
      closeModal(); toast(c ? "Campaign saved" : "Campaign created", "ok");
      await done();
      if (!c) addLeads(saved.id, done);
    } catch (err) { toast(err.message, "bad"); }
  });
}

function addLeads(cid, done) {
  let tab = "urls";
  const ov = openModal({
    title: "Add leads",
    body: `<div class="tabs" role="tablist">
        <button role="tab" id="t-urls" aria-selected="true" aria-controls="p-urls">Profile URLs</button>
        <button role="tab" id="t-search" aria-selected="false" aria-controls="p-search">LinkedIn search</button></div>
      <div id="p-urls" role="tabpanel" aria-labelledby="t-urls" class="field">
        <label for="urls">LinkedIn profile URLs, one per line</label>
        <textarea class="input" id="urls" style="min-height:160px" placeholder="https://www.linkedin.com/in/jane-doe/&#10;https://www.linkedin.com/in/john-smith/"></textarea>
        <span class="help">Pasting a CSV column works too. People already in any campaign are skipped, so nobody is contacted twice.</span></div>
      <div id="p-search" role="tabpanel" aria-labelledby="t-search" class="stack" hidden>
        <div class="field"><label for="s-url">People search URL</label>
          <input class="input" id="s-url" type="url" placeholder="https://www.linkedin.com/search/results/people/?keywords=...">
          <span class="help">Run a people search on LinkedIn with your filters, then copy the address bar here.</span></div>
        <div class="form-grid"><div class="field"><label for="s-pages">Pages to read</label><input class="input num" id="s-pages" type="number" min="1" max="10" value="3"></div>
          <div class="field"><label for="s-max">Max leads</label><input class="input num" id="s-max" type="number" min="1" max="250" value="50"></div></div></div>`,
    foot: `<button class="btn" data-close>Cancel</button><button class="btn primary" id="l-go">${icon("upload", "sm")}Add leads</button>`,
  });
  const setTab = (t) => {
    tab = t;
    $("#t-urls", ov).setAttribute("aria-selected", t === "urls"); $("#t-search", ov).setAttribute("aria-selected", t === "search");
    $("#p-urls", ov).hidden = t !== "urls"; $("#p-search", ov).hidden = t !== "search";
  };
  $("#t-urls", ov).onclick = () => setTab("urls");
  $("#t-search", ov).onclick = () => setTab("search");
  $("#l-go", ov).onclick = (e) => busy(e.currentTarget, async () => {
    try {
      if (tab === "urls") {
        const r = await api("/api/leads/import", { method: "POST", body: { campaign_id: cid, urls: $("#urls", ov).value } });
        toast(`Added ${plural(r.added, "lead")}${r.duplicates ? `, ${r.duplicates} already known` : ""}${r.invalid ? `, ${r.invalid} not profile URLs` : ""}`, r.added ? "ok" : "");
      } else {
        const url = $("#s-url", ov).value.trim();
        if (!/linkedin\.com\/search\/results\/people/.test(url)) { $("#s-url", ov).setAttribute("aria-invalid", "true"); toast("That isn't a LinkedIn people-search URL.", "bad"); return; }
        $("#l-go", ov).lastChild.textContent = "Reading search…";
        const job = await api("/api/leads/import-search", { method: "POST", body: { campaign_id: cid, search_url: url, pages: +$("#s-pages", ov).value, max_leads: +$("#s-max", ov).value } });
        const r = await waitJob(job);
        toast(`Found ${r.found}, added ${plural(r.added, "new lead")}`, "ok");
      }
      closeModal(); done && done();
    } catch (err) { toast(err.message, "bad"); }
  });
}

// ----- leads -----
PAGES.leads = async (main, params) => {
  const [camps, m] = await Promise.all([api("/api/campaigns"), meta ? meta : api("/api/meta"), loadState()]);
  meta = m;
  const f = { campaign_id: params.get("campaign") || "", status: params.get("status") || "", reply: params.get("reply") || "", q: "" };
  const replyOptions = [["", "Any reply state"], ["any", "All replies"], ...Object.entries(meta.outcomes || {}), ["unsorted", "Not sorted yet"]];
  main.innerHTML = `
    <div class="page-head"><div><h1>Leads</h1><p>Everyone the bot will contact or has contacted.</p></div>
      ${camps.length ? `<div class="actions"><button class="btn primary" id="add-leads">${icon("upload", "sm")}Add leads</button></div>` : ""}</div>
    <div class="filters" role="search">
      <label class="sr-only" for="f-camp">Campaign</label>
      <select class="input" id="f-camp"><option value="">All campaigns</option>${camps.map((c) => `<option value="${c.id}" ${String(c.id) === f.campaign_id ? "selected" : ""}>${esc(c.name)}</option>`).join("")}</select>
      <label class="sr-only" for="f-status">Status</label>
      <select class="input" id="f-status"><option value="">All statuses</option>${meta.statuses.map((s) => `<option value="${s}" ${s === f.status ? "selected" : ""}>${STATUS_STYLE[s]?.[1] || s}</option>`).join("")}</select>
      <label class="sr-only" for="f-reply">Reply</label>
      <select class="input" id="f-reply">${replyOptions.map(([k, v]) => `<option value="${k}" ${k === f.reply ? "selected" : ""}>${esc(v)}</option>`).join("")}</select>
      <label class="sr-only" for="f-q">Search</label>
      <input class="input grow" id="f-q" type="search" placeholder="Search name, headline or URL"></div>
    <div id="leads-table"><div class="skeleton"></div></div>`;
  const load = async () => {
    const qs = new URLSearchParams(Object.entries(f).filter(([, v]) => v)).toString();
    const { leads } = await api(`/api/leads?${qs}`);
    $("#leads-table").innerHTML = leads.length ? `<p class="small muted" style="margin-bottom:8px">${plural(leads.length, "lead")}${leads.length >= 500 ? " (showing the latest 500)" : ""}</p>
      <div class="table-wrap"><table><thead><tr><th>Person</th><th>Campaign</th><th>Status</th><th>Reply</th><th>Last update</th><th>Note / error</th><th><span class="sr-only">Actions</span></th></tr></thead>
      <tbody>${leads.map((l) => `<tr>
        <td class="person-td"><a class="name-cell" href="${esc(l.profile_url)}" target="_blank" rel="noopener">${esc(l.name || l.profile_url.replace("https://www.linkedin.com/in/", "").replace(/\/$/, ""))}</a>
          <div class="sub">${esc(l.headline)}</div></td>
        <td>${esc(l.campaign)}</td>
        <td>${statusPill(l.status, l.dry)}${l.step ? `<div class="sub">${plural(l.step, "follow-up")} sent</div>` : ""}</td>
        <td class="reply-td">${replyCell(l, meta.outcomes)}</td>
        <td class="num" title="${esc(fullTime(l.updated_at))}">${timeAgo(l.updated_at)}</td>
        <td class="wrap"><div class="sub">${esc(l.error || l.note_sent || "")}</div></td>
        <td><div class="row" style="gap:4px;flex-wrap:nowrap">
          ${["new", "invited", "connected", "messaged"].includes(l.status) ? `<button class="btn ghost sm" data-act="skip" data-id="${l.id}">Skip</button>` : ""}
          ${["failed", "skipped", "stale"].includes(l.status) ? `<button class="btn ghost sm" data-act="reset" data-id="${l.id}">Retry</button>` : ""}
          ${["messaged", "connected", "invited"].includes(l.status) ? `<button class="btn ghost sm" data-act="replied" data-id="${l.id}" title="Stop the sequence">Mark replied</button>` : ""}
          <button class="btn ghost icon" data-act="delete" data-id="${l.id}" aria-label="Remove ${esc(l.name || "lead")}">${icon("trash", "sm")}</button></div></td></tr>`).join("")}</tbody></table></div>`
      : `<div class="card empty">${icon("leads")}<h3>No leads ${f.status || f.q || f.campaign_id || f.reply ?"match these filters" : "yet"}</h3>
         <p>${camps.length ? "Add LinkedIn profile URLs or import a people search into a campaign." : "Create a campaign first, then add leads to it."}</p>
         ${camps.length ? "" : `<a class="btn primary" href="#/campaigns">${icon("plus", "sm")}Create campaign</a>`}</div>`;
    $$("[data-outcome]").forEach((sel) => sel.onchange = async () => {
      try {
        await api(`/api/leads/${sel.dataset.outcome}`, { method: "PATCH", body: { action: "outcome", outcome: sel.value } });
        toast("Reply outcome saved", "ok");
      } catch (e) { toast(e.message, "bad"); }
      sel.blur(); load();
    });
    $$("[data-act]").forEach((b) => b.onclick = async () => {
      const id = b.dataset.id, act = b.dataset.act;
      if (act === "delete") {
        if (!(await confirmDialog({ title: "Remove this lead?", message: "The bot forgets this person. Nothing changes on LinkedIn.", confirm: "Remove", danger: true }))) return;
        await api(`/api/leads/${id}`, { method: "DELETE" });
      } else await api(`/api/leads/${id}`, { method: "PATCH", body: { action: act } });
      load();
    });
  };
  $("#f-camp").onchange = (e) => { f.campaign_id = e.target.value; load(); };
  $("#f-status").onchange = (e) => { f.status = e.target.value; load(); };
  $("#f-reply").onchange = (e) => { f.reply = e.target.value; load(); };
  let t; $("#f-q").oninput = (e) => { clearTimeout(t); t = setTimeout(() => { f.q = e.target.value; load(); }, 250); };
  const al = $("#add-leads");
  if (al) al.onclick = () => addLeads(+(f.campaign_id || camps[0].id), load);
  await load();
  autoRefresh(load, 10000);
};

// ----- activity -----
PAGES.activity = async (main) => {
  let type = "";
  main.innerHTML = `<div class="page-head"><div><h1>Activity</h1><p>Every action the bot took, newest first.</p></div>
    <div class="actions"><label class="sr-only" for="a-type">Type</label><select class="input" id="a-type"><option value="">All actions</option>
    ${Object.entries(ACTION_NAME).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select></div></div><div id="act"></div>`;
  const load = async () => {
    const [rows] = await Promise.all([api(`/api/activity?limit=300${type ? "&type=" + type : ""}`), loadState()]);
    $("#act").innerHTML = rows.length ? `<div class="table-wrap"><table><thead><tr><th>Time</th><th>Action</th><th>Lead</th><th>Result</th><th>Details</th></tr></thead><tbody>
      ${rows.map((a) => `<tr><td class="num" style="white-space:nowrap">${fullTime(a.ts)}</td>
        <td><span class="row" style="gap:6px;flex-wrap:nowrap">${icon(ACTION_ICON[a.type] || "info", "sm")}${ACTION_NAME[a.type] || esc(a.type)}</span></td>
        <td>${a.lead_name ? `<a href="${esc(a.profile_url)}" target="_blank" rel="noopener">${esc(a.lead_name)}</a>` : '<span class="muted">-</span>'}</td>
        <td>${actionPill(a.status)}</td><td class="wrap">${esc(a.detail)}</td></tr>`).join("")}</tbody></table></div>`
      : `<div class="card empty">${icon("activity")}<h3>Nothing yet</h3><p>Actions appear here as soon as the bot runs.</p></div>`;
  };
  $("#a-type").onchange = (e) => { type = e.target.value; load(); };
  await load();
  autoRefresh(load);
};

// ----- session -----
PAGES.session = async (main) => {
  const draw = async () => {
    const [sess] = await Promise.all([api("/api/session"), loadState()]);
    const st = sess.status;
    const statusLine = {
      ok: `Logged in as <strong>${esc(st.name)}</strong>${st.headline ? ` · <span class="muted">${esc(st.headline)}</span>` : ""}`,
      missing: "No session saved yet.",
      invalid: "LinkedIn rejected these cookies. They were probably logged out or expired; paste fresh ones.",
      challenge: "LinkedIn is asking for a security check. Open linkedin.com in your normal browser and complete it, then check again.",
      unknown: "Saved but not verified yet.",
    }[st.state] || esc(st.detail || "");
    main.innerHTML = `
      <div class="page-head"><div><h1>LinkedIn session</h1><p>The bot uses your own logged-in session, through your cookies, to act as you.</p></div></div>
      <div class="grid g-main">
        <div class="stack">
          <div class="card"><div class="card-head"><h2>Status</h2>${sessionBadge(st)}</div>
            <p>${statusLine}</p>
            ${sess.cookies.length ? `<p class="small muted mt">Cookies: ${sess.cookies.map((c) => `<code>${esc(c.name)}</code> ${esc(c.preview)}`).join(" · ")} · saved ${timeAgo(sess.saved_at)}${st.checked_at ? ` · checked ${timeAgo(st.checked_at)}` : ""}</p>` : ""}
            <div class="row mt">
              ${sess.cookies.length ? `<button class="btn" id="s-check">${icon("refresh", "sm")}Check session</button>` : ""}
              <button class="btn" id="s-capture">${icon("login", "sm")}Log in in a browser window</button>
              ${sess.cookies.length ? `<button class="btn danger" id="s-del">${icon("trash", "sm")}Remove</button>` : ""}</div></div>
          <div class="card"><div class="card-head"><h2>${sess.cookies.length ? "Replace cookies" : "Add your cookies"}</h2></div>
            <form class="stack" id="s-form">
              <div class="field"><label for="s-cookies">li_at cookie <span aria-hidden="true" style="color:var(--danger)">*</span></label>
                <textarea class="input mono" id="s-cookies" autocomplete="off" spellcheck="false" placeholder="AQEDAR…   or   li_at=…; JSESSIONID=…   or a JSON cookie export" required></textarea>
                <span class="help">Paste just the li_at value, a cookie header, or the JSON export from a cookie extension.</span></div>
              <div class="field"><label for="s-ua">Your browser's user agent (recommended)</label>
                <input class="input mono" id="s-ua" value="${esc(sess.user_agent)}" placeholder="Mozilla/5.0 (…">
                <span class="help">Using the same browser signature as where the cookie came from looks less suspicious. Get it by typing <code>navigator.userAgent</code> in that browser's console.</span></div>
              <div><button class="btn primary" type="submit" id="s-save">${icon("check", "sm")}Save and verify</button></div>
            </form></div>
        </div>
        <div class="card"><h2>How to get your li_at cookie</h2>
          <ol class="kbd-list">
            <li>Open <strong>linkedin.com</strong> in Chrome while logged in.</li>
            <li>Open DevTools (<code>⌥⌘I</code>) → <strong>Application</strong> → <strong>Cookies</strong> → <code>https://www.linkedin.com</code>.</li>
            <li>Copy the value of <code>li_at</code> (and optionally <code>JSESSIONID</code>).</li>
            <li>Paste it here and save.</li></ol>
          <div class="alert info mt">${icon("shield")}<div class="body"><strong>Stays on this computer</strong>Cookies are stored in <code>data/session.json</code> (readable only by you) and only sent to linkedin.com. Treat <code>li_at</code> like a password: anyone with it is logged in as you. Logging out of LinkedIn everywhere invalidates it.</div></div>
          <div class="alert warn">${icon("alert")}<div class="body"><strong>Account risk</strong>LinkedIn's terms don't allow automation. Keep limits low, work hours human, and stop if you see security checks.</div></div>
        </div>
      </div>`;
    const check = (btn) => busy(btn, async () => {
      try { const r = await waitJob(await api("/api/session/check", { method: "POST" })); toast(`Session works: logged in as ${r.name}`, "ok"); }
      catch (e) { toast(e.message, "bad"); }
      draw();
    });
    const c = $("#s-check"); if (c) c.onclick = (e) => check(e.currentTarget);
    $("#s-capture").onclick = (e) => busy(e.currentTarget, async () => {
      toast("A browser window opened. Log in to LinkedIn there; it closes by itself once you're in.");
      try { const r = await waitJob(await api("/api/session/capture", { method: "POST" })); toast(`Saved: logged in as ${r.name}`, "ok"); }
      catch (err) { toast(err.message, "bad"); }
      draw();
    });
    const d = $("#s-del");
    if (d) d.onclick = async () => {
      if (!(await confirmDialog({ title: "Remove the saved session?", message: "The bot stops working until you add cookies again. Your LinkedIn account isn't affected.", confirm: "Remove session", danger: true }))) return;
      await api("/api/session", { method: "DELETE" }); toast("Session removed", "ok"); draw();
    };
    $("#s-form").onsubmit = (e) => {
      e.preventDefault();
      busy($("#s-save"), async () => {
        const ta = $("#s-cookies");
        if (!ta.value.trim()) { ta.setAttribute("aria-invalid", "true"); ta.focus(); toast("Paste your li_at cookie first.", "bad"); return; }
        try {
          const job = await api("/api/session", { method: "POST", body: { cookies: ta.value, user_agent: $("#s-ua").value } });
          ta.value = "";
          toast("Saved. Checking with LinkedIn…");
          const r = await waitJob(job);
          toast(`Session works: logged in as ${r.name}`, "ok");
        } catch (err) { toast(err.message, "bad"); }
        draw();
      });
    };
  };
  await draw();
};

// ----- autopilot & settings -----
PAGES.autopilot = async (main) => {
  const [st, credits] = await Promise.all([loadState(), api("/api/credits")]);
  meta = meta || await api("/api/meta");
  const s = st.settings;
  const num = (id, label, val, help, min = 0, max = 1000) => `<div class="field"><label for="${id}">${label}</label>
    <input class="input num" id="${id}" type="number" min="${min}" max="${max}" value="${val}" required><span class="help">${help}</span></div>`;
  main.innerHTML = `
    <div class="page-head"><div><h1>Autopilot & limits</h1><p>How, when and how much the bot works on its own.</p></div>
      <div class="actions"><button class="btn primary" id="save-top">${icon("check", "sm")}Save settings</button></div></div>
    <form id="set-form" class="stack" novalidate>
      <div class="card"><div class="card-head"><h2>Mode</h2></div><div class="grid g-3">
        <label class="switch"><input type="checkbox" id="x-autopilot" ${s.autopilot ? "checked" : ""}><span class="track"></span><span>Autopilot<span class="switch-desc">Work through campaigns on its own in working hours.</span></span></label>
        <label class="switch"><input type="checkbox" id="x-dry" ${s.dry_run ? "checked" : ""}><span class="track"></span><span>Dry run<span class="switch-desc">Visit and write, but never click Send.</span></span></label>
        <label class="switch"><input type="checkbox" id="x-show" ${!s.headless ? "checked" : ""}><span class="track"></span><span>Show the browser<span class="switch-desc">Watch it work. Off = runs hidden.</span></span></label>
      </div></div>

      <div class="card"><div class="card-head"><div><h2>Working hours</h2><p>Your computer's local time. The bot only acts inside this window.</p></div></div>
        <div class="stack"><fieldset><legend class="label" style="margin-bottom:6px">Days</legend><div class="chips" id="days">
          ${DAY_NAMES.map((d, i) => `<button type="button" class="chip" aria-pressed="${s.schedule.days.includes(i)}" data-day="${i}">${d}</button>`).join("")}</div></fieldset>
        <div class="form-grid" style="max-width:420px">
          <div class="field"><label for="x-start">From</label><input class="input" type="time" id="x-start" value="${esc(s.schedule.start)}"></div>
          <div class="field"><label for="x-end">To</label><input class="input" type="time" id="x-end" value="${esc(s.schedule.end)}"></div></div></div></div>

      <div class="card"><div class="card-head"><div><h2>Daily limits</h2><p>LinkedIn restricts accounts that move too fast. Start low and raise slowly over weeks.</p></div></div>
        <div class="grid g-4">
          ${num("l-inv", "Invitations / day", s.limits.invites_per_day, "Safe: 10-20.", 0, 100)}
          ${num("l-invw", "Invitations / week", s.limits.invites_per_week, "LinkedIn caps around 100.", 0, 200)}
          ${num("l-msg", "Messages / day", s.limits.messages_per_day, "Safe: 20-40.", 0, 150)}
          ${num("l-view", "Profile views / day", s.limits.profile_views_per_day, "Every action opens a profile.", 0, 300)}
        </div>
        <div class="grid g-4 mt">
          ${num("d-min", "Min delay (seconds)", s.delay_seconds.min, "Between two actions.", 5, 3600)}
          ${num("d-max", "Max delay (seconds)", s.delay_seconds.max, "A random value in between is used.", 5, 7200)}
          ${num("n-max", "Note length limit", s.note_max_chars, "200 on free accounts, 300 on Premium.", 50, 300)}
          ${num("stale", "Give up on invitations after (days)", s.stale_after_days, "Then they're marked “No answer”.", 3, 90)}
        </div></div>

      <div class="card"><div class="card-head"><div><h2>AI writer & credits</h2><p>Claude personalizes messages for campaigns with AI on. Spending stops at your caps.</p></div>
          ${credits.available ? '<span class="pill green">API key set</span>' : '<span class="pill amber">No API key</span>'}</div>
        ${credits.available ? "" : `<div class="alert warn">${icon("alert")}<div class="body"><strong>Add an Anthropic API key to use AI</strong>Put <code>ANTHROPIC_API_KEY=…</code> in the <code>.env</code> file in the bot's folder and restart. Until then, campaigns use the plain templates.</div></div>`}
        <div class="grid g-3">
          <div class="stack">
            <div class="kpi-label">${icon("coins", "sm")}Credits left</div><div class="kpi-value">${fmtUsd(credits.remaining_usd)}</div>
            <div class="kpi-sub">${fmtUsd(credits.today_usd)} spent today · ${fmtUsd(credits.total_usd)} all time · ${plural(credits.total_calls, "call")}</div></div>
          ${num("ai-day", "Daily cap (USD)", s.ai.daily_usd_cap, "Max AI spend per day.", 0, 100)}
          ${num("ai-total", "Total credits (USD)", s.ai.total_usd_cap, "Raise this to top up credits.", 0, 10000)}
        </div>
        <div class="form-grid mt">
          <div class="field"><label for="ai-model">Model</label><select class="input" id="ai-model">
            ${meta.models.map((m) => `<option value="${m}" ${m === s.ai.model ? "selected" : ""}>${m} · $${credits.prices[m][0]}/$${credits.prices[m][1]} per M tokens</option>`).join("")}</select></div>
          <div class="field"><label for="ai-effort">Effort</label><select class="input" id="ai-effort">
            ${["low", "medium", "high"].map((e) => `<option ${e === s.ai.effort ? "selected" : ""}>${e}</option>`).join("")}</select><span class="help">Low is plenty for short messages.</span></div>
          <div class="field"><label for="ai-exh">When credits run out</label><select class="input" id="ai-exh">
            <option value="template" ${s.ai.on_exhausted === "template" ? "selected" : ""}>Keep going with plain templates</option>
            <option value="pause" ${s.ai.on_exhausted === "pause" ? "selected" : ""}>Pause autopilot</option></select></div>
          <div class="field"><label for="snd-name">Your name</label><input class="input" id="snd-name" value="${esc(s.sender.name)}" autocomplete="name"></div>
          <div class="field full"><label for="snd-pitch">What you offer and why you reach out</label>
            <textarea class="input" id="snd-pitch" placeholder="e.g. I run a small studio that builds analytics dashboards for SaaS teams; I want to meet growth leads and learn what reporting slows them down.">${esc(s.sender.pitch)}</textarea>
            <span class="help">The AI uses this to make each message relevant. It never invents facts about the recipient.</span></div>
        </div>
        ${credits.ledger.length ? `<details class="mt"><summary class="label" style="cursor:pointer">Recent AI usage</summary>
          <div class="table-wrap mt"><table><thead><tr><th>Time</th><th>Lead</th><th>Purpose</th><th>Model</th><th class="num">Tokens in/out</th><th class="num">Cost</th></tr></thead><tbody>
          ${credits.ledger.map((u) => `<tr><td class="num">${fullTime(u.ts)}</td><td>${esc(u.lead_name || "preview")}</td><td>${esc(u.purpose)}</td><td>${esc(u.model)}</td>
            <td class="num">${u.input_tokens} / ${u.output_tokens}</td><td class="num">${fmtUsd(u.cost_usd)}</td></tr>`).join("")}</tbody></table></div></details>` : ""}
      </div>

      <div class="card"><div class="card-head"><div><h2>Run in the background</h2><p>Mac only: keep the bot running whenever you're logged in, even with this tab closed. On Windows, leave the terminal window open instead.</p></div></div>
        <pre class="code-block mono">cd ${esc("linkedin-outreach-bot")} && uv run cli.py install-service</pre>
        <p class="help mt">Removes with <code>uv run cli.py uninstall-service</code>. The computer has to be awake: actions due during sleep run after it wakes, inside working hours.</p></div>

      <div class="row"><button class="btn primary" type="submit" id="save-bottom">${icon("check", "sm")}Save settings</button></div>
    </form>`;
  $$("[data-day]").forEach((b) => b.onclick = () => b.setAttribute("aria-pressed", b.getAttribute("aria-pressed") !== "true"));
  const v = (id) => +$(id).value;
  const save = (btn) => busy(btn, async () => {
    const goingLive = s.dry_run && !$("#x-dry").checked;
    if (goingLive && !(await confirmDialog({ title: "Turn off dry run?", message: "From now on the bot sends real invitations and messages from your account." + (st.dry_leads ? ` ${plural(st.dry_leads, "lead")} only progressed in dry run; reset them on the Overview page if you want them contacted for real.` : ""), confirm: "Go live" }))) return;
    const body = {
      autopilot: $("#x-autopilot").checked, dry_run: $("#x-dry").checked, headless: !$("#x-show").checked,
      schedule: { days: $$("[data-day]").filter((b) => b.getAttribute("aria-pressed") === "true").map((b) => +b.dataset.day), start: $("#x-start").value, end: $("#x-end").value },
      limits: { invites_per_day: v("#l-inv"), invites_per_week: v("#l-invw"), messages_per_day: v("#l-msg"), profile_views_per_day: v("#l-view") },
      delay_seconds: { min: v("#d-min"), max: v("#d-max") }, note_max_chars: v("#n-max"), stale_after_days: v("#stale"),
      ai: { model: $("#ai-model").value, effort: $("#ai-effort").value, daily_usd_cap: v("#ai-day"), total_usd_cap: v("#ai-total"), on_exhausted: $("#ai-exh").value },
      sender: { name: $("#snd-name").value, pitch: $("#snd-pitch").value },
    };
    if (!body.schedule.days.length) { toast("Pick at least one working day.", "bad"); return; }
    if (body.schedule.start >= body.schedule.end) { toast("Working hours: “From” must be before “To”.", "bad"); $("#x-start").focus(); return; }
    try { await api("/api/settings", { method: "PUT", body }); toast("Settings saved", "ok"); PAGES.autopilot(main); }
    catch (e) { toast(e.message, "bad"); }
  });
  $("#save-top").onclick = (e) => save(e.currentTarget);
  $("#set-form").onsubmit = (e) => { e.preventDefault(); save($("#save-bottom")); };
};

// ---------- boot -----------------------------------------------------------------------
(async () => {
  renderNav();
  try { meta = await api("/api/meta"); } catch { /* page shows its own error */ }
  route();
})();
