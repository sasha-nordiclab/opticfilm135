// Cutting the frames by hand: the "Frames" section and the edit mode of the vertical strip. Its only contact with main.js
// is the DOM (#strip-box, the .win boxes it draws, which this hides while editing) and the server: /api/cut (windows in
// the units of frames.find_windows: first line, line after the last, first pixel, pixel after the last), /api/scan
// (the size of the strip picture). Outside the edit mode nothing here touches the strip.
//
// In the strip: drag a box by its body to move it (along and across the pass), drag its top or bottom edge to resize it
// along the pass and its left or right edge to resize it across; a small x or the Delete key removes the selected box;
// dragging on an empty part adds a box (along the pass as dragged, across as the other boxes have it).
const $ = (id) => document.getElementById(id);
const HIT = 6;  // px of a box edge that grabs it
let cut = null, strip = null, boxes = [], selected = -1, layer = null, drag = null;

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const minAlong = () => Math.max(1, Math.floor(cut.dpi / 10));
const minAcross = () => 100 * Math.max(1, Math.round(cut.pixels / 5184));

// pass units <-> fractions of the strip picture (y: lines, x: sensor pixels, turned over when the film is mirrored)
const toFrac = (b) => {
  const sw = cut.strip_width, left = b.y0 / cut.kp / sw, right = b.y1 / cut.kp / sw;
  return { top: b.x0 / cut.kl / strip.height, h: (b.x1 - b.x0) / cut.kl / strip.height, left: cut.mirror ? 1 - right : left, w: right - left };
};

function problems() {
  const bad = new Set();
  boxes.forEach((b, i) => {
    if (b.x1 - b.x0 < minAlong() || b.y1 - b.y0 < minAcross()) bad.add(i);
    boxes.forEach((o, j) => { if (j !== i && o.x0 < b.x1 && b.x0 < o.x1) bad.add(i); });
  });
  return bad;
}

function draw() {
  layer.replaceChildren();
  const bad = problems();
  const order = boxes.map((b, i) => i).sort((a, b) => boxes[a].x0 - boxes[b].x0);
  boxes.forEach((b, i) => {
    const f = toFrac(b), el = document.createElement("div");
    el.className = `cut-box${i === selected ? " on" : ""}${bad.has(i) ? " bad" : ""}`;
    el.dataset.i = i;
    Object.assign(el.style, { left: `${100 * f.left}%`, top: `${100 * f.top}%`, width: `${100 * f.w}%`, height: `${100 * f.h}%` });
    el.innerHTML = `<span>${order.indexOf(i) + 1}</span>`;
    const x = document.createElement("button");
    x.className = "cut-x"; x.textContent = "×"; x.title = "Remove this frame";
    x.onpointerdown = (e) => { e.stopPropagation(); remove(i); };
    el.append(x);
    layer.append(el);
  });
  $("cut-apply").disabled = bad.size > 0 || !boxes.length;
  $("cut-note").textContent = bad.size ? "Red boxes overlap another or are too small." : `${boxes.length} frames`;
}

function remove(i) {
  boxes.splice(i, 1);
  selected = -1;
  draw();
}

// what a point (in px of the strip box) grabs: {i, zone} with zone one of "move", "top", "bottom", "left", "right", or null
function pick(px, py, r) {
  for (let i = boxes.length - 1; i >= 0; i--) {
    const f = toFrac(boxes[i]);
    const l = f.left * r.width, t = f.top * r.height, w = f.w * r.width, h = f.h * r.height;
    if (px < l - 2 || px > l + w + 2 || py < t - 2 || py > t + h + 2) continue;
    const gx = Math.min(HIT, w / 3), gy = Math.min(HIT, h / 3);
    const zone = [py - t < gy ? "top" : py - t > h - gy ? "bottom" : "", px - l < gx ? "left" : px - l > w - gx ? "right" : ""].filter(Boolean).join("-");
    return { i, zone: zone || "move" };
  }
  return null;
}
const CURSORS = { move: "move", top: "ns-resize", bottom: "ns-resize", left: "ew-resize", right: "ew-resize" };
const cursorOf = (zone) => (zone && !zone.includes("-") ? CURSORS[zone] : zone ? (zone === "top-left" || zone === "bottom-right" ? "nwse-resize" : "nesw-resize") : "crosshair");

const toLines = (py, r) => (py / r.height) * strip.height * cut.kl;
const toPixels = (px, r) => {
  const sw = cut.strip_width, s = (px / r.width) * sw;
  return (cut.mirror ? sw - s : s) * cut.kp;
};

