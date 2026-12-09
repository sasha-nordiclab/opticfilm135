// The scanner section of the left column and the live strip. Talks to
// /api/scanner/* only; nothing is sent to the scanner except by a button.
import { pref, setPref } from "./prefs.js";

const $ = (id) => document.getElementById(id);
const get = async (url) => {
  const res = await fetch(url);
  return { status: res.status, data: await res.json() };
};

const post = async (url, body) => {
  const res = await fetch(url, { method: "POST", body: JSON.stringify(body || {}) });
  return { status: res.status, data: await res.json() };
};

let snap = null, timer = 0, started = false, seenLast, opened = null;
const live = { canvas: null, ctx: null, rows: [], width: 121, height: 0 };

// ---------- open a stored scan ----------
async function loadList() {
  const [list, current] = await Promise.all([fetch("/api/scans").then((x) => x.json()), fetch("/api/scan").then((x) => x.json())]);
  const sel = $("scan-list");
  sel.replaceChildren();
  for (const s of list) {
    const o = document.createElement("option");
    o.value = s.name;
    o.textContent = s.label || `${s.name} (${s.lines} lines)`;
    o.title = s.name;
    sel.append(o);
  }
  if (current.name) {
    if (current.elsewhere) {  // a folder that is not in the scans folder: one more entry, the full path in the note
      const o = document.createElement("option");
      o.value = `path:${current.path}`;
      o.textContent = `${current.name} (elsewhere)`;
      o.title = current.where;
      sel.prepend(o);
      $("scan-folder").textContent = `This scan: ${current.where}`;
    }
    sel.value = current.elsewhere ? `path:${current.path}` : current.name;
    opened = current.elsewhere ? { path: current.path } : { name: current.name };
    $("sc-side").value = current.mirror ? "up" : "down";  // the select shows the side of the picture on screen
  }
  $("open-scan").disabled = !list.length;
}
async function openChosen() {
  const v = $("scan-list").value;
  if (!v || v.startsWith("path:")) return;
  await post("/api/open", { name: v });
  location.reload();
}
$("open-scan").onclick = openChosen;
$("scan-list").onchange = () => { if ($("scan-list").value !== (opened?.name ?? `path:${opened?.path}`)) openChosen(); };
// Any folder with a pass.raw: the server asks macOS for it. A cancelled dialog changes nothing.
$("open-folder").onclick = async () => {
  const { status, data } = await post("/api/open-folder");
  if (data.cancelled) return;
  if (status >= 400) { $("scan-folder").textContent = data.error || "Could not open that folder"; return; }
  location.reload();
};
// Where the scans are kept, and a button that shows the folder in the Finder (macOS).
fetch("/api/scans/folder").then((x) => x.json()).then((f) => {
  if (!$("scan-folder").textContent) $("scan-folder").textContent = `Kept in ${f.path}`;
  $("reveal-scans").hidden = !f.reveal;
}).catch(() => {});
$("reveal-scans").onclick = () => post("/api/reveal");

// ---------- the buttons ----------
const mirror = () => $("sc-side").value === "up";
async function press(name, body) {
  const { data } = await post(`/api/scanner/${name}`, body);
  apply(data);
  schedule(true);
}
// Connect does everything up to a loaded holder: the server reads the state of the scanner and runs
// what can follow (the cold start, then the wait for the holder); from any other state it sends nothing.
$("sc-connect").onclick = () => { started = true; press("prepare"); };
$("sc-scan").onclick = () => {
  resetLive();
  press("scan", { dpi: +$("sc-dpi").value, exposure: +$("sc-exposure").value, mirror: mirror(), sensor_speed: +$("sc-width").value });
};
// A quick look at the strip: the 300 dpi pass with the vendor's exposure (about 20 s). The holder stays inside.
$("sc-preview").onclick = () => {
  resetLive();
  press("scan", { dpi: 300, exposure: 1, mirror: mirror(), sensor_speed: 2 });
};
$("sc-cancel").onclick = () => press("cancel");
$("sc-eject").onclick = () => press("eject");

