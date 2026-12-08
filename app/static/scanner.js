// The scanner section of the left column and the live strip. Talks to
// /api/scanner/* only; nothing is sent to the scanner except by a button.
const $ = (id) => document.getElementById(id);
const get = async (url) => {
  const res = await fetch(url);
  return { status: res.status, data: await res.json() };
};

const post = async (url, body) => {
  const res = await fetch(url, { method: "POST", body: JSON.stringify(body || {}) });
  return { status: res.status, data: await res.json() };
};

let snap = null, timer = 0, started = false, seenLast;
const live = { canvas: null, ctx: null, rows: [], width: 121, height: 0 };

// ---------- open a stored scan ----------
async function loadList() {
  const [list, current] = await Promise.all([fetch("/api/scans").then((x) => x.json()), fetch("/api/scan").then((x) => x.json())]);
  const sel = $("scan-list");
  sel.replaceChildren();
  for (const s of list) {
    const o = document.createElement("option");
    o.value = s.name;
    o.textContent = `${s.name} (${s.lines} lines)`;
    sel.append(o);
  }
  if (current.name) sel.value = current.name;
  $("open-scan").disabled = !list.length;
}
$("open-scan").onclick = async () => {
  if (!$("scan-list").value) return;
  await post("/api/open", { name: $("scan-list").value });
  location.reload();
};

// ---------- the buttons ----------
const mirror = () => $("sc-side").value === "up";
async function press(name, body) {
  const { data } = await post(`/api/scanner/${name}`, body);
  apply(data);
  schedule(true);
}
$("sc-connect").onclick = () => { started = true; press("connect"); };
$("sc-start").onclick = () => { $("sc-confirm").hidden = false; };
$("sc-no").onclick = () => { $("sc-confirm").hidden = true; };
$("sc-yes").onclick = () => { $("sc-confirm").hidden = true; press("start"); };
$("sc-load").onclick = () => press("load");
$("sc-scan").onclick = () => {
  resetLive();
  press("scan", { dpi: +$("sc-dpi").value, exposure: +$("sc-exposure").value, mirror: mirror(), sensor_speed: +$("sc-width").value });
};
$("sc-cancel").onclick = () => press("cancel");
$("sc-eject").onclick = () => press("eject");
$("sc-dpi").onchange = syncOptions;
$("sc-side").onchange = redrawLive;

function syncOptions() {
  if ($("sc-dpi").value === "300") $("sc-exposure").value = "1";
  $("sc-exposure").disabled = !!snap?.busy || $("sc-dpi").value === "300";
  if ($("sc-dpi").value === "300") $("sc-width").value = "2";  // the wide pass is for 3600 and 7200 dpi
  $("sc-width").disabled = !!snap?.busy || $("sc-dpi").value === "300";
}

// ---------- the state ----------
function apply(s) {
  const before = snap;
  snap = s;
  if (seenLast === undefined) seenLast = s.last_scan;
  const busy = s.busy;
  const status = $("sc-status");
  status.replaceChildren();
  const head = document.createElement("div");
  head.textContent = `${s.model || "OpticFilm 135"}: ${s.connected ? "connected" : "not connected"}${busy ? ` (${busy}...)` : ""}`;
  status.append(head);
  const msg = document.createElement("div");
  msg.textContent = s.message || "";
  status.append(msg);
  if (s.error) {
    const e = document.createElement("div");
    e.className = "err";
    e.textContent = s.error.text;
    status.append(e);
  }
  const p = s.pass;
  $("sc-progress").textContent = p && p.total ? `${Math.floor((100 * p.got) / p.total)} %, ${p.got} of ${p.total} lines, ${p.seconds} s` : "";
  for (const id of ["connect", "start", "load", "scan", "eject"]) $(`sc-${id}`).disabled = !!busy;
  $("sc-cancel").disabled = !(busy === "load" || busy === "scan");
  for (const id of ["sc-dpi", "sc-side", "sc-width"]) $(id).disabled = !!busy;
  syncOptions();
  if (busy === "load") msg.textContent = "Push the holder in until it stops.";
  if (p && p.of_rows) { showLive(); pullRows(); }
  else if (busy !== "scan" && p === null) hideLive();
  if (!busy && before?.busy === "scan" && s.last_scan && s.last_scan !== seenLast && !s.error) {
    seenLast = s.last_scan;
    pullRows().then(() => post("/api/open", { name: s.last_scan.split("/").pop() })).then(() => location.reload());
  }
}

function schedule(force) {
  clearTimeout(timer);
  if (!force && !started && !snap?.connected && !snap?.busy) return;  // before the first Connect the page asks nothing
  timer = setTimeout(poll, snap?.busy ? 500 : 3000);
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
