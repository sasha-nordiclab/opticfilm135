// The "Scan quality" section: how full the exposure was (bars, clipping, advice) and the real sharpness of
// the frame shown. Reads /api/scan (fill of the opened scan), the scanner snapshot that scanner.js passes on
// as the window event "optiscan:snapshot" (live fill during a scan) and /api/frame/<n>/sharpness.
// Nothing here talks to the scanner; "Set exposure" only sets the select of the Scanner section.
const $ = (id) => document.getElementById(id);
const NAMES = { red: "Red", green: "Green", blue: "Blue" };
const HEADROOM = 0.9;      // meter.HEADROOM: the thinnest place of the film should stay below this share of the scale
const LOW = 0.5;           // the range to keep the brightest channel in starts at this share of the headroom: below it a stop of the scale is unused
const SHOW_CLIPPED = 0.001; // a clipped share above this is shown red and advised against

let stored = null, live = null, scanning = false;

const pct = (v) => `${Math.round(100 * v)} %`;
const clipText = (v) => (v >= 0.01 ? `${(100 * v).toFixed(1)} %` : `${(100 * v).toFixed(2)} %`);

// ---------- the bars ----------
function bars(f) {
  const box = $("q-bars");
  box.replaceChildren();
  if (!f) return;
  const top = f.headroom ?? HEADROOM, low = top * LOW;
  const lead = f.channels.reduce((a, b) => (b.peak > a.peak ? b : a));  // the exposure is one for all: the brightest channel sets it
  const where = (v) => (v > top ? "over" : v < low ? "under" : "good");
  // The picture is inside what the scanner can read when nothing is cut off at either end of the scale.
  const cutTop = (ch) => ch.clipped > SHOW_CLIPPED, cutBottom = (ch) => (ch.zero ?? 0) > SHOW_CLIPPED;
  const fits = document.createElement("div");
  fits.className = "yn";
  const inside = !f.channels.some((ch) => cutTop(ch) || cutBottom(ch));
  fits.title = "Whether the frames, from their darkest to their lightest place, are inside what the scanner can read: nothing cut off at the top of the scale or at zero";
  fits.innerHTML = `<span>Picture in range</span><b class="${inside ? "yes" : "no"}">${inside ? "Yes" : "No"}</b>`;
  box.append(fits);
  for (const ch of f.channels) {
    const row = document.createElement("div");
    row.className = "q-row";
    const name = document.createElement("span");
    name.textContent = ch.name[0].toUpperCase();
    const bar = document.createElement("div");
    bar.className = `q-bar ${ch.name}`;
    const verdict = ch !== lead ? "The exposure is set by the brightest channel, not this one."
      : { good: "It is inside the range.", under: "Below the range: a longer exposure would give less noise.", over: "Above the range: the thinnest film may clip, use a shorter exposure." }[where(ch.peak)];
    const from = ch.floor ?? 0;
    const ends = cutTop(ch) ? ` Cut off at the top in ${clipText(ch.clipped)} of the picture.` : cutBottom(ch) ? ` Cut off at zero in ${clipText(ch.zero)} of the picture.` : "";
    bar.title = `${NAMES[ch.name]}: the picture takes ${pct(from)} to ${pct(ch.peak)} of the scale (coloured part: densest to thinnest film; white mark: the thinnest), typical ${pct(ch.typical)} (dark mark).${ends} `
      + `Lighter band: where to keep the mark of the brightest channel, ${pct(low)} to ${pct(top)}. ${verdict}`;
    const zone = document.createElement("div");
    zone.className = "q-zone";
    zone.style.left = `${100 * low}%`;
    zone.style.width = `${100 * (top - low)}%`;
    const fillPart = document.createElement("div");
    fillPart.className = "q-fill";
    fillPart.style.left = `${Math.min(100, 100 * from)}%`;
    fillPart.style.width = `${Math.max(0.5, Math.min(100, 100 * ch.peak) - 100 * from)}%`;
    const mid = document.createElement("div");
    mid.className = "q-mid";
    mid.style.left = `${Math.min(100, 100 * ch.typical)}%`;
    const peak = document.createElement("div");
    peak.className = "q-peak";
    peak.style.left = `${Math.min(100, 100 * ch.peak)}%`;
    const tick = document.createElement("div");
    tick.className = "q-tick";
    tick.style.left = `${100 * top}%`;
    bar.append(zone, fillPart, mid, tick, peak);
    const num = document.createElement("span");
    num.className = "q-num";
    num.textContent = pct(ch.peak);
    if (ch === lead) num.classList.add(where(ch.peak));
    row.append(name, bar, num);
    if (cutTop(ch) || cutBottom(ch)) {
      const clip = document.createElement("span");
      clip.className = "q-clip";
      clip.textContent = cutTop(ch) ? `clips ${clipText(ch.clipped)}` : `zero ${clipText(ch.zero)}`;
      row.append(clip);
    }
    box.append(row);
  }
}

// ---------- the advice ----------
function advice(f, isLive) {
  const text = $("q-advice"), button = $("q-set");
  button.hidden = true;
  if (!f) { text.textContent = ""; return; }
  const lead = isLive ? "So far (whole strip, rough): " : "";
  const worst = pct(f.worst_peak);
  if (f.basis === "level") {
    text.textContent = `${lead}Brightest places at ${worst} of the scale (plain sample level). ${f.note || ""}`;
    return;
  }
  const n = f.exposure, rec = f.recommended;
  const clipped = f.channels.filter((c) => c.clipped > SHOW_CLIPPED);
  let line;
  if (clipped.length) {
    const who = clipped.map((c) => `${NAMES[c.name]} clips in ${clipText(c.clipped)} of the picture`).join(", ");
    line = rec < n ? `${who}. Scan again with exposure ${rec}.` : `${who}, and exposure ${n} is the lowest there is.`;
  } else if (rec > n) {
    line = `Exposure ${n} used the scale to ${worst}. Exposure ${rec} would fit${f.at ? ` (${pct(f.at[rec])})` : ""}.`;
  } else if (rec < n) {
    line = `Exposure ${n} reached ${worst}, above the ${pct(f.headroom ?? HEADROOM)} line. Exposure ${rec} keeps below it.`;
  } else {
    line = `Exposure ${n} used the scale to ${worst}. That is the best fit.`;
  }
  text.textContent = lead + line;
  const select = $("sc-exposure");
  if (rec != null && select && select.value !== String(rec) && !select.disabled) {
    button.textContent = `Set exposure ${rec}`;
    button.dataset.value = rec;
    button.hidden = false;
  }
}

$("q-set").onclick = () => {
  const select = $("sc-exposure");
  select.value = $("q-set").dataset.value;
  select.dispatchEvent(new Event("change"));  // scanner.js keeps it as the default; nothing is started
  show();
};

function show() {
  const f = scanning && live ? live : stored;
  bars(f);
  advice(f, scanning && !!live);
}

// ---------- the opened scan ----------
async function loadFill() {
  try {
    const info = await (await fetch("/api/scan")).json();
    if (info.ready) { stored = info.fill || null; show(); return; }
  } catch (e) { /* the server is busy; ask again */ }
  setTimeout(loadFill, 1000);
}
loadFill();

// ---------- the scan running ----------
window.addEventListener("optiscan:snapshot", (e) => {
  const s = e.detail;
  scanning = s.busy === "scan" && !!s.pass;
  live = scanning ? s.pass.fill || null : null;
  show();
});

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
window.addEventListener("optiscan:frame", (e) => { if (e.detail?.frame) sharpness(e.detail.frame); });
