import { selfCheck } from "./check.js";
import { createRenderer } from "./gl.js";
import { clean, displayed, geometry, hitSector, normalizeCmy, PATCH_SIZE, sectorLabel, sectorSettings, sourceUv } from "./ring.js";

const $ = (id) => document.getElementById(id);
const canvas = $("gl");
const STEPS = [2.5, 5, 10, 20];
const state = { scan: null, frame: 1, settings: {}, mode: "colour", step: 10, wheel: true, whole: true, hover: -1, lod: -1 };
const textures = new Map(); // frame number -> {tex, promise}
let renderer, geom, redrawPending = false, saveTimer = 0, version = Date.now();
const dirty = new Set();

const json = (url, init) => fetch(url, init).then((r) => r.json());
const cur = () => state.settings[state.frame];
const frameInfo = () => state.scan.frames[state.frame - 1];
const sectors = () => state.scan.sectors[state.mode];

// ---------- drawing: only when something changed ----------
function requestRedraw() {
  if (redrawPending) return;
  redrawPending = true;
  requestAnimationFrame(() => { redrawPending = false; draw(); });
}

function draw() {
  if (!state.scan || !state.scan.ready) return;
  const entry = textures.get(state.frame);
  if (!entry || !entry.tex) return;
  const t0 = performance.now();
  const dpr = canvas.width / canvas.clientWidth;
  const s = cur(), info = frameInfo(), scan = state.scan;
  const [dw, dh] = displayed(info, s.rotation);
  const n = sectors().length;
  geom = geometry(canvas.clientWidth, canvas.clientHeight, dw, dh, state.wheel, n, s.patch, state.whole);
  const cmy = new Float32Array(27), br = new Float32Array(9), con = new Float32Array(9);
  const put = (i, o) => { cmy.set(o.cmy, i * 3); br[i] = o.brightness; con[i] = o.contrast; };
  sectors().forEach((sec, k) => put(k, sectorSettings(s, sec, state.step)));
  put(8, s);
  const f = geom.frame;
  const [u0, v0] = sourceUv(s.rotation, 0, 0);
  const [ux, vx] = sourceUv(s.rotation, 1 / f.w, 0), [uy, vy] = sourceUv(s.rotation, 0, 1 / f.h);
  renderer.draw({
    tex: entry.tex, c: geom.c.map((v) => v * dpr), frame: { x: f.x * dpr, y: f.y * dpr, w: f.w * dpr, h: f.h * dpr },
    dx: [(ux - u0) / dpr, (vx - v0) / dpr], dy: [(uy - u0) / dpr, (vy - v0) / dpr],
    r0: geom.r0 * dpr, R: geom.R * dpr, gap: geom.gap * dpr, lod: state.lod, px: dpr, fill: state.whole ? 1 : 0, n, rot: s.rotation, ring: state.wheel,
    hover: state.hover, cmy, br, con, sat: s.saturation, exposure: scan.strip.exposure, black: info.black, white: info.white,
    pivot: info.pivot, range: scan.strip.range, purity: scan.strip.purity,
  });
  updateLabels();
  state.lastDraw = performance.now() - t0;
}

function resize() {
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = Math.round(canvas.clientWidth * dpr);
  canvas.height = Math.round(canvas.clientHeight * dpr);
  requestRedraw();
}

// ---------- labels over the canvas ----------
let labelEls = [];
function buildLabels() {
  $("labels").replaceChildren();
  labelEls = sectors().map(() => {
    const el = document.createElement("div");
    el.className = "lab";
    $("labels").append(el);
    return el;
  });
}
function updateLabels() {
  labelEls.forEach((el, k) => {
    el.style.display = state.wheel ? "" : "none";
    if (!state.wheel) return;
    const sec = sectors()[k];
    const text = sectorLabel(sectorSettings(cur(), sec, state.step), sec, state.mode);
    if (el.dataset.text !== text) {
      el.dataset.text = text;
      const [name, ...values] = text.split(" · ");
      const b = document.createElement("b"), v = document.createElement("span");
      b.textContent = name;
      v.textContent = values.join(" · ");
      el.replaceChildren(b, v);
      el.dataset.w = el.offsetWidth;
      el.dataset.h = el.offsetHeight;
    }
    // inside the sector, against its rim
    const a = (sec.angle * Math.PI) / 180, cx = Math.cos(a), cy = -Math.sin(a);
    const r = geom.R - 8 - (el.dataset.w / 2) * Math.abs(cx) - (el.dataset.h / 2) * Math.abs(cy);
    el.style.left = `${geom.c[0] + r * cx}px`;
    el.style.top = `${geom.c[1] + r * cy}px`;
  });
}

