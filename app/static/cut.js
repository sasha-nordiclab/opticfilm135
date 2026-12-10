// Cutting the frames by hand on the cut table: the boxes over the pass can always be moved, and each change is kept. Its only contact with main.js
// is the DOM (#strip-box, the .win boxes it draws, which this hides while editing) and the server: /api/cut (windows in
// the units of frames.find_windows: first line, line after the last, first pixel, pixel after the last), /api/scan
// (the size of the strip picture). Away from the cut table nothing here touches the strip.
//
// In the strip: drag a box by its body to move it (along and across the pass), drag its top or bottom edge to resize it
// along the pass and its left or right edge to resize it across; a small x or the Delete key removes the selected box;
// dragging on an empty part adds a box (along the pass as dragged, across as the other boxes have it).
const $ = (id) => document.getElementById(id);
const HIT = 9;  // px either side of a box edge that grab it
const CLICK = 4;  // px a pointer may wander and still be a click
let cut = null, strip = null, boxes = [], selected = -1, layer = null, drag = null, starting = false;

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const minAlong = () => Math.max(1, Math.floor(cut.dpi / 10));
const minAcross = () => 100 * Math.max(1, Math.round(cut.pixels / 5184));
const numbers = () => { const order = boxes.map((b, i) => i).sort((a, b) => boxes[a].x0 - boxes[b].x0); return boxes.map((b, i) => order.indexOf(i) + 1); };  // frame number of each box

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
  if (!layer) return;
  layer.replaceChildren();
  const bad = problems(), number = numbers();
  boxes.forEach((b, i) => {
    const f = toFrac(b), el = document.createElement("div");
    el.className = `cut-box${i === selected ? " on" : ""}${bad.has(i) ? " bad" : ""}`;
    el.dataset.i = i;
    Object.assign(el.style, { left: `${100 * f.left}%`, top: `${100 * f.top}%`, width: `${100 * f.w}%`, height: `${100 * f.h}%` });
    el.innerHTML = `<span>${number[i]}</span>`;
    if (i === selected) {
      for (const at of ["tl", "t", "tr", "r", "br", "b", "bl", "l"]) el.insertAdjacentHTML("beforeend", `<i class="cut-grip ${at}"></i>`);
      const x = document.createElement("button");
      x.className = "cut-x"; x.textContent = "×"; x.title = "Remove this frame (or press Delete)";
      x.onpointerdown = (e) => { e.stopPropagation(); remove(i); };
      el.append(x);
    }
    layer.append(el);
  });
  if (bad.size) $("cut-note").textContent = "Red boxes overlap another or are too small: not cut yet.";
  else if ($("cut-note").textContent.startsWith("Red boxes")) $("cut-note").textContent = "";
}

function remove(i) {
  boxes.splice(i, 1);
  selected = -1;
  draw();
  commit();
}

// what a point (in px of the strip box) grabs: {i, zone} with zone one of "move", "top", "bottom", "left", "right", a corner
// ("top-left"…), or null. An edge grabs from HIT px either side of it; the chosen box is asked first, so that the
// neighbour's edge a few px away does not take the grab.
function pick(px, py, r) {
  const order = boxes.map((b, i) => i).sort((a, b) => (b === selected) - (a === selected));
  let inside = null;
  for (const i of order) {
    const f = toFrac(boxes[i]);
    const l = f.left * r.width, t = f.top * r.height, w = f.w * r.width, h = f.h * r.height;
    if (px < l - HIT || px > l + w + HIT || py < t - HIT || py > t + h + HIT) continue;
    const gx = Math.min(HIT, w / 4), gy = Math.min(HIT, h / 4);
    const zone = [py < t + gy ? "top" : py > t + h - gy ? "bottom" : "", px < l + gx ? "left" : px > l + w - gx ? "right" : ""].filter(Boolean).join("-");
    const within = px >= l && px <= l + w && py >= t && py <= t + h;
    if (zone && (i === selected || !inside)) return { i, zone };
    if (within && !inside) inside = { i, zone: "move" };
  }
  return inside;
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
    drag = { kind: hit.zone, i: hit.i, line: toLines(py, r), pix: toPixels(px, r), start: { ...boxes[hit.i] }, x: e.clientX, y: e.clientY, moved: false };
  } else {
    const across = boxes.length ? [boxes[0].y0, boxes[0].y1] : [Math.round(942 * cut.pixels / 5184), Math.round(4432 * cut.pixels / 5184)];
    const line = Math.round(toLines(py, r));
    boxes.push({ x0: line, x1: line + 1, y0: across[0], y1: across[1], from: null });
    selected = boxes.length - 1;
    drag = { kind: "new", i: selected, line, start: { ...boxes[selected] }, x: e.clientX, y: e.clientY, moved: true };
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
  if (!drag.moved && Math.hypot(e.clientX - drag.x, e.clientY - drag.y) < CLICK) return;  // still a click: the box stays where it is
  drag.moved = true;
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
      if (z.includes("top")) b.x0 = Math.round(clamp(s.x0 + dl, 0, s.x1 - minAlong()));
      if (z.includes("bottom")) b.x1 = Math.round(clamp(s.x1 + dl, s.x0 + minAlong(), cut.lines));
      // dp is in pixels of the pass already; a screen edge is the pass edge it shows (the left one is y1 when the film is mirrored)
      const low = (z.includes("left") && !cut.mirror) || (z.includes("right") && cut.mirror), high = (z.includes("right") && !cut.mirror) || (z.includes("left") && cut.mirror);
      if (low) b.y0 = Math.round(clamp(s.y0 + dp, 0, s.y1 - minAcross()));
      if (high) b.y1 = Math.round(clamp(s.y1 + dp, s.y0 + minAcross(), cut.pixels));
    }
  }
  draw();
}

