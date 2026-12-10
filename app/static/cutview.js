// The right half of the cut table: the chosen frame as it is cut now, whole ("Fit") or at full size ("100 %", one
// pixel of the scan to one of the screen), with a small window that shows and sets the place the full size view shows.
// The frame is one picture moved about by the page itself, so dragging, the wheel and the small window answer at
// once: the frame's preview stands stretched until the server's full-size render of the whole frame
// (/api/frame/N/detail.jpg?fit=…, what an export writes; seconds, once per frame and cut) has come and lies over it.
// Its only contacts with the rest of the page: which frame is chosen (the .on box of the strip), the class of #app
// that says the cut table is shown, and the "optiscan:cut" event cut.js sends when the frames have been cut again.
const $ = (id) => document.getElementById(id);
const app = $("app"), view = $("cut-view"), stage = $("cut-stage"), soft = $("cut-big"), sharp = $("cut-sharp"), nav = $("cut-nav"), patch = $("cut-nav-patch");
const MARGIN = 12, TOP = 44;  // TOP: the room the zoom buttons take above a frame shown whole
let frame = 0, mode = "fit", cx = 0.5, cy = 0.5, full = [1, 1], stamp = Date.now(), timer = 0, drag = null, sharpUrl = "";

const shown = () => app.classList.contains("tab-cut") && app.style.display !== "none";
const chosen = () => +(document.querySelector("#strip-box .win.on")?.dataset.n || document.querySelector("#strip-box .win")?.dataset.n || 0);
const clamp = (v, half) => (half >= 0.5 ? 0.5 : Math.min(1 - half, Math.max(half, v)));

// zoom: screen pixels (CSS) per pixel of the frame; null is "the whole frame in the view"
const dpr = () => window.devicePixelRatio || 1;
let zoom = 1 / dpr();  // the view opens at full size
function fitZoom() { const r = view.getBoundingClientRect(); return Math.max(0.01, Math.min((r.width - 2 * MARGIN) / full[0], (r.height - MARGIN - TOP) / full[1])); }
function place() {  // where the picture lies in the view, and the small window's rectangle
  const r = view.getBoundingClientRect(), z = zoom ?? fitZoom();
  const w = full[0] * z, h = full[1] * z;
  const sw = Math.min(1, r.width / w), sh = Math.min(1, r.height / h);
  cx = clamp(cx, sw / 2); cy = clamp(cy, sh / 2);
  Object.assign(stage.style, { width: `${w}px`, height: `${h}px`, transform: `translate(${Math.round(r.width / 2 - cx * w)}px, ${Math.round(r.height / 2 - cy * h + (zoom === null ? (TOP - MARGIN) / 2 : 0))}px)` });
  $("cut-nav").hidden = zoom === null;  // the whole frame is on screen: nothing to navigate
  patch.hidden = zoom === null;
  Object.assign(patch.style, { left: `${(cx - sw / 2) * 100}%`, top: `${(cy - sh / 2) * 100}%`, width: `${sw * 100}%`, height: `${sh * 100}%` });
  stage.classList.toggle("full", zoom !== null);
  mode = zoom === null ? "fit" : "100";
  const pct = Math.round(z * dpr() * 100);
  for (const o of document.querySelectorAll("#cut-zoom button")) o.classList.toggle("on", o.dataset.v === "fit" ? zoom === null : zoom !== null && pct === 100);
  $("cut-view-zoom").textContent = zoom === null || pct === 100 ? "" : `${pct} %`;  // the buttons say the rest
}
// Zoom by a factor about a point of the screen (pinch, Ctrl or Cmd with the wheel): from the whole frame to four times full size.
function zoomBy(factor, x, y) {
  const r = view.getBoundingClientRect(), fit = fitZoom(), old = zoom ?? fit;
  let z = Math.min(4 / dpr(), Math.max(fit, old * factor));
  if (Math.abs(z * dpr() - 1) < 0.03 && Math.abs(Math.log(factor)) < 0.02) z = 1 / dpr();  // a slow pinch settles on 100 %
  const px = x - r.left - r.width / 2, py = y - r.top - r.height / 2;  // the point, from the middle of the view
  const fx = cx + px / (full[0] * old), fy = cy + py / (full[1] * old);  // the place of the frame under it
  zoom = z <= fit * 1.001 ? null : z;
  cx = fx - px / (full[0] * z); cy = fy - py / (full[1] * z);
  place();
  sharpen();
}