// ---------- textures: the density with a mip chain, the last few frames kept ----------
function loadFrame(n) {
  let entry = textures.get(n);
  if (entry) { textures.delete(n); textures.set(n, entry); return entry.promise; }
  entry = { tex: null };
  entry.promise = Promise.all([0, 1, 2, 3].map((level) =>
    fetch(`/api/frame/${n}/density?level=${level}`).then(async (r) => {
      const w = +r.headers.get("X-Width"), h = +r.headers.get("X-Height");
      const u16 = new Uint16Array(await r.arrayBuffer());
      const data = new Float32Array(u16.length);
      for (let i = 0; i < u16.length; i++) data[i] = u16[i] / 65535;
      return { w, h, data };
    }))).then((levels) => { entry.tex = renderer.makeTexture(levels); return entry; });
  textures.set(n, entry);
  while (textures.size > 4) {
    const [old, e] = textures.entries().next().value;
    if (old === state.frame) break;
    textures.delete(old);
    if (e.tex) renderer.free(e.tex);
  }
  return entry.promise;
}

async function show(n) {
  n = Math.min(state.scan.frames.length, Math.max(1, n));
  state.frame = n;
  $("message").textContent = textures.get(n)?.tex ? "" : "Loading frame…";
  updateUi();
  await loadFrame(n);
  if (state.frame !== n) return;
  $("message").textContent = "";
  requestRedraw();
  for (const m of [n + 1, n - 1]) if (m >= 1 && m <= state.scan.frames.length) loadFrame(m);
}

// ---------- settings, saved by themselves ----------
function changed(flush = false) {
  state.settings[state.frame] = clean(cur());
  dirty.add(state.frame);
  $("saved").textContent = "Saving…";
  clearTimeout(saveTimer);
  saveTimer = setTimeout(save, flush ? 0 : 400);
  updateUi();
  requestRedraw();
}

async function save() {
  const todo = [...dirty];
  dirty.clear();
  await Promise.all(todo.map((n) => fetch(`/api/frame/${n}/settings`, { method: "PUT", body: JSON.stringify(state.settings[n]) })));
  if (!dirty.size) $("saved").textContent = "Saved";
  version = Date.now();
  for (const n of todo) refreshThumb(n);
}

function refreshThumb(n) {
  const src = `/api/frame/${n}/thumb.jpg?v=${version}`;
  const card = document.querySelector(`.card[data-n="${n}"] img`);
  if (card) card.src = src;
  if (n === state.frame) $("nav-img").src = src;
}

// ---------- controls ----------
function updateUi() {
  const s = cur();
  $("frame-title").textContent = `Frame ${state.frame}`;
  for (const k of ["brightness", "contrast", "saturation"]) {
    $(k).value = s[k];
    $(k).nextElementSibling.textContent = k === "brightness" ? String(Math.round(s[k])) : s[k].toFixed(2);
  }
  document.querySelectorAll("#pack .f b").forEach((b, i) => { b.textContent = `${"CMY"[i]} ${+s.cmy[i].toFixed(2)}`; });
  document.querySelectorAll("#step button").forEach((b) => b.classList.toggle("on", +b.dataset.v === state.step));
  document.querySelectorAll("#mode button").forEach((b) => b.classList.toggle("on", b.dataset.v === state.mode));
  document.querySelectorAll("#wheel button").forEach((b) => b.classList.toggle("on", (b.dataset.v === "1") === state.wheel));
  document.querySelectorAll("#fill button").forEach((b) => b.classList.toggle("on", (b.dataset.v === "1") === state.whole));
  document.querySelectorAll(".win, .card").forEach((el) => el.classList.toggle("on", +el.dataset.n === state.frame));
  document.querySelector(`.card[data-n="${state.frame}"]`)?.scrollIntoView({ block: "nearest", inline: "nearest" });
  updateNavigator();
}

