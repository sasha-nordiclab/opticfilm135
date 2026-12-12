// The right half of the cut table: the chosen frame as it is cut now, whole ("Fit") or at full size ("100 %", one
// pixel of the scan to one of the screen), with a small window that shows and sets the place the full size view shows.
// The frame is one picture moved about by the page itself, so dragging, the wheel and the small window answer at
// once: the frame's preview stands stretched until the server's full-size render of the whole frame
// (/api/frame/N/detail.jpg?fit=…, what an export writes; seconds, once per frame and cut) has come and lies over it.
// Its only contacts with the rest of the page: which frame is chosen (the .on box of the strip), the class of #app
// that says the cut table is shown, and the "optiscan:cut" event cut.js sends when the frames have been cut again.
import { zoomButtons, percentText, markZoomButtons, loupeSwitch, loupeSpot, LOUPE, MAGS, within, loupeStepper } from "./viewbar.js";
import { pref, setPref } from "./prefs.js";

const $ = (id) => document.getElementById(id);
const app = $("app"), view = $("cut-view"), stage = $("cut-stage"), soft = $("cut-big"), sharp = $("cut-sharp"), nav = $("cut-nav"), patch = $("cut-nav-patch");
const MARGIN = 12, TOP = 44;  // TOP: the room the zoom buttons take above the frame, whole or not: the first lines of a large frame stop below them
let frame = 0, dpi = 0, cx = 0.5, cy = 0.5, full = [1, 1], stamp = Date.now(), timer = 0, drag = null, sharpUrl = "";

const shown = () => app.classList.contains("tab-cut") && app.style.display !== "none";
const chosen = () => +(document.querySelector("#strip-box .win.on")?.dataset.n || document.querySelector("#strip-box .win")?.dataset.n || 0);
const clamp = (v, half) => (half >= 0.5 ? 0.5 : Math.min(1 - half, Math.max(half, v)));

// The bar of the view is the Scan tab's (viewbar.js): the size is "whole" (the frame in the view), "width" (its width across the
// view) or screen pixels (CSS) per pixel of the frame.
const dpr = () => window.devicePixelRatio || 1;
let mode = 1 / dpr();  // the view opens at full size
const bar = $("cut-view-bar");
bar.innerHTML = zoomButtons("cut-zoom", "frame", "one pixel of the scan to one of the screen; a double click on the picture goes there and back", false) +
  '<span id="cut-view-zoom" title="The size shown: 100 % is one pixel of the scan to one of the screen. Pinch, or hold Cmd or Ctrl and scroll, to change it (up to 800 %)"></span>' +
  '<span class="seg"><button id="cut-loupe-on" title="Loupe: a window by the pointer over the large picture shows the place under it at full size, and closer when the picture itself is that large already. Alt and the wheel change it to 200 and 400 %">Loupe</button></span>';