// The sharp picture: the part of the frame in view (and half as much again around it) rendered at full size by the
// server, laid over the stretched preview at its own place. Asked for when the view has rested a moment; while the
// picture is dragged the last one moves with it.
const SHARP_FROM = 0.4, AROUND = 1.5, MOST = 4096, REST = 120;
let sharpTimer = 0;
function sharpen() { clearTimeout(sharpTimer); sharpTimer = setTimeout(askSharp, REST); }
function askSharp() {
  const z = zoom ?? fitZoom();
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
    sharpBusy = false; busy();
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

function setMode(m) {
  zoom = m === "100" ? 1 / dpr() : null;
  place();
  sharpen();
}

async function refresh(anew) {
  if (!shown()) return;
  const n = chosen();
  if (!n) { soft.removeAttribute("src"); sharp.hidden = true; $("cut-view-name").textContent = ""; return; }
  if (anew) stamp = Date.now();
  let size;
  try {
    const [scan, settings] = await Promise.all([fetch("/api/scan").then((r) => r.json()), fetch(`/api/frame/${n}/settings`).then((r) => r.json())]);
    const info = scan.frames?.find((f) => f.number === n);
    if (!scan.ready || !info) { $("cut-view-note").textContent = "Cutting…"; later(1000); return; }
    size = settings.rotation % 180 ? [info.full[1], info.full[0]] : info.full;
  } catch (e) { later(1500); return; }
  const url = `/api/frame/${n}/thumb.jpg?size=2048&v=${stamp}`;
  if (n !== frame) { cx = cy = 0.5; }
  if (n !== frame || soft.getAttribute("src") !== url || size[0] !== full[0] || size[1] !== full[1]) {
    frame = n; full = size;
    sharp.hidden = true; sharp.removeAttribute("src"); sharpUrl = ""; sharpBox = null; sharpBusy = false;
    soft.style.visibility = "hidden";  // the old picture is not shown stretched to the new shape
    softBusy = true; busy();
    soft.src = url;
    $("cut-nav-img").src = `/api/frame/${n}/thumb.jpg?v=${stamp}`;
  }
  $("cut-view-name").textContent = `Frame ${window.optiscanLabel?.(n) ?? n} · ${full[0]} × ${full[1]}`;
  nav.style.aspectRatio = `${full[0]} / ${full[1]}`;
  place();
  sharpen();
}
function later(ms = 150, anew = false) { clearTimeout(timer); timer = setTimeout(() => refresh(anew), ms); }

for (const b of document.querySelectorAll("#cut-zoom button")) b.onclick = () => setMode(b.dataset.v);
// the small window: click or drag sets the place
function navTo(e) {
  const r = nav.getBoundingClientRect();
  cx = (e.clientX - r.left) / r.width; cy = (e.clientY - r.top) / r.height;
  if (zoom === null) setMode("100"); else { place(); sharpen(); }
}
nav.addEventListener("pointerdown", (e) => { e.preventDefault(); nav.setPointerCapture(e.pointerId); drag = "nav"; navTo(e); });
nav.addEventListener("pointermove", (e) => { if (drag === "nav") navTo(e); });
nav.addEventListener("pointerup", () => { if (drag === "nav") drag = null; });
// the picture at full size: drag and the wheel move it; a double click goes between the whole frame and the place clicked
const stageSize = () => stage.getBoundingClientRect();
stage.addEventListener("pointerdown", (e) => { if (zoom === null || e.button) return; e.preventDefault(); stage.setPointerCapture(e.pointerId); drag = { x: e.clientX, y: e.clientY, cx, cy }; stage.classList.add("held"); });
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
  if (zoom === null) return;
  const s = stageSize();
  cx += e.deltaX / s.width; cy += e.deltaY / s.height;
  place(); sharpen();
}, { passive: false });
let pinch = 1;  // Safari and the Mac application's web view report a pinch as gesture events
view.addEventListener("gesturestart", (e) => { e.preventDefault(); pinch = 1; });
view.addEventListener("gesturechange", (e) => { e.preventDefault(); zoomBy(e.scale / pinch, e.clientX, e.clientY); pinch = e.scale; });
view.addEventListener("gestureend", (e) => e.preventDefault());
stage.addEventListener("dblclick", (e) => {
  if (zoom !== null) return setMode("fit");
  const s = stageSize();
  cx = (e.clientX - s.left) / s.width; cy = (e.clientY - s.top) / s.height;
  setMode("100");
});

// what makes the view anew: another frame chosen, the cut table shown, the frames cut again or turned, the window resized
document.addEventListener("click", (e) => { if (e.target.closest("#strip-box .win, #filmstrip .card")) later(200); if (e.target.closest("#turns button")) { softBusy = true; sharp.hidden = true; soft.style.visibility = "hidden"; busy(); later(900, true); } });
new MutationObserver(() => later(100)).observe(app, { attributes: true, attributeFilter: ["class", "style"] });
window.addEventListener("optiscan:cut", () => later(100, true));
window.addEventListener("resize", () => { place(); sharpen(); later(300); });
later(800);