function buildControls() {
  for (const k of ["brightness", "contrast", "saturation"]) {
    $(k).addEventListener("input", () => { cur()[k] = +$(k).value; changed(); });
    $(k).addEventListener("change", () => $(k).blur());
  }
  const pack = $("pack");
  [0, 1, 2].forEach((i) => {
    if (i) pack.insertAdjacentHTML("beforeend", '<span class="dot">·</span>');
    const f = document.createElement("span");
    f.className = "f";
    f.innerHTML = `<button title="Less ${"CMY"[i]}">−</button><b></b><button title="More ${"CMY"[i]}">+</button>`;
    const bump = (d) => { const s = cur(); s.cmy[i] += d * state.step; s.cmy = normalizeCmy(s.cmy); changed(); };
    f.children[0].onclick = () => bump(-1);
    f.children[2].onclick = () => bump(1);
    pack.append(f);
  });
  for (const v of STEPS) {
    const b = document.createElement("button");
    b.textContent = v; b.dataset.v = v;
    b.onclick = () => { state.step = v; updateUi(); requestRedraw(); };
    $("step").append(b);
  }
  document.querySelectorAll("#mode button").forEach((b) => (b.onclick = () => { state.mode = b.dataset.v; state.hover = -1; buildLabels(); updateUi(); requestRedraw(); }));
  document.querySelectorAll("#fill button").forEach((b) => (b.onclick = () => { state.whole = b.dataset.v === "1"; updateUi(); requestRedraw(); }));
  document.querySelectorAll("#wheel button").forEach((b) => (b.onclick = () => { state.wheel = b.dataset.v === "1"; state.hover = -1; updateUi(); requestRedraw(); }));
  $("rot-left").onclick = () => { cur().rotation = (cur().rotation + 270) % 360; changed(true); };
  $("rot-right").onclick = () => { cur().rotation = (cur().rotation + 90) % 360; changed(true); };
  $("reset").onclick = () => { state.settings[state.frame] = clean({ patch: cur().patch }); changed(true); };
  $("copy").onclick = () => {
    for (let n = 1; n <= state.scan.frames.length; n++) {
      if (n === state.frame) continue;
      state.settings[n] = clean({ ...cur(), patch: state.settings[n].patch, rotation: state.settings[n].rotation });
      dirty.add(n);
    }
    changed(true);
  };
  canvas.addEventListener("pointermove", (e) => {
    if (!geom) return;
    const k = hitSector(geom, e.offsetX, e.offsetY);
    if (k !== state.hover) { state.hover = k; canvas.style.cursor = k >= 0 ? "pointer" : ""; requestRedraw(); }
  });
  canvas.addEventListener("pointerleave", () => { if (state.hover >= 0) { state.hover = -1; requestRedraw(); } });
  canvas.addEventListener("click", (e) => {
    if (!geom) return;
    const k = hitSector(geom, e.offsetX, e.offsetY);
    if (k < 0) return;
    state.settings[state.frame] = sectorSettings(cur(), sectors()[k], state.step);
    changed();
  });
  window.addEventListener("keydown", (e) => {
    if (e.key === "ArrowRight") show(state.frame + 1);
    else if (e.key === "ArrowLeft") show(state.frame - 1);
    else return;
    e.preventDefault();
  });
  window.addEventListener("resize", () => { resize(); updateNavigator(); });
}

// ---------- navigator: the frame small, with the test patch ----------
function updateNavigator() {
  if (!state.scan || !state.scan.ready) return;
  const s = cur();
  const [dw, dh] = displayed(frameInfo(), s.rotation);
  // the longer side of the frame is `most` pixels: the navigator stays in its corner, clear of the ring
  const most = Math.max(110, Math.min(180, canvas.clientWidth * 0.17));
  const nw = (most * dw) / Math.max(dw, dh), nh = (most * dh) / Math.max(dw, dh);
  Object.assign($("navigator").style, { width: `${nw}px`, height: `${nh}px` });
  const [cx, cy, size] = s.patch, side = size * nw;
  Object.assign($("nav-patch").style, { left: `${cx * nw - side / 2}px`, top: `${cy * nh - side / 2}px`, width: `${side}px`, height: `${side}px`, display: state.wheel ? "" : "none", borderRadius: state.whole ? "50%" : "0" });
  const src = `/api/frame/${state.frame}/thumb.jpg?v=${version}`;
  if (!$("nav-img").src.endsWith(src)) $("nav-img").src = src;
}

