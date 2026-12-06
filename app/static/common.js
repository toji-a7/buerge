// Shared by all pages. Everything that comes from the server or from other
// visitors goes into the page with textContent, never innerHTML.

const API = "/api/v1";
const $ = id => document.getElementById(id);

function el(tag, text, className) {
  const e = document.createElement(tag);
  if (text !== undefined && text !== null) e.textContent = String(text);
  if (className) e.className = className;
  return e;
}

function append(parent, ...children) {
  for (const c of children.flat(Infinity)) {
    if (c === undefined || c === null || c === "") continue;
    parent.append(c instanceof Node ? c : String(c));
  }
  return parent;
}

// A table row. A cell is text, a node, a list of those, or {content, cls}.
function row(cells) {
  const tr = document.createElement("tr");
  for (const c of cells) {
    const td = document.createElement("td");
    if (c && typeof c === "object" && !(c instanceof Node) && !Array.isArray(c)) {
      if (c.cls) td.className = c.cls;
      append(td, c.content);
    } else {
      append(td, c);
    }
    tr.append(td);
  }
  return tr;
}

function button(label, onClick, className = "btn btn-sm", iconName) {
  const b = el("button", null, className);
  b.type = "button";
  if (iconName) b.append(icon(iconName));
  b.append(label);
  b.addEventListener("click", onClick);
  return b;
}

// Icons from Lucide (ISC license, see /static/icons/LICENSE-lucide.txt),
// copied as shapes so they can be built without innerHTML.
const ICONS = {
  check: [["path", { d: "M20 6 9 17l-5-5" }]],
  x: [["path", { d: "M18 6 6 18" }], ["path", { d: "m6 6 12 12" }]],
  minus: [["path", { d: "M5 12h14" }]],
  clock: [["circle", { cx: 12, cy: 12, r: 10 }], ["path", { d: "M12 6v6l4 2" }]],
  alert: [["circle", { cx: 12, cy: 12, r: 10 }], ["line", { x1: 12, x2: 12, y1: 8, y2: 12 }],
    ["line", { x1: 12, x2: 12.01, y1: 16, y2: 16 }]],
  ban: [["circle", { cx: 12, cy: 12, r: 10 }], ["path", { d: "M4.929 4.929 19.07 19.071" }]],
  copy: [["rect", { width: 14, height: 14, x: 8, y: 8, rx: 2, ry: 2 }],
    ["path", { d: "M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2" }]],
  chevronDown: [["path", { d: "m6 9 6 6 6-6" }]],
  arrowRight: [["path", { d: "M5 12h14" }], ["path", { d: "m12 5 7 7-7 7" }]],
  externalLink: [["path", { d: "M15 3h6v6" }], ["path", { d: "M10 14 21 3" }],
    ["path", { d: "M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" }]],
};

function icon(name, className) {
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  const attrs = {
    viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": 2,
    "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true",
    class: "icon" + (className ? " " + className : ""),
  };
  for (const [k, v] of Object.entries(attrs)) svg.setAttribute(k, v);
  for (const [tag, shapeAttrs] of ICONS[name] || []) {
    const s = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(shapeAttrs)) s.setAttribute(k, v);
    svg.append(s);
  }
  return svg;
}

const money = n => Number(n || 0).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const time = iso => iso ? new Date(iso).toLocaleTimeString("en-GB") : "";
const dateTime = iso => iso ? new Date(iso).toLocaleString("en-GB", {
  day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
}) : "";
// 3f9a…c21e
const short = (s, head = 4, tail = 4) => !s ? "" : s.length <= head + tail + 1 ? s
  : `${s.slice(0, head)}…${tail ? s.slice(-tail) : ""}`;
const mono = (text, cls = "") => el("span", text, ("mono " + cls).trim());

function tag(content, kind) {
  const t = el("span", null, "tag " + kind);
  t.append(append(el("span"), content));
  return t;
}

