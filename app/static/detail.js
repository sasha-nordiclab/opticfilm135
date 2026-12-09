// The detail preview: the server renders what the export would write (a crop at
// 100 % or the whole frame fitted) and the page lays it over the working rectangle of the editor.
// Nothing here is faked in the shader.

import { clampCentre } from "./ring.js";

const $ = (id) => document.getElementById(id);
const DELAY = 250;  // ms after the last change

// h: { state, cur(), geom(), canvas, frameInfo(), changed() }
export function createDetail(h) {
  const img = $("detail-img"), note = $("detail-note");
  let timer = 0, serial = 0, objectUrl = "", drag = null;
  const dpr = () => h.canvas.width / h.canvas.clientWidth;
  const mode = () => (h.state.plain && h.state.dprev !== "off" ? "fit" : h.state.dprev);  // Space: Fit for the duration
  const on = () => h.state.dprev !== "off";

  // full-size frame, as displayed (turned)
  function fullSize() {
    const [cols, rows] = h.frameInfo().full, turned = h.cur().rotation % 180;
    return turned ? [rows, cols] : [cols, rows];
  }

  function layout() {
    const g = h.geom();
    h.canvas.style.visibility = on() ? "hidden" : "";
    img.hidden = !on();
    note.hidden = !on() || note.dataset.idle === "1";
    if (!g || !on()) return;
    // 100 %: the crop, smaller than the free area when the frame is smaller than it at this scale; Fit: the free area
    const c = mode() === "100" ? crop() : null, w = c ? c.w / dpr() : 2 * g.ahw, hgt = c ? c.h / dpr() : 2 * g.ahh;
    Object.assign(img.style, { left: `${g.sc[0] - w / 2}px`, top: `${g.sc[1] - hgt / 2}px`, width: `${w}px`, height: `${hgt}px` });
    Object.assign(note.style, { left: `${g.sc[0] - g.ahw + 8}px`, top: `${g.sc[1] - g.ahh + 8}px` });
  }

  // The crop at 100 % (device pixels of the full-size frame): the free area, cut down to the frame, its centre kept inside it.
  function crop() {
    const g = h.geom(), s = h.cur(), [fw, fh] = fullSize();
    const w = Math.min(fw, Math.round(2 * g.ahw * dpr())), hgt = Math.min(fh, Math.round(2 * g.ahh * dpr()));
    const [cx, cy] = clampCentre(s.patch[0], s.patch[1], w / (2 * fw), hgt / (2 * fh));
    return { w, h: hgt, cx, cy };
  }

  // the share of the frame width the rectangle shows at 100 %
  function share() {
    const g = h.geom();
    return g ? crop().w / fullSize()[0] : 0;
  }

  function request(delay = DELAY) {
    clearTimeout(timer);
    layout();
    if (!on() || !h.geom()) return;
    note.textContent = "rendering…";
    note.dataset.idle = "0";
    note.hidden = false;
    timer = setTimeout(go, delay);
  }

  async function go() {
    const g = h.geom();
    if (!g || !on()) return;
    const mine = ++serial, s = h.cur(), n = h.state.frame, pw = Math.round(2 * g.ahw * dpr()), ph = Math.round(2 * g.ahh * dpr());
    // fit: the server reduces the longer side of the frame to `fit`; the whole frame must lie within pw x ph
    const [fw, fh] = fullSize(), fit = Math.round(Math.min(pw / fw, ph / fh, 1) * Math.max(fw, fh));
    const c = crop();
    const query = mode() === "fit" ? `fit=${fit}` : `x=${c.cx}&y=${c.cy}&w=${c.w}&h=${c.h}`;
    try {
      const r = await fetch(`/api/frame/${n}/detail.jpg?${query}&settings=${encodeURIComponent(JSON.stringify(s))}`);
      if (!r.ok) throw new Error((await r.json()).error || r.status);
      const blob = await r.blob();
      if (mine !== serial) return;  // a newer request is on its way
      const old = objectUrl;
      objectUrl = URL.createObjectURL(blob);
      img.onload = () => { img.style.transform = ""; drag = drag && { ...drag, ox: 0, oy: 0 }; if (old) URL.revokeObjectURL(old); };
      img.src = objectUrl;
      note.dataset.idle = "1";
      note.hidden = true;
    } catch (e) {
      if (mine === serial) note.textContent = `Preview failed: ${e.message}`;
    }
  }

  // dragging the image moves the place (100 %), the picture follows at once and is re-rendered after
  img.addEventListener("pointerdown", (e) => {
    if (mode() !== "100" || e.button !== 0) return;
    img.setPointerCapture(e.pointerId);
    drag = { x: e.clientX, y: e.clientY, ox: 0, oy: 0 };
  });
  img.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y, [fw, fh] = fullSize(), s = h.cur();
    drag.x = e.clientX; drag.y = e.clientY;
    drag.ox += dx; drag.oy += dy;
    img.style.transform = `translate(${drag.ox}px, ${drag.oy}px)`;
    const c = crop();
    s.patch = [...clampCentre(c.cx - (dx * dpr()) / fw, c.cy - (dy * dpr()) / fh, c.w / (2 * fw), c.h / (2 * fh)), s.patch[2]];
    h.changed();
  });
  const up = () => { drag = null; };
  img.addEventListener("pointerup", up);
  img.addEventListener("pointercancel", up);
  return { request, layout, share, on, crop };
}
