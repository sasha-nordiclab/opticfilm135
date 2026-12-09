// The "Calibration" section: what is stored about the sensor of this scanner (read noise, bad pixels left out of
// every picture) and the two ways to make it: a quick pass over an empty holder, or the dark and white lines that
// every scan already carries. Needs /api/calibration, /api/calibration/from-scan, /api/scanner/calibrate and the
// scanner snapshot that scanner.js passes on as the window event "optiscan:snapshot".
const $ = (id) => document.getElementById(id);
let state = null, snap = null, scanName = null, target = null;  // target: what /api/open and from-scan take for the open scan

async function load() {
  try { state = await (await fetch("/api/calibration")).json(); } catch (e) { return; }
  show();
}

function show() {
  const box = $("cal-state");
  box.replaceChildren();
  const line = (text) => { const d = document.createElement("div"); d.textContent = text; box.append(d); return d; };
  if (!state || !state.date) {
    line("Not calibrated");
  } else {
    const s = state.summary || {};
    const noise = ["red", "green", "blue"].map((c) => (s[c] ? s[c].dark_noise.toFixed(0) : "?")).join(" / ");
    line(`Calibrated ${state.date.replace("T", " ").slice(0, 16)}`);
    line(`Read noise R/G/B ${noise} counts`);
    const n = state.columns.length;
    line(n ? `${n} sensor ${n === 1 ? "pixel is" : "pixels are"} left out of every picture` : "No bad sensor pixels");
    if (scanName && state.columns.length && state.applied !== state.date) {
      const again = line("The open scan was made without it: ");
      const b = document.createElement("button");
      b.textContent = "Open again";
      b.title = "Open the scan again with the bad sensor pixels left out";
      b.onclick = async () => {
        await fetch("/api/open", { method: "POST", body: JSON.stringify(target) });
        location.reload();
      };
      again.append(b);
    }
  }
  const busy = !!snap?.busy;
  $("cal-run").disabled = busy || !snap?.connected;
  $("cal-scan").disabled = busy || !scanName;
}

$("cal-run").onclick = async () => {
  $("cal-run").disabled = true;
  try {
    window.dispatchEvent(new Event("optiscan:reset-live"));  // scanner.js: the live strip starts again
    await (await fetch("/api/scanner/calibrate", { method: "POST", body: "{}" })).json();
  } catch (e) { /* the next snapshot says what happened */ }
};
$("cal-scan").onclick = async () => {
  const res = await fetch("/api/calibration/from-scan", { method: "POST", body: JSON.stringify(target) });
  const data = await res.json();
  if (!res.ok) { $("cal-state").textContent = data.error || "Could not calibrate from this scan"; return; }
  location.reload();
};

window.addEventListener("optiscan:snapshot", (e) => {
  const before = snap;
  snap = e.detail;
  if (before?.busy === "calibrate" && !snap.busy) load();  // a new calibration was stored
  else show();
});
fetch("/api/scan").then((x) => x.json()).then((info) => { scanName = info.name || null; target = info.elsewhere ? { path: info.path } : { name: info.name }; show(); }).catch(() => {});
load();