const loupe = document.createElement("div");
loupe.id = "cut-loupe"; loupe.hidden = true; loupe.dataset.fit = "float";
stage.dataset.tip = "";  // no hint over the picture: it would lie on it
loupe.dataset.tip = ""; loupe.innerHTML = "<canvas></canvas><span></span>";
view.append(loupe);
const glass = loupe.querySelector("canvas"), glassCtx = glass.getContext("2d");
let mag = MAGS.includes(pref("cutview-loupe-mag")) ? pref("cutview-loupe-mag") : 1, pointer = null;
const stepLoupe = loupeStepper();
const ZOOM_MOST = 8;  // the largest size, times full size
function fitZoom() { const r = view.getBoundingClientRect(); return Math.max(0.01, Math.min((r.width - 2 * MARGIN) / full[0], (r.height - MARGIN - TOP) / full[1])); }
function widthZoom() { return Math.max(0.01, (view.getBoundingClientRect().width - 2 * MARGIN) / full[0]); }
const scale = () => (mode === "whole" ? fitZoom() : mode === "width" ? widthZoom() : mode);
const loupeSw = loupeSwitch($("cut-loupe-on"), "cutview-loupe", () => paintLoupe());
const middle = (r, m = mode) => r.height / 2 + (m === "whole" ? (TOP - MARGIN) / 2 : TOP / 2);  // the height of the frame's middle in the view
function place() {  // where the picture lies in the view, and the small window's rectangle
  const r = view.getBoundingClientRect(), z = scale();
  const w = full[0] * z, h = full[1] * z;
  const sw = Math.min(1, r.width / w), sh = Math.min(1, (r.height - TOP) / h);  // the frame is seen below the bar
  cx = clamp(cx, sw / 2); cy = clamp(cy, sh / 2);
  Object.assign(stage.style, { width: `${w}px`, height: `${h}px`, transform: `translate(${Math.round(r.width / 2 - cx * w)}px, ${Math.round(middle(r) - cy * h)}px)` });
  const moves = sw < 0.999 || sh < 0.999;
  $("cut-nav").hidden = !moves;  // the whole frame is on screen: nothing to navigate
  patch.hidden = !moves;
  Object.assign(patch.style, { left: `${(cx - sw / 2) * 100}%`, top: `${(cy - sh / 2) * 100}%`, width: `${sw * 100}%`, height: `${sh * 100}%` });
  stage.classList.toggle("full", moves);
  const pct = z * dpr() * 100;
  markZoomButtons(document.querySelectorAll("#cut-zoom button"), mode, pct, fitZoom() * dpr() * 1.001);
  $("cut-view-zoom").textContent = percentText(pct);
  paintLoupe();
}
// To a size ("width", "whole", or times full size), the place (x, y) of the screen staying where it is.
function zoomTo(to, x, y) {
  const r = view.getBoundingClientRect(), old = scale(), k = dpr();
  const was = middle(r), px = (x ?? r.left + r.width / 2) - r.left - r.width / 2, sy = (y ?? r.top + middle(r)) - r.top;  // the point, from the middle of the view across, from its top down
  const fx = cx + px / (full[0] * old), fy = cy + (sy - was) / (full[1] * old);  // the place of the frame under it
  if (typeof to === "number") { const z = within(to / k, fitZoom(), ZOOM_MOST / k); mode = z <= fitZoom() * 1.001 ? "whole" : z; } else mode = to;
  const z = scale();
  cx = fx - px / (full[0] * z); cy = fy - (sy - middle(r)) / (full[1] * z);
  place();
  sharpen();
}
// Zoom by a factor about a point of the screen (pinch, Ctrl or Cmd with the wheel).
function zoomBy(factor, x, y) {
  let times = scale() * dpr() * factor;
  if (Math.abs(times - 1) < 0.03 && Math.abs(Math.log(factor)) < 0.02) times = 1;  // a slow pinch settles on 100 %
  zoomTo(times, x, y);
}