// The person's choices are the defaults from then on: kept with the other choices, put back on load. Below 3600 dpi
// the page shows exposure 1 and width 5184 without touching what is kept.
const FIELDS = { dpi: "sc-dpi", exposure: "sc-exposure", width: "sc-width", side: "sc-side" };
const kept = { ...pref("scanner", {}) };
for (const [key, id] of Object.entries(FIELDS)) {
  if (kept[key] != null && [...$(id).options].some((o) => o.value === String(kept[key]))) $(id).value = String(kept[key]);
}
for (const [key, id] of Object.entries(FIELDS)) {
  $(id).addEventListener("change", () => {
    if (forced() && (key === "exposure" || key === "width")) return;  // the page set it, not the person
    kept[key] = $(id).value;
    setPref("scanner", { ...kept });
  });
}
$("sc-dpi").onchange = syncOptions;

// What the three free buttons on the scanner do (its Eject button always ejects); set in the settings window.
const BUTTON_DEFAULTS = { positive: "preview", negative: "scan", custom: "none" };
const buttonActions = () => ({ ...BUTTON_DEFAULTS, ...pref("buttons", {}) });
for (const name of Object.keys(BUTTON_DEFAULTS)) {
  const select = $(`sc-button-${name}`);
  select.value = buttonActions()[name];
  select.onchange = () => setPref("buttons", { ...buttonActions(), [name]: select.value });
}
// The film side turns the opened scan over at once (the server keeps it in the scan's scan.json); during a
// pass it only turns the live strip.
$("sc-side").onchange = async () => {
  redrawLive();
  if (!opened || snap?.busy) return;
  await post("/api/open", { ...opened, mirror: mirror() });
  location.reload();
};

const forced = () => +$("sc-dpi").value < 3600;  // the fast passes run with the vendor's exposure and width
function syncOptions() {
  const low = forced();
  $("sc-exposure").value = low ? "1" : String(kept.exposure ?? "2");
  $("sc-exposure").disabled = !!snap?.busy || low;
  $("sc-width").value = low ? "2" : String(kept.width ?? "2");  // the wide pass is for 3600 and 7200 dpi
  $("sc-width").disabled = !!snap?.busy || low;
}
syncOptions();

// ---------- the state ----------
let seenButton;  // the serial of the last press handled; the first snapshot only sets it
function apply(s) {
  const before = snap;
  snap = s;
  window.dispatchEvent(new CustomEvent("optiscan:snapshot", { detail: s }));
  if (seenLast === undefined) seenLast = s.last_scan;
  const busy = s.busy;
  const status = $("sc-status");
  status.replaceChildren();
  // two answers, yes or no, then at most one short line: what is going on, or what went wrong
  const yn = (v) => (v === true ? ["Yes", "yes"] : v === false ? ["No", "no"] : ["?", ""]);
  for (const [label, v] of [["Connected", !!s.connected], ["Holder in", s.connected ? s.holder : s.holder === false ? false : null]]) {
    const row = document.createElement("div"), [text, cls] = yn(v);
    row.className = "yn";
    row.innerHTML = `<span>${label}</span><b class="${cls}">${text}</b>`;
    status.append(row);
  }
  const line = s.error ? s.error.text : s.message;
  if (line) {
    const msg = document.createElement("div");
    msg.className = s.error ? "err" : "note";
    msg.textContent = line;
    status.append(msg);
  }
  const p = s.pass;
  $("sc-progress").textContent = p && p.total ? `${Math.floor((100 * p.got) / p.total)} %, ${p.got} of ${p.total} lines, ${p.seconds} s` : "";
  for (const id of ["connect", "preview", "scan", "eject"]) $(`sc-${id}`).disabled = !!busy;
  $("sc-cancel").disabled = !(busy === "load" || busy === "prepare" || busy === "scan" || busy === "calibrate");
  for (const id of ["sc-dpi", "sc-side", "sc-width"]) $(id).disabled = !!busy;
  syncOptions();
  if (p && p.of_rows) { showLive(); pullRows(); }
  else if (busy !== "scan" && p === null) hideLive();
  // a button on the scanner: the same as the page's own button, with the options the page shows
  const pressed = s.button?.serial ?? 0;
  if (seenButton !== undefined && pressed !== seenButton && !busy) {
    const action = s.button.name === "eject" ? "eject" : buttonActions()[s.button.name];
    const b = $({ eject: "sc-eject", preview: "sc-preview", scan: "sc-scan" }[action] || "");
    if (b && !b.disabled) setTimeout(() => b.click());
  }
  seenButton = pressed;
  if (!busy && before?.busy === "scan" && s.last_scan && s.last_scan !== seenLast && !s.error) {
    seenLast = s.last_scan;
    pullRows().then(() => post("/api/open", { name: s.last_scan.split("/").pop() })).then(() => location.reload());
  }
}