function buildNavigator() {
  const nav = $("navigator");
  const move = (e) => {
    const r = nav.getBoundingClientRect(), s = cur();
    s.patch = [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height, s.patch[2]];
    changed();
  };
  nav.addEventListener("pointerdown", (e) => { nav.setPointerCapture(e.pointerId); move(e); });
  nav.addEventListener("pointermove", (e) => { if (nav.hasPointerCapture(e.pointerId)) move(e); });
  nav.addEventListener("wheel", (e) => {
    e.preventDefault();
    const s = cur(), size = s.patch[2] * Math.exp(-e.deltaY * 0.002);
    s.patch = [s.patch[0], s.patch[1], Math.min(PATCH_SIZE[1], Math.max(PATCH_SIZE[0], size))];
    changed();
  }, { passive: false });
}

// ---------- strip and filmstrip ----------
function buildStrips() {
  const { width, height } = state.scan.strip;
  $("strip-img").src = "/api/strip.jpg";
  for (const f of state.scan.frames) {
    const w = f.window, el = document.createElement("div");
    el.className = "win"; el.dataset.n = f.number;
    Object.assign(el.style, { left: `${(w.x / width) * 100}%`, top: `${(w.y / height) * 100}%`, width: `${(w.w / width) * 100}%`, height: `${(w.h / height) * 100}%` });
    el.innerHTML = `<span>${f.number}</span>`;
    el.onclick = () => show(f.number);
    $("strip-box").append(el);
    const card = document.createElement("div");
    card.className = "card"; card.dataset.n = f.number;
    card.innerHTML = `<img alt="" src="/api/frame/${f.number}/thumb.jpg?v=${version}"><span>${f.number}</span>`;
    card.onclick = () => show(f.number);
    $("filmstrip").append(card);
  }
}

// ---------- start ----------
async function start() {
  buildControls();
  buildNavigator();
  renderer = createRenderer(canvas);
  resize();
  let scan = await json("/api/scan");
  if (scan.error === "no scan") { $("message").textContent = "No scan is open. Scan, or open one from the list."; return; }
  while (!scan.ready) {
    if (scan.error) { $("message").textContent = scan.error; return; }
    const p = scan.progress;
    $("message").textContent = `${p.stage} (${p.done}/${p.total})`;
    await new Promise((r) => setTimeout(r, 700));
    scan = await json("/api/scan");
  }
  state.scan = scan;
  for (const f of scan.frames) state.settings[f.number] = clean(await json(`/api/frame/${f.number}/settings`));
  buildLabels();
  buildStrips();
  await show(1);
}

start()
  .then(() => { if (new URLSearchParams(location.search).has("check")) runCheck(); })
  .catch((e) => { console.error(e); $("message").textContent = String(e); });

// ---------- export: the full-size frames, written by the server next to the pass ----------
async function exportFrames(all) {
  const button = $("export");
  button.disabled = true;
  $("saved").textContent = "Exporting…";
  try {
    clearTimeout(saveTimer);
    if (dirty.size) await save();  // the server develops with the saved settings
    const r = await fetch("/api/export", { method: "POST", body: JSON.stringify(all ? {} : { frames: [state.frame] }) });
    const out = await r.json();
    if (!r.ok) throw new Error(out.error || r.status);
    $("saved").textContent = out.files.map((f) => f.split("/").pop()).join(", ");
    $("saved").title = `${out.files.join(", ")} in ${out.seconds} s`;
  } catch (e) {
    $("saved").textContent = `Export failed: ${e.message}`;
  } finally {
    button.disabled = false;
  }
}
$("export").onclick = (e) => exportFrames(e.shiftKey);

// ---------- the check of the shader against the server's numpy render ----------
async function runCheck() {
  $("message").textContent = "Checking the shader…";
  const result = await selfCheck();
  console.log(JSON.stringify(result));
  $("message").textContent = `Shader check: ${result.points} points, worst difference ${result.worst}, ${result.off_by_more_than_1} off by more than 1`;
  return result;
}
window.selfCheck = selfCheck;

// Debugging: the colour of a canvas pixel (CSS pixels), compared in the checks with /api/frame/<n>/pixel.
window.debugPixel = (x, y) => {
  draw();
  const dpr = canvas.width / canvas.clientWidth;
  return renderer.read(Math.round(x * dpr), Math.round(y * dpr));
};
window.debug = {
  state, textures, get geom() { return geom; }, draw, setLod: (l) => { state.lod = l; draw(); }, time: () => state.lastDraw,
  setMode: (m) => { state.mode = m; state.hover = -1; buildLabels(); updateUi(); draw(); },
  setWhole: (w) => { state.whole = w; updateUi(); draw(); },
  setWheel: (w) => { state.wheel = w; state.hover = -1; updateUi(); draw(); },
};
