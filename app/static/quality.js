// The "Scan quality" section: for every frame of the opened scan a small set of bars (red, green, blue: how full
// the sensor was, or gets at the exposure chosen for the frame in "Frame by frame") and the sharpness of the frame
// shown. Reads /api/scan and /api/frame/<n>/sharpness|noise; hears the scanner snapshot that scanner.js passes on
// ("optiscan:snapshot") only to know that a pass is under way. Nothing here talks to the scanner.
const $ = (id) => document.getElementById(id);
const NAMES = { red: "Red", green: "Green", blue: "Blue" };
const HEADROOM = 0.9;      // meter.HEADROOM: the thinnest place of the film should stay below this share
const LOW = 0.5;           // the range to keep the fullest colour in starts at this share of the headroom
const SHOW_CLIPPED = 0.001; // a clipped share above this is shown red

let scanning = false;
const pct = (v) => `${Math.round(100 * v)} %`;

let frameNow = 0, frameFills = {}, chosen = {};
const frameNoise = {};
window.addEventListener("optiscan:exposures", (e) => { chosen = e.detail || {}; show(); });
const stops = (a, b) => (a > 0 && b > 0 ? Math.log2(a / b).toFixed(1) : "–");

// The bars of a frame show how full the sensor is: the share of the converter's scale or of the pixel's well,
// whichever is fuller (at the gain of the long exposures red, green and blue fill the pixel before the converter).
const sensor = (f, e) => (f.well && f.basis === "film" ? f.well[e > 2 ? 1 : 0].map((w) => Math.max(1, w)) : [1, 1, 1]);
function onSensor(f, each, k = [1, 1, 1]) {  // each: the exposure of every colour
  return f.channels.map((ch, i) => {
    const w = sensor(f, each[i])[i] * k[i];
    return { ...ch, peak: ch.peak * w, typical: ch.typical * w, floor: (ch.floor ?? 0) * w };
  });
}
function atChosen(n, f) {
  const c = chosen[n], g = f.line_gain;
  if (Object.keys(chosen).length !== Object.keys(frameFills).length) return null;  // a scan of some frames only: its numbers are not the plan's
  if (!c || !g || !f.exposure || f.basis !== "film" || c.each.every((e) => Math.abs(e - f.exposure) < 0.05)) return null;
  const level = (x) => x * (x > 2 ? g[1] : g[0]);
  return { exposure: c.exposure, each: c.each, optiscan: c.optiscan, channels: onSensor(f, c.each, c.each.map((e) => level(e) / level(f.exposure))) };
}
// A frame scanned by several passes (OptiScan): every colour as full as the sensor was in the longest of the passes
// that did not cut it off, which is the pass the join takes most of that colour from.
function joined(f) {
  const g = f.line_gain, sweep = f.passes;
  if (!sweep || sweep.length < 2 || !g || !f.exposure || f.basis !== "film") return null;
  const level = (x) => x * (x > 2 ? g[1] : g[0]), at = (e) => onSensor(f, [e, e, e], Array(3).fill(level(e) / level(f.exposure)));
  const each = f.channels.map((ch, i) => Math.max(f.exposure, ...sweep.filter((e) => at(e)[i].peak <= 1)));
  if (each.every((e) => Math.abs(e - f.exposure) < 0.05)) return null;
  return { exposure: f.exposure, each, optiscan: true, done: true, channels: onSensor(f, each, each.map((e) => level(e) / level(f.exposure))) };
}
function hint(n, f) {
  const nz = frameNoise[n], will = atChosen(n, f), os = will ? null : joined(f);
  const lines = f.channels.map((ch, i) => {
    const z = nz && nz[i];
    return `${NAMES[ch.name]}: ${Math.round(100 * (ch.floor ?? 0))}–${Math.round(100 * ch.peak)} % of the scale, ${stops(ch.peak, ch.floor ?? 0)} stops`
      + (z ? `; signal to noise ${Math.round(z.snr)}, ${Math.round(z.dense_snr)} in the densest film; ${stops(ch.peak * 65535, z.dense_noise)} stops above the noise` : "");
  });
  const then = (will ? `\n${will.optiscan ? "With OptiScan" : `At exposure ${will.exposure}`}, worked out from this pass, the sensor is full to: ${will.channels.map((ch, i) => `${NAMES[ch.name].toLowerCase()} ${pct(ch.peak)}${will.optiscan ? ` (pass at ${will.each[i]})` : ""}`).join(", ")}.` : "")
    + (os ? `\nScanned with OptiScan, passes at ${f.passes.join(", ")}. The bars show every colour in the longest pass that did not cut it off: ${os.channels.map((ch, i) => `${NAMES[ch.name].toLowerCase()} ${pct(ch.peak)} at ${os.each[i]}`).join(", ")}. The mark is the first pass.` : "")
    + "\nThe bars show how full the sensor is: the pixel or the converter, whichever fills first.";
  return `Frame ${window.optiscanLabel?.(n) ?? n}, as scanned at exposure ${f.exposure ?? "?"}\n${lines.join("\n")}\nNoise is that of the scanner and the grain of the film together.${then}`;
}
function frameSets(on) {
  const box = $("q-sets");
  box.replaceChildren();
  if (!on) return;
  const any = Object.entries(frameFills).some(([n, f]) => atChosen(n, f));
  const os = !any && Object.values(frameFills).some((f) => joined(f));
  const head = document.createElement("div");
  head.className = "note";
  const none = !Object.keys(frameFills).length;
  head.textContent = scanning ? "Measured after the pass" : none ? "No scan open"
    : any ? "Fill at the chosen exposures (mark: as scanned)" : os ? "Sensor fill, each colour in its OptiScan pass (mark: first pass)" : "Sensor fill as scanned";
  box.append(head);
  box.classList.toggle("waiting", scanning);
  for (const [n, measured] of Object.entries(frameFills)) {
    const asScanned = onSensor(measured, Array(3).fill(measured.exposure ?? 1));
    const will = atChosen(n, measured) || joined(measured), f = { ...measured, channels: will ? will.channels : asScanned };
    const top = f.headroom ?? HEADROOM, low = top * LOW;
    const lead = f.channels.reduce((a, b) => (b.peak > a.peak ? b : a));
    const set = document.createElement("div");
    set.className = `q-set${+n === frameNow ? " on" : ""}`;
    set.title = hint(n, measured);
    const cut = f.channels.some((ch) => ch.clipped > SHOW_CLIPPED || (ch.zero ?? 0) > SHOW_CLIPPED) || (will && lead.peak >= 1);
    let html = `<span class="q-set-n">${window.optiscanLabel?.(n) ?? n}</span><div class="q-set-bars">`;
    f.channels.forEach((ch, i) => {
      const from = Math.min(100, 100 * (ch.floor ?? 0)), was = asScanned[i];
      html += `<div class="q-bar mini ${ch.name}"><div class="q-zone" style="left:${100 * low}%;width:${100 * (top - low)}%"></div>`
        + `<div class="q-fill" style="left:${from}%;width:${Math.max(0.5, Math.min(100, 100 * ch.peak) - from)}%"></div>`
        + (will ? `<div class="q-was" style="left:${Math.min(100, 100 * was.peak)}%"></div>` : "")
        + `<div class="q-tick" style="left:${100 * top}%"></div></div>`;
    });
    const where = lead.peak > top ? "over" : lead.peak < low ? "under" : "good";
    html += `</div><span class="q-num ${cut ? "over" : where}">${will ? `<i>${will.done ? "OS" : `×${will.exposure}${will.optiscan ? " OS" : ""}`}</i> ` : ""}${pct(lead.peak)}</span>`;
    set.innerHTML = html;
    set.onclick = () => document.querySelector(`#strip-box .win[data-n="${n}"]`)?.click();  // chooses the frame for the whole page
    box.append(set);
  }
}