// The sharp picture: the part of the frame in view (and half as much again around it) rendered at full size by the
// server, laid over the stretched preview at its own place. Asked for when the view has rested a moment; while the
// picture is dragged the last one moves with it.
const SHARP_FROM = 0.4, AROUND = 1.5, MOST = 4096, REST = 120;
let sharpTimer = 0;
function sharpen() { clearTimeout(sharpTimer); sharpTimer = setTimeout(askSharp, REST); }
function askSharp() {
  const z = scale();
  if (!frame || z * dpr() < SHARP_FROM) return;  // small on the screen: the preview has all that can be seen
  const r = view.getBoundingClientRect(), [W, H] = full;
  const w = Math.min(W, MOST, Math.round((r.width / z) * AROUND)), h = Math.min(H, MOST, Math.round((r.height / z) * AROUND));
  const x0 = Math.min(Math.max(Math.round(cx * W - w / 2), 0), W - w), y0 = Math.min(Math.max(Math.round(cy * H - h / 2), 0), H - h);  // as the server places it
  const url = `/api/frame/${frame}/detail.jpg?x=${cx.toFixed(5)}&y=${cy.toFixed(5)}&w=${w}&h=${h}&t=${stamp}`;
  if (url === sharpUrl) return;
  if (sharpBox && !sharp.hidden && sharpBox.frame === frame && sharpBox.stamp === stamp) {  // the last one still covers the view: nothing to ask
    const vx0 = cx * W - r.width / z / 2, vy0 = cy * H - r.height / z / 2;
    if (vx0 >= sharpBox.x0 - 1 && vy0 >= sharpBox.y0 - 1 && vx0 + r.width / z <= sharpBox.x0 + sharpBox.w + 1 && vy0 + r.height / z <= sharpBox.y0 + sharpBox.h + 1) return;
  }
  sharpUrl = url;
  sharpBusy = true; busy();
  const box = { frame, stamp, x0, y0, w, h };
  const next = new Image();
  next.onload = () => {
    if (sharpUrl !== url) return;
    sharp.src = url; sharpBox = box;
    Object.assign(sharp.style, { left: `${(x0 / W) * 100}%`, top: `${(y0 / H) * 100}%`, width: `${(w / W) * 100}%`, height: `${(h / H) * 100}%` });
    sharp.hidden = false;
    sharpBusy = false; busy(); paintLoupe();
  };
  next.onerror = () => { if (sharpUrl === url) { sharpUrl = ""; sharpBusy = false; busy(); } };
  next.src = url;
}
let sharpBox = null;
// The mark that a picture is on its way: the preview of a frame just chosen or turned, or the sharp picture of the view.
let softBusy = false, sharpBusy = false;
function busy() {
  view.classList.toggle("busy", softBusy || sharpBusy);
  $("cut-view-note").textContent = softBusy ? "Loading…" : sharpBusy ? "Full size…" : "";
}
soft.addEventListener("load", () => { softBusy = false; soft.style.visibility = ""; busy(); });
soft.addEventListener("error", () => { softBusy = false; busy(); });

function setMode(m) { zoomTo(+m || m); }

async function refresh(anew) {
  if (!shown()) return;
  const n = chosen();
  if (!n) { soft.removeAttribute("src"); sharp.hidden = true; $("cut-view-name").textContent = ""; return; }
  if (anew) stamp = Date.now();
  let size;
  try {
    const [scan, settings] = await Promise.all([fetch("/api/scan").then((r) => r.json()), fetch(`/api/frame/${n}/settings`).then((r) => r.json())]);
    dpi = scan.dpi || 0;
    const info = scan.frames?.find((f) => f.number === n);
    if (!scan.ready || !info) { $("cut-view-note").textContent = "Cutting…"; later(1000); return; }
    size = settings.rotation % 180 ? [info.full[1], info.full[0]] : info.full;
  } catch (e) { later(1500); return; }
  const url = `/api/frame/${n}/thumb.jpg?size=2048&v=${stamp}`;
  if (n !== frame) { cx = cy = 0.5; }
  if (n !== frame || soft.getAttribute("src") !== url || size[0] !== full[0] || size[1] !== full[1]) {
    frame = n; full = size;
    sharp.hidden = true; sharp.removeAttribute("src"); sharpUrl = ""; sharpBox = null; sharpBusy = false; lbox = null; lWant = ""; lwait = false;
    soft.style.visibility = "hidden";  // the old picture is not shown stretched to the new shape
    softBusy = true; busy();
    soft.src = url;
    $("cut-nav-img").src = `/api/frame/${n}/thumb.jpg?v=${stamp}`;
  }
  $("cut-view-name").textContent = `Frame ${window.optiscanLabel?.(n) ?? n} · ${dpi ? `${dpi} dpi · ` : ""}${full[0]} × ${full[1]}`;
  $("cut-view-name").title = `The frame as it is cut: ${full[0]} pixels across and ${full[1]} down${dpi ? `, at ${dpi} dpi` : ""}. This is what the export writes at full size.`;
  nav.style.aspectRatio = `${full[0]} / ${full[1]}`;
  place();
  sharpen();
}
function later(ms = 150, anew = false) { clearTimeout(timer); timer = setTimeout(() => refresh(anew), ms); }