function up() {
  if (!drag) return;
  const d = drag;
  drag = null;
  if (d.kind === "new" && boxes[d.i].x1 - boxes[d.i].x0 < minAlong()) { boxes.splice(d.i, 1); selected = -1; draw(); return; }  // a click on nothing
  draw();
  if (d.moved) return commit();
  choose(numbers()[d.i]);  // a click: this frame is the chosen one, in the view on the right and for the turning
}
// The frame the rest of the page works on: main.js chooses it at a click on its box of the pass (hidden while this layer is up).
function choose(n) { if (!pending && !sending) document.querySelector(`#strip-box .win[data-n="${n}"]`)?.click(); }

function key(e) {
  if (!layer || /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement?.tagName || "")) return;
  if ((e.key === "Delete" || e.key === "Backspace") && selected >= 0) { e.preventDefault(); remove(selected); }
}

// The boxes are kept as they are changed: each change is sent when the hand lets go, the server cuts the frames again
// behind (seconds), and the thumbnails and the view on the right follow. A change made meanwhile waits its turn; only
// the last one is sent. Another count of frames loads the page anew: the row of frames below is made by main.js.
let pending = false, sending = false, auto = null;
const ready = async () => { try { return (await (await fetch("/api/scan")).json()).ready === true; } catch (e) { return false; } };
const untilReady = async () => { while (!(await ready())) await new Promise((r) => setTimeout(r, 300)); };
function commit() { pending = true; send(); }
async function send() {
  if (sending) return;
  sending = true;
  let count = null, summary = "";
  try {
    while (pending) {
      if (pending === true && problems().size) { pending = false; break; }
      const job = pending;
      pending = false;
      $("cut-note").textContent = "Cutting the frames…";
      await untilReady();
      if (pending) continue;  // changed again while waiting: only the last is sent
      let res, data;
      if (job === true) {
        const order = boxes.map((b, i) => i).sort((a, b) => boxes[a].x0 - boxes[b].x0).map((i) => boxes[i]);
        count ??= document.querySelectorAll("#strip-box .win").length;
        res = await fetch("/api/cut", { method: "POST", body: JSON.stringify({ windows: order.map((b) => [b.x0, b.x1, b.y0, b.y1]), origin: order.map((b) => b.from) }) });
        data = await res.json();
        if (res.ok) { order.forEach((b, i) => (b.from = i + 1)); summary = ""; }
      } else {
        res = await fetch("/api/cut/auto", { method: "POST", body: JSON.stringify({ trim: job.trim }) });
        data = await res.json();
        if (res.ok) {
          auto = data;
          count ??= document.querySelectorAll("#strip-box .win").length;
          if (!pending) setBoxes(data.windows);
          const moved = data.found.map((f, i) => [i + 1, Math.max(f[0], f[1])]).filter(([, most]) => most > 30).map(([n]) => window.optiscanLabel?.(n) ?? n);
          summary = (moved.length ? `Clear film cut off in frame ${moved.join(", ")}.` : "No frame lay off its window.") + (data.trim ? ` ${data.trim} % trimmed off every side.` : "")
            + (data.unsure.length ? ` Frame ${data.unsure.map((n) => window.optiscanLabel?.(n) ?? n).join(", ")}: no picture told from clear film, left whole.` : "");
        }
      }
      if (!res.ok) { $("cut-note").textContent = data.error || "Could not cut"; return; }
      window.optiscanStale = true;
    }
    if (count === null) return;
    await untilReady();
    if (pending) return;
    if (boxes.length !== count) { location.reload(); return; }
    const v = Date.now();
    for (const img of document.querySelectorAll("#filmstrip .card img")) img.src = img.src.replace(/\?v=\d+/, `?v=${v}`);
    window.dispatchEvent(new Event("optiscan:cut"));  // cutview.js shows the chosen frame as it is cut now
    $("cut-note").textContent = summary;
  } finally {
    sending = false;
    if (pending) send();
  }
}
function setBoxes(windows) {
  boxes = windows.map(([x0, x1, y0, y1], i) => ({ x0, x1, y0, y1, from: i + 1 }));
  if (selected >= boxes.length) selected = -1;
  draw();
}