function down(e) {
  if (e.button !== 0) return;
  const r = layer.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top;
  const hit = pick(px, py, r);
  layer.setPointerCapture(e.pointerId);
  if (hit) {
    selected = hit.i;
    drag = { kind: hit.zone, i: hit.i, line: toLines(py, r), pix: toPixels(px, r), start: { ...boxes[hit.i] } };
  } else {
    const across = boxes.length ? [boxes[0].y0, boxes[0].y1] : [Math.round(942 * cut.pixels / 5184), Math.round(4432 * cut.pixels / 5184)];
    const line = Math.round(toLines(py, r));
    boxes.push({ x0: line, x1: line + 1, y0: across[0], y1: across[1], from: null });
    selected = boxes.length - 1;
    drag = { kind: "new", i: selected, line, start: { ...boxes[selected] } };
  }
  draw();
}

function move(e) {
  const r = layer.getBoundingClientRect(), px = e.clientX - r.left, py = e.clientY - r.top;
  if (!drag) {
    const hit = pick(px, py, r);
    layer.style.cursor = cursorOf(hit?.zone);
    return;
  }
  const b = boxes[drag.i], s = drag.start, line = toLines(py, r), dl = line - drag.line;
  if (drag.kind === "new") {
    b.x0 = Math.round(clamp(Math.min(drag.line, line), 0, cut.lines)); b.x1 = Math.round(clamp(Math.max(drag.line, line), 0, cut.lines));
  } else {
    const dp = toPixels(px, r) - drag.pix;
    const z = drag.kind;
    if (z === "move") {
      const dx = clamp(dl, -s.x0, cut.lines - s.x1), dy = clamp(dp, -s.y0, cut.pixels - s.y1);
      Object.assign(b, { x0: Math.round(s.x0 + dx), x1: Math.round(s.x1 + dx), y0: Math.round(s.y0 + dy), y1: Math.round(s.y1 + dy) });
    } else {
      if (z.includes("top")) b.x0 = Math.round(clamp(s.x0 + dl, 0, s.x1 - 1));
      if (z.includes("bottom")) b.x1 = Math.round(clamp(s.x1 + dl, s.x0 + 1, cut.lines));
      // dp is in pixels of the pass already; a screen edge is the pass edge it shows (the left one is y1 when the film is mirrored)
      const screenLeft = cut.mirror ? "y1" : "y0", screenRight = cut.mirror ? "y0" : "y1";
      if (z.includes("left")) b[screenLeft] = Math.round(clamp(s[screenLeft] + dp, 0, cut.pixels));
      if (z.includes("right")) b[screenRight] = Math.round(clamp(s[screenRight] + dp, 0, cut.pixels));
      if (b.y0 > b.y1) [b.y0, b.y1] = [b.y1, b.y0];
    }
  }
  draw();
}

function up() {
  if (drag?.kind === "new" && boxes[drag.i].x1 - boxes[drag.i].x0 < minAlong()) boxes.splice(drag.i, 1), selected = -1;  // a click, not a drag
  drag = null;
  draw();
}

function key(e) {
  if (!layer) return;
  if (e.key === "Escape") return stop();
  if ((e.key === "Delete" || e.key === "Backspace") && selected >= 0 && !/^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement?.tagName || "")) {
    e.preventDefault();
    remove(selected);
  }
}

async function start() {
  const [c, scan] = await Promise.all([fetch("/api/cut").then((r) => r.json()), fetch("/api/scan").then((r) => r.json())]);
  if (c.error || !scan.strip) { $("cut-note").textContent = c.error || "The scan is not ready"; return; }
  cut = c; strip = scan.strip;
  boxes = c.windows.map(([x0, x1, y0, y1], i) => ({ x0, x1, y0, y1, from: i + 1 }));
  selected = -1;
  layer = document.createElement("div");
  layer.id = "cut-layer";
  layer.addEventListener("pointerdown", down);
  layer.addEventListener("pointermove", move);
  layer.addEventListener("pointerup", up);
  layer.addEventListener("pointercancel", up);
  $("strip-box").append(layer);
  $("strip-box").classList.add("cutting");
  $("cut-edit").hidden = false;
  $("cut-start").hidden = true;
  window.addEventListener("keydown", key, true);
  draw();
}

function stop() {
  layer?.remove();
  layer = null;
  $("strip-box").classList.remove("cutting");
  $("cut-edit").hidden = true;
  $("cut-start").hidden = false;
  window.removeEventListener("keydown", key, true);
  $("cut-note").textContent = "";
}

$("cut-start").onclick = start;
$("cut-cancel").onclick = stop;
$("cut-apply").onclick = async () => {
  const order = boxes.map((b, i) => i).sort((a, b) => boxes[a].x0 - boxes[b].x0).map((i) => boxes[i]);
  const res = await fetch("/api/cut", { method: "POST", body: JSON.stringify({ windows: order.map((b) => [b.x0, b.x1, b.y0, b.y1]), origin: order.map((b) => b.from) }) });
  const data = await res.json();
  if (!res.ok) { $("cut-note").textContent = data.error || "Could not cut"; return; }
  location.reload();
};
$("cut-reset").onclick = async () => {
  await fetch("/api/cut/reset", { method: "POST", body: "{}" });
  location.reload();
};