function left(iso) {
  const s = Math.max(0, Math.round((new Date(iso) - Date.now()) / 1000));
  return s >= 60 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${s} s`;
}

// A ticking "3 min 12 s" that updates itself, so tables don't have to be
// redrawn every second.
function countdown(iso) {
  const s = el("span", left(iso), "num");
  s.dataset.deadline = iso;
  return s;
}
setInterval(() => {
  for (const s of document.querySelectorAll("[data-deadline]")) s.textContent = left(s.dataset.deadline);
}, 1000);

// Polling redraws a table only when its data changed. Redrawing every few
// seconds would swap the buttons out from under a click.
const drawn = {};
function draw(id, data, toRow, emptyText = "Nothing here yet.") {
  const key = JSON.stringify(data);
  if (drawn[id] === key) return;
  drawn[id] = key;
  const body = $(id);
  if (!data.length) {
    const td = el("td", emptyText, "empty");
    td.colSpan = body.closest("table").querySelectorAll("thead th").length || 1;
    const tr = document.createElement("tr");
    tr.append(td);
    body.replaceChildren(tr);
    return;
  }
  body.replaceChildren(...data.map(toRow));
}

// Polls only while the tab is visible, and catches up as soon as it is again.
function poll(fn, ms = 12000) {
  let timer = null;
  const start = () => {
    clearInterval(timer);
    timer = setInterval(() => { if (document.visibilityState === "visible") fn(); }, ms);
  };
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") { fn(); start(); }
  });
  start();
}

async function api(path, opt = {}) {
  const { key, ...rest } = opt;
  const headers = { "Content-Type": "application/json" };
  if (key) headers.Authorization = "Bearer " + key;
  const r = await fetch(API + path, { ...rest, headers });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) {
    const detail = d.detail;
    const msg = typeof detail === "string" ? detail
      : detail && detail.reason ? detail.reason
      : Array.isArray(detail) ? detail.map(x => x.msg).join(", ")
      : r.statusText || `HTTP ${r.status}`;
    const err = new Error(msg);
    err.status = r.status;
    err.data = d;
    throw err;
  }
  return d;
}

// Accounts are {id, key} in localStorage. Older versions stored a bare id,
// which no longer works without the key, so that is thrown away.
function stored(name) {
  let v = null;
  try { v = JSON.parse(localStorage.getItem(name) || "null"); } catch { v = null; }
  if (v && typeof v === "object" && v.id && v.key) return v;
  localStorage.removeItem(name);
  return null;
}

let CONFIG = {};
async function loadConfig() {
  CONFIG = await api("/config");
  if (CONFIG.banner && !document.querySelector(".demo-bar")) {
    document.body.prepend(el("div", CONFIG.banner, "demo-bar"));
  }
  for (const a of document.querySelectorAll("[data-repo]")) {
    if (CONFIG.repo_url) a.href = CONFIG.repo_url;
    else a.hidden = true;
  }
  return CONFIG;
}

function copyButton(getText, label = "Copy") {
  const b = button(label, async () => {
    try {
      await navigator.clipboard.writeText(getText());
      b.lastChild.textContent = "Copied";
    } catch {
      b.lastChild.textContent = "Copy failed";
    }
    setTimeout(() => { b.lastChild.textContent = label; }, 1500);
  }, "btn btn-sm", "copy");
  return b;
}

// --- Seals -----------------------------------------------------------------

function b64urlJson(part) {
  try {
    const b64 = part.replace(/-/g, "+").replace(/_/g, "/");
    const bin = atob(b64 + "=".repeat((4 - b64.length % 4) % 4));
    const bytes = Uint8Array.from(bin, c => c.charCodeAt(0));
    return JSON.parse(new TextDecoder().decode(bytes));
  } catch {
    return null;
  }
}
const b64urlBytes = part => Math.floor(part.length * 3 / 4);

function sealScheme(header, parts) {
  if (!header) return "unknown";
  if (header.pq && parts.length === 4) return "hybrid";
  if (header.alg === "ML-DSA-65") return "pq-only";
  if (header.alg === "EdDSA") return "classic";
  return header.alg || "unknown";
}

function claimValue(k, v) {
  if ((k === "iat" || k === "exp" || k === "nbf") && typeof v === "number") {
    return [String(v), el("span", dateTime(new Date(v * 1000).toISOString()), "muted")];
  }
  if (v && typeof v === "object") {
    return Object.entries(v).map(([a, b], i) =>
      [i ? el("br") : null, el("span", a + " ", "muted"), typeof b === "object" ? JSON.stringify(b) : String(b)]);
  }
  return String(v);
}

function kvList(obj) {
  const dl = el("dl", null, "kv");
  for (const [k, v] of Object.entries(obj || {})) {
    dl.append(el("dt", k), append(el("dd"), claimValue(k, v)));
  }
  return dl;
}

// The four parts with their colours: header · payload · Ed25519 · ML-DSA-65.
function partNames(scheme) {
  if (scheme === "hybrid") return [["header", "p-header"], ["payload", "p-payload"], ["Ed25519", "p-ed"], ["ML-DSA-65", "p-pq"]];
  if (scheme === "pq-only") return [["header", "p-header"], ["payload", "p-payload"], ["ML-DSA-65", "p-pq"]];
  return [["header", "p-header"], ["payload", "p-payload"], ["Ed25519", "p-ed"]];
}

function fullToken(parts, names) {
  const pre = el("pre", null, "seal-full");
  parts.forEach((p, i) => {
    if (i) pre.append(el("span", ".", "dot"));
    pre.append(el("span", p, (names[i] || ["", ""])[1]));
  });
  return pre;
}

// A seal is about 5 KB of base64. Show it collapsed with a way to copy or open
// it, and decoded underneath, like jwt.io does.
function sealView(token) {
  const parts = token.split(".");
  const header = b64urlJson(parts[0]);
  const claims = parts.length > 1 ? b64urlJson(parts[1]) : null;
  const scheme = sealScheme(header, parts);
  const names = partNames(scheme);
  const box = el("div", null, "seal");

  const bar = el("div", null, "seal-bar");
  const preview = el("div", null, "seal-preview");
  preview.title = "Seal";
  append(preview,
    el("span", token.slice(0, 22), "p-header"),
    el("span", "…", "dots"),
    el("span", token.slice(-10), names[names.length - 1][1]));
  const full = fullToken(parts, names);
  full.hidden = true;
  const toggle = button("Show full", () => {
    full.hidden = !full.hidden;
    toggle.lastChild.textContent = full.hidden ? "Show full" : "Hide";
    toggle.setAttribute("aria-expanded", String(!full.hidden));
  }, "btn btn-sm btn-ghost", "chevronDown");
  toggle.setAttribute("aria-expanded", "false");
  append(bar, preview, el("span", `${(token.length / 1000).toFixed(1)} KB · ${scheme}`, "seal-size"),
    copyButton(() => token), toggle);
  box.append(bar, full);

  const legend = el("div", null, "seal-legend");
  names.forEach(([name, cls], i) => {
    if (!parts[i]) return;
    const s = el("span", null, cls);
    s.append(el("i"), name, el("span", `${b64urlBytes(parts[i]).toLocaleString("en-US")} B`, "mono muted"));
    legend.append(s);
  });
  box.append(legend);

  if (header || claims) {
    const grid = el("div", null, "seal-parts");
    const h = el("section");
    h.append(el("h4", "Header", "p-header"), kvList(header));
    const c = el("section");
    c.append(el("h4", "Claims", "p-payload"), kvList(claims));
    grid.append(h, c);
    box.append(grid);
  }
  return box;
}

// Errors are shown on the page; keep them out of the console.
window.addEventListener("unhandledrejection", e => e.preventDefault());