// The layer is up whenever the cut table is shown and the scan is ready.
async function start() {
  if (layer || starting) return;
  starting = true;
  try {
    const [c, scan] = await Promise.all([fetch("/api/cut").then((r) => r.json()), fetch("/api/scan").then((r) => r.json())]);
    if (c.error || !scan.strip || !scan.ready) { setTimeout(watch, 1000); return; }
    cut = c; strip = scan.strip;
    layer = document.createElement("div");
    layer.id = "cut-layer";
    layer.addEventListener("pointerdown", down);
    layer.addEventListener("pointermove", move);
    layer.addEventListener("pointerup", up);
    layer.addEventListener("pointercancel", up);
    layer.addEventListener("dblclick", (e) => {  // into the editing of that frame
      const r = layer.getBoundingClientRect(), hit = pick(e.clientX - r.left, e.clientY - r.top, r);
      if (hit && !pending && !sending) { choose(numbers()[hit.i]); document.querySelector('#tabs [data-tab="edit"]')?.click(); }
    });
    $("strip-box").append(layer);
    $("strip-box").classList.add("cutting");
    window.addEventListener("keydown", key, true);
    setBoxes(c.windows);
    selected = Math.max(0, +(document.querySelector("#strip-box .win.on")?.dataset.n || 1) - 1);
    draw();
    // the table opens on the chosen frame: in a scan frame by frame the first one may lie far down the pass
    requestAnimationFrame(() => layer?.querySelector(".cut-box.on, .cut-box")?.scrollIntoView({ block: "center" }));
  } finally { starting = false; }
}
function stop() {
  layer?.remove();
  layer = null;
  $("strip-box").classList.remove("cutting");
  window.removeEventListener("keydown", key, true);
}
const watch = () => ($("app").classList.contains("tab-cut") ? start() : stop());
new MutationObserver(watch).observe($("app"), { attributes: true, attributeFilter: ["class"] });
// the chosen frame follows a click on the row of frames below
document.addEventListener("click", (e) => { const card = e.target.closest("#filmstrip .card"); if (card && layer) { selected = numbers().indexOf(+card.dataset.n); draw(); } });
watch();

$("cut-start").hidden = true;  // no mode to enter: the boxes can always be moved
$("cut-apply").hidden = $("cut-cancel").hidden = true;
$("cut-edit").hidden = false;
// Auto crop: the server finds the picture inside every window of the holder and keeps that as the cut.
const trimmedWindow = ([x0, x1, y0, y1], trim) => { const dx = Math.round(((x1 - x0) * trim) / 100), dy = Math.round(((y1 - y0) * trim) / 100); return [x0 + dx, x1 - dx, y0 + dy, y1 - dy]; };
$("cut-auto").onclick = () => { pending = { trim: +$("cut-trim").value }; send(); };
$("cut-trim").value = localStorage.getItem("optiscan-cut-trim") || "0";  // the person's choice is the default from then on
$("cut-trim").onchange = () => {  // the boxes move at once; the frames are cut again behind
  localStorage.setItem("optiscan-cut-trim", $("cut-trim").value);
  const trim = +$("cut-trim").value;
  if (auto && layer) setBoxes(auto.windows_untrimmed.map((w) => trimmedWindow(w, trim)));
  pending = { trim };
  send();
};
$("cut-reset").onclick = async () => {
  await fetch("/api/cut/reset", { method: "POST", body: "{}" });
  location.reload();
};