for (const b of document.querySelectorAll("#cut-zoom button")) b.onclick = () => zoomTo(+b.dataset.v || b.dataset.v);
// the small window: click or drag sets the place
function navTo(e) {
  const r = nav.getBoundingClientRect();
  cx = (e.clientX - r.left) / r.width; cy = (e.clientY - r.top) / r.height;
  if (mode === "whole") zoomTo(1); else { place(); sharpen(); }
}
nav.addEventListener("pointerdown", (e) => { e.preventDefault(); nav.setPointerCapture(e.pointerId); drag = "nav"; navTo(e); });
nav.addEventListener("pointermove", (e) => { if (drag === "nav") navTo(e); });
nav.addEventListener("pointerup", () => { if (drag === "nav") drag = null; });
// the picture at full size: drag and the wheel move it; a double click goes between the whole frame and the place clicked
const stageSize = () => stage.getBoundingClientRect();
stage.addEventListener("pointerdown", (e) => { if (!stage.classList.contains("full") || e.button) return; e.preventDefault(); stage.setPointerCapture(e.pointerId); drag = { x: e.clientX, y: e.clientY, cx, cy }; stage.classList.add("held"); });
stage.addEventListener("pointermove", (e) => {
  if (!drag || drag === "nav") return;
  const s = stageSize();
  cx = drag.cx - (e.clientX - drag.x) / s.width; cy = drag.cy - (e.clientY - drag.y) / s.height;
  place(); sharpen();
});
const drop = () => { if (drag && drag !== "nav") { drag = null; stage.classList.remove("held"); } };
stage.addEventListener("pointerup", drop);
stage.addEventListener("pointercancel", drop);
view.addEventListener("wheel", (e) => {  // a pinch on the trackpad comes as the wheel with Ctrl; two fingers move the picture
  e.preventDefault();
  if (e.ctrlKey || e.metaKey) return zoomBy(Math.exp(-e.deltaY * 0.01), e.clientX, e.clientY);
  if (e.altKey) { const m = stepLoupe(e, mag); if (m !== null) { mag = m; setPref("cutview-loupe-mag", mag); paintLoupe(); } return; }
  if (!stage.classList.contains("full")) return;
  const s = stageSize();
  cx += e.deltaX / s.width; cy += e.deltaY / s.height;
  place(); sharpen();
}, { passive: false });
let pinch = 1;  // Safari and the Mac application's web view report a pinch as gesture events
view.addEventListener("gesturestart", (e) => { e.preventDefault(); pinch = 1; });
view.addEventListener("gesturechange", (e) => { e.preventDefault(); zoomBy(e.scale / pinch, e.clientX, e.clientY); pinch = e.scale; });
view.addEventListener("gestureend", (e) => e.preventDefault());
stage.addEventListener("dblclick", (e) => {
  if (mode !== "whole") return zoomTo("whole");
  const s = stageSize();
  cx = (e.clientX - s.left) / s.width; cy = (e.clientY - s.top) / s.height;
  zoomTo(1);
});

// what makes the view anew: another frame chosen, the cut table shown, the frames cut again or turned, the window resized
document.addEventListener("click", (e) => { if (e.target.closest("#strip-box .win, #filmstrip .card")) later(200); if (e.target.closest("#turns button")) { softBusy = true; sharp.hidden = true; soft.style.visibility = "hidden"; busy(); later(900, true); } });
new MutationObserver(() => later(100)).observe(app, { attributes: true, attributeFilter: ["class", "style"] });
window.addEventListener("optiscan:cut", () => later(100, true));
window.addEventListener("resize", () => { place(); sharpen(); later(300); });
later(800);