function schedule(force) {
  clearTimeout(timer);
  if (!force && !started && !snap?.connected && !snap?.busy) return;  // before the first Connect the page asks nothing
  timer = setTimeout(poll, snap?.busy || snap?.holder ? 500 : 3000);  // with a holder in, the scanner's buttons are listened to
}
async function poll() {
  try {
    apply((await get("/api/scanner")).data);
  } catch (e) { /* the server is gone; try again */ }
  schedule(true);
}

// ---------- the live strip: the raw rows as the sensor gives them ----------
function showLive() {
  if (!live.canvas) {
    live.canvas = document.createElement("canvas");
    live.canvas.id = "live";
    live.ctx = live.canvas.getContext("2d");
  }
  const box = $("strip-box");
  if (!live.canvas.isConnected) box.append(live.canvas);
  $("strip-img").style.display = "none";
  box.querySelectorAll(".win").forEach((w) => (w.style.display = "none"));
  const h = snap.pass.of_rows;
  if (live.height !== h) {
    live.height = h;
    live.canvas.width = live.width;
    live.canvas.height = h;
    redrawLive();
  }
}
function hideLive() {
  live.canvas?.remove();
  $("strip-img").style.display = "";
  $("strip-box").querySelectorAll(".win").forEach((w) => (w.style.display = ""));
}
function resetLive() {
  live.rows = [];
  live.height = 0;
}
window.addEventListener("optiscan:reset-live", resetLive);

let pulling = null;
function pullRows() {
  if (pulling) return pulling;
  pulling = (async () => {
    try {
      const res = await fetch(`/api/scanner/strip?since=${live.rows.length}`);
      const first = +res.headers.get("X-First"), n = +res.headers.get("X-Rows");
      live.width = +res.headers.get("X-Width") || live.width;
      const all = new Uint16Array(await res.arrayBuffer());
      if (first !== live.rows.length || !n) return;
      const per = live.width * 3;
      for (let i = 0; i < n; i++) live.rows.push(all.subarray(i * per, (i + 1) * per));
      paint(first, live.rows.length);
    } finally { pulling = null; }
  })();
  return pulling;
}

// Raw value / 65535 with a plain display gamma of 1/2.2: no inversion, no normalisation.
const LUT = Uint8ClampedArray.from({ length: 65536 }, (_, v) => 255 * Math.pow(v / 65535, 1 / 2.2));
function paint(from, to) {
  if (!live.ctx || !live.height) return;
  const w = live.width, flip = mirror();
  const img = live.ctx.createImageData(w, to - from);
  for (let y = from; y < to; y++) {
    const row = live.rows[y];
    for (let x = 0; x < w; x++) {
      const src = (flip ? w - 1 - x : x) * 3, o = ((y - from) * w + x) * 4;
      img.data[o] = LUT[row[src]]; img.data[o + 1] = LUT[row[src + 1]]; img.data[o + 2] = LUT[row[src + 2]]; img.data[o + 3] = 255;
    }
  }
  live.ctx.putImageData(img, 0, from);
}
function redrawLive() {
  if (!live.ctx || !live.height) return;
  live.ctx.fillStyle = "#1a1a1a";  // the part not yet scanned
  live.ctx.fillRect(0, 0, live.width, live.height);
  if (live.rows.length) paint(0, live.rows.length);
}

// ---------- start: one look at what the server stored; no scanner access ----------
loadList().catch(() => {});
get("/api/scanner").then(({ data }) => { apply(data); schedule(false); }).catch(() => {});