function show() { frameSets(true); }

// ---------- the opened scan ----------
async function loadFill() {
  try {
    const info = await (await fetch("/api/scan")).json();
    if (info.ready) {
      frameFills = Object.fromEntries((info.frames || []).filter((f) => f.fill).map((f) => [f.number, f.fill]));
      show();
      measureNoise();
      return;
    }
    if (info.error === "no scan") { show(); return; }
  } catch (e) { /* the server is busy; ask again */ }
  setTimeout(loadFill, 1000);
}
show();
loadFill();
// another scan was opened in this page (scanner.js): nothing measured on the one before holds
window.addEventListener("optiscan:opened", () => {
  sharpCache.clear();
  for (const n of Object.keys(frameNoise)) delete frameNoise[n];
  loadFill();
});

// ---------- a pass under way: the sets stay where they are, dimmed; the new scan brings its own when it opens ----------
let pressed = 0;
window.addEventListener("optiscan:pass-start", () => { pressed = 6; setScanning(true); });
window.addEventListener("optiscan:snapshot", (e) => {
  if (e.detail.busy === "scan") pressed = 0;
  setScanning(e.detail.busy === "scan" || pressed-- > 0);
});
function setScanning(on) {
  if (on === scanning) return;  // the snapshot comes every half second: draw only on a change
  scanning = on;
  show();
}

// ---------- the sharpness of the frame shown ----------
const sharpCache = new Map();
let wanted = 0;
function describe(r) {
  const axis = (a) => (a.status === "cutoff" ? `~${a.detail_dpi} dpi` : a.status === "full" ? `full ${r.nominal_dpi} dpi` : "no detail above the noise");
  if (r.across.status === "flat" && r.along.status === "flat") return "Sharpness: flat picture, nothing to measure";
  return `Sharpness: detail to ${axis(r.across)} across, ${axis(r.along)} along (of ${r.nominal_dpi})`;
}
async function sharpness(n) {
  wanted = n;
  const line = $("q-sharp");
  if (!sharpCache.has(n)) {
    line.textContent = "Sharpness: measuring…";
    sharpCache.set(n, fetch(`/api/frame/${n}/sharpness`).then((r) => (r.ok ? r.json() : Promise.reject(r.status))));
  }
  try {
    const r = await sharpCache.get(n);
    if (wanted === n) line.textContent = describe(r);
  } catch (e) {
    sharpCache.delete(n);
    if (wanted === n) line.textContent = "Sharpness: not measured";
  }
}
// ---------- the signal to noise of the frames: measured one after another, for the hints of the sets ----------
let noiseRun = 0;
async function measureNoise() {
  const run = ++noiseRun;
  for (const n of Object.keys(frameFills)) {
    if (frameNoise[n]) continue;
    try {
      const r = await fetch(`/api/frame/${n}/noise`).then((x) => (x.ok ? x.json() : Promise.reject(x.status)));
      if (run !== noiseRun) return;
      if (r.channels.length) frameNoise[n] = r.channels;
      const set = $("q-sets").querySelectorAll(".q-set")[Object.keys(frameFills).indexOf(n)];
      if (set) set.title = hint(n, frameFills[n]);
    } catch (e) { return; }
  }
}
window.addEventListener("optiscan:frame", (e) => { if (e.detail?.frame) { frameNow = e.detail.frame; show(); sharpness(e.detail.frame); } });