// ---------- the loupe ----------
// Where the sharp picture does not reach, the loupe asks the server for the place under the pointer after a short rest:
// a square of a few loupe spans, kept as a second picture with its own box, so that small moves stay covered.
const lglass = new Image();
let lbox = null, lwait = false, lTimer = 0, lWant = "";
function askLoupe(fx, fy, span) {
  const [W, H] = full, side = Math.min(W, H, MOST, Math.max(600, Math.round(span * 4)));
  const x0 = Math.min(Math.max(Math.round(fx - side / 2), 0), W - side), y0 = Math.min(Math.max(Math.round(fy - side / 2), 0), H - side);
  const url = `/api/frame/${frame}/detail.jpg?x=${((x0 + side / 2) / W).toFixed(5)}&y=${((y0 + side / 2) / H).toFixed(5)}&w=${side}&h=${side}&t=${stamp}`;
  if (url === lWant) return;
  lWant = url; lwait = true;
  clearTimeout(lTimer);
  lTimer = setTimeout(() => {
    const box = { frame, stamp, x0, y0, w: side, h: side }, img = new Image();
    img.onload = () => { if (lWant !== url) return; lglass.onload = () => { lbox = box; lwait = false; paintLoupe(); }; lglass.src = url; };
    img.onerror = () => { if (lWant === url) { lwait = false; lWant = ""; paintLoupe(); } };
    img.src = url;
  }, 150);
}
// The place of the frame under the pointer at full size, or closer by twos until it is about twice as close as the view is.
function loupeMag() { let m = mag; const pct = scale() * dpr() * 100; while (m * 100 < pct * 1.9 && m < 32) m *= 2; return m; }
function paintLoupe() {
  const s = stage.getBoundingClientRect(), r = view.getBoundingClientRect();
  const over = pointer && !drag && loupeSw.on && frame && shown() && pointer.x >= s.left && pointer.x < s.right && pointer.y >= s.top && pointer.y < s.bottom;
  loupe.hidden = !over;
  if (!over) return;
  const [W, H] = full, d = Math.round(LOUPE * dpr()), m = loupeMag();
  if (glass.width !== d) glass.width = glass.height = d;
  const fx = ((pointer.x - s.left) / s.width) * W, fy = ((pointer.y - s.top) / s.height) * H;  // the pixel of the frame under the pointer
  const span = d / dpr() / m;  // pixels of the frame the window shows, each way
  const x0 = fx - span / 2, y0 = fy - span / 2;
  glassCtx.fillStyle = "#222"; glassCtx.fillRect(0, 0, d, d);
  glassCtx.imageSmoothingEnabled = m < 1;
  const b = sharpBox;
  const covers = (b) => b && b.frame === frame && b.stamp === stamp && x0 >= b.x0 && y0 >= b.y0 && x0 + span <= b.x0 + b.w && y0 + span <= b.y0 + b.h;
  const hard = covers(sharpBox) && !sharp.hidden && sharp.complete;
  const near = !hard && covers(lbox) && lglass.complete;
  if (hard) { const k = sharp.naturalWidth / sharpBox.w; glassCtx.drawImage(sharp, (x0 - sharpBox.x0) * k, (y0 - sharpBox.y0) * k, span * k, span * k, 0, 0, d, d); }
  else if (near) { const k = lglass.naturalWidth / lbox.w; glassCtx.drawImage(lglass, (x0 - lbox.x0) * k, (y0 - lbox.y0) * k, span * k, span * k, 0, 0, d, d); }
  else {
    if (soft.naturalWidth) { const k = soft.naturalWidth / W; glassCtx.imageSmoothingEnabled = true; glassCtx.drawImage(soft, x0 * k, y0 * k, span * k, span * k, 0, 0, d, d); }
    askLoupe(fx, fy, span);
  }
  loupe.lastChild.textContent = `${m * 100} %${hard || near ? "" : lwait ? " · loading…" : " · soft"}`;
  const x = pointer.x - r.left, y = pointer.y - r.top;
  const [lx, ly] = loupeSpot(x, y, r);
  loupe.style.transform = `translate(${lx}px, ${ly}px)`;
}
view.addEventListener("pointermove", (e) => { pointer = e.target.closest("#cut-view-bar, #cut-nav") ? null : { x: e.clientX, y: e.clientY }; paintLoupe(); });
view.addEventListener("pointerleave", () => { pointer = null; paintLoupe(); });
view.addEventListener("pointerdown", () => { loupe.hidden = true; });
view.addEventListener("pointerup", () => paintLoupe());
