// The Export window: which frames go out, in which formats and into which folders. Each format is a "target" with a
// folder of its own: "next to the scan" (the server's export/<format>/ beside the pass) or a folder the person chose
// in the dialog of macOS (the file names there begin with the name of the scan). Export writes every ticked target,
// one after another. The targets are kept with the other choices of the page (prefs.js, key "export"); the frames
// ticked are kept for the scan open now. The Export button of the Edit window writes the targets for its frame.
import { pref, setPref } from "./prefs.js";

const $ = (id) => document.getElementById(id);
const FORMATS = { "tiff-prophoto": "TIFF 16 bit, ProPhoto RGB", tiff: "TIFF 16 bit, sRGB", jpeg: "JPEG full size", instagram: "JPEG for Instagram" };
const SHORT = { "tiff-prophoto": "TIFF ProPhoto", tiff: "TIFF sRGB", jpeg: "JPEG", instagram: "Instagram" };
const EXT = { "tiff-prophoto": "tif", tiff: "tif", jpeg: "jpg", instagram: "jpg" };
const SUB = { "tiff-prophoto": "tiff-prophoto", tiff: "tiff-srgb", jpeg: "jpeg", instagram: "instagram" };  // server.py EXPORT_FOLDERS
const BORDERS = { white: "White border", black: "Black border", crop: "Crop to 4:5" };

let scan = null;  // {name, path, frames} of the open scan
let ticked = new Set();

// The targets; the export options kept before there were targets (one format, one folder) become the first.
function targets() {
  const kept = pref("export", {});
  if (Array.isArray(kept.targets) && kept.targets.length) return kept.targets.map((t) => ({ ...t }));
  return [{ on: true, format: FORMATS[kept.format] ? kept.format : "tiff-prophoto", border: BORDERS[kept.border] ? kept.border : "white",
    ...(kept.folder ? { folder: kept.folder, folderText: kept.folderText } : {}) }];
}
const keep = (list) => setPref("export", { targets: list });
const lastPart = (path) => path.split("/").filter(Boolean).pop() || path;

// Two ticked targets that would write the same files: the same format twice into one folder, or two formats of one
// kind (the two TIFFs, JPEG and Instagram) into one chosen folder; next to the scan every format has a folder of its own.
function clash(list) {
  const seen = new Map();
  for (const t of list.filter((t) => t.on)) {
    const key = t.folder ? `${t.folder}|${EXT[t.format]}` : `|${t.format}`;
    if (seen.has(key)) {
      const into = t.folderText || t.folder || "the folder next to the scan", other = seen.get(key).format;
      return other === t.format ? `${SHORT[t.format]} is ticked twice into ${into}: untick or remove one.`
        : `${SHORT[other]} and ${SHORT[t.format]} would write the same files into ${into}: choose another folder for one of them.`;
    }
    seen.set(key, t);
  }
  return "";
}

function drawTargets() {
  const list = targets(), box = $("ex-targets");
  box.replaceChildren();
  list.forEach((t, i) => {
    const el = document.createElement("div");
    el.className = `ex-target${t.on ? "" : " idle"}`;
    el.innerHTML = `<div class="row"><input type="checkbox" class="on" title="Write this format at Export"${t.on ? " checked" : ""}>`
      + `<select class="fmt" title="Format">${Object.entries(FORMATS).map(([v, n]) => `<option value="${v}"${v === t.format ? " selected" : ""}>${n}</option>`).join("")}</select>`
      + `<button class="del" title="Remove this format"${list.length > 1 ? "" : " disabled"}>&times;</button></div>`
      + `<div class="row"${t.format === "instagram" ? "" : " hidden"}><select class="border" title="A portrait frame taller than 4:5">${Object.entries(BORDERS).map(([v, n]) => `<option value="${v}"${v === t.border ? " selected" : ""}>${n}</option>`).join("")}</select></div>`
      + `<div class="row"><button class="folder"></button><button class="default" title="Back to the folder next to the scan"${t.folder ? "" : " hidden"}>Default</button><button class="show" title="Show this folder in the Finder">Show</button></div>`
      + `<div class="where"></div>`;
    const folder = el.querySelector(".folder");
    folder.textContent = t.folder ? `Into ${lastPart(t.folderText || t.folder)}` : "Next to the scan";
    folder.title = t.folder ? `Into ${t.folderText || t.folder}, the name of the scan first in each file name. Click to choose another folder`
      : `Into export/${SUB[t.format]} beside the pass of each scan. Click to choose a folder`;
    el.querySelector(".where").textContent = t.folder ? (t.folderText || t.folder) : `export/${SUB[t.format]} beside the scan`;
    el.querySelector(".where").title = el.querySelector(".where").textContent;
    const change = (part) => { const now = targets(); now[i] = { ...now[i], ...part }; keep(now); drawTargets(); };
    el.querySelector(".on").onchange = (e) => change({ on: e.target.checked });
    el.querySelector(".fmt").onchange = (e) => change({ format: e.target.value });
    el.querySelector(".border").onchange = (e) => change({ border: e.target.value });
    el.querySelector(".del").onclick = () => { const now = targets(); now.splice(i, 1); keep(now); drawTargets(); };
    el.querySelector(".default").onclick = () => { const now = targets(); delete now[i].folder; delete now[i].folderText; keep(now); drawTargets(); };
    folder.onclick = async () => {
      try {
        const r = await fetch("/api/export-folder", { method: "POST", body: "{}" }), out = await r.json();
        if (!r.ok) throw new Error(out.error || r.status);
        if (!out.cancelled) change({ folder: out.path, folderText: out.text });
      } catch (e) { note(`No folder chosen: ${e.message}`); }
    };
    el.querySelector(".show").onclick = () => reveal(t);
    box.append(el);
  });
  const problem = clash(list);
  if (problem) note(problem);
  else if ($("ex-note").dataset.clash) note("");
  $("ex-note").dataset.clash = problem ? "1" : "";
}

async function reveal(t) {
  const sub = scan ? `${scan.path}/export/${SUB[t.format]}` : "";
  for (const path of t.folder ? [t.folder] : [sub, scan ? `${scan.path}/export` : "", scan?.path].filter(Boolean)) {
    const r = await fetch("/api/reveal", { method: "POST", body: JSON.stringify({ path }) });
    if (r.ok) return;
    if (r.status !== 404) { note(`Not shown: ${(await r.json()).error || r.status}`); return; }
  }
  note(t.folder ? `The folder ${t.folderText || t.folder} is not there any more: choose another.` : "No scan is open.");
}

function note(text, title = "") {
  $("ex-note").textContent = text;
  $("ex-note").title = title;
}

// ---------- the frames ----------
async function loadFrames() {
  const r = await fetch("/api/scan");
  const s = r.ok ? await r.json() : null;
  if (!s?.ready) { scan = null; drawFrames(); return; }
  const fresh = !scan || scan.name !== s.name || scan.frames.length !== s.frames.length;
  scan = { name: s.name, path: s.path, frames: s.frames, at: fresh || !scan ? Date.now() : scan.at };  // at: the thumbnails' version
  if (fresh) ticked = new Set(s.frames.map((f) => f.number));
  drawFrames();
}
function drawFrames() {
  const grid = $("ex-frames");
  grid.replaceChildren();
  $("ex-empty").textContent = scan ? "" : "No scan is open. Scan, or open one in the Scan window.";
  const v = scan?.at;
  for (const f of scan?.frames || []) {
    const card = document.createElement("div");
    card.className = `ex-card${ticked.has(f.number) ? " on" : ""}`;
    card.title = `Frame ${f.label ?? f.number}: click to tick or untick`;
    card.innerHTML = `<img alt="" src="/api/frame/${f.number}/thumb.jpg?v=${v}"><span>${f.label ?? f.number}</span><input type="checkbox"${ticked.has(f.number) ? " checked" : ""}>`;
    card.onclick = () => {
      const on = !ticked.has(f.number);
      on ? ticked.add(f.number) : ticked.delete(f.number);
      card.classList.toggle("on", on);
      card.querySelector("input").checked = on;
      count();
    };
    grid.append(card);
  }
  count();
}
function count() {
  const n = scan ? scan.frames.filter((f) => ticked.has(f.number)).length : 0;
  $("ex-count").textContent = scan ? `${n} of ${scan.frames.length} frames of ${scan.name} ticked` : "";
  $("ex-count").title = scan ? `The open scan: ${scan.path || scan.name}` : "";
  $("ex-go").disabled = !scan || !n;
  $("ex-all").disabled = $("ex-none").disabled = !scan;
}
$("ex-all").onclick = () => { ticked = new Set((scan?.frames || []).map((f) => f.number)); drawFrames(); };
$("ex-none").onclick = () => { ticked = new Set(); drawFrames(); };

// ---------- the work ----------
// numbers: the frames (null: every frame). Writes every ticked target in turn; the line under the button and the
// footer say how it went.
let running = false;
async function run(numbers) {
  if (running) return;
  const list = targets().filter((t) => t.on);
  const problem = clash(list);
  if (!list.length || problem) {
    const text = problem || "No format is ticked in the Export window.";
    note(text);
    $("saved").textContent = text;
    return;
  }
  running = true;
  $("ex-go").disabled = true;
  const done = [];
  try {
    await window.optiscanSave?.();
    for (const [i, t] of list.entries()) {
      const text = `Exporting ${SHORT[t.format]}${list.length > 1 ? ` (${i + 1} of ${list.length})` : ""}…`;
      note(text);
      $("saved").textContent = text;
      const r = await fetch("/api/export", { method: "POST", body: JSON.stringify({ ...(numbers ? { frames: numbers } : {}), format: t.format, border: t.border || "white", ...(t.folder ? { folder: t.folder } : {}) }) });
      const out = await r.json();
      if (!r.ok) throw new Error(`${SHORT[t.format]}: ${out.error || r.status}`);
      done.push({ t, out });
    }
    const files = done.reduce((n, d) => n + d.out.files.length, 0), seconds = done.reduce((n, d) => n + d.out.seconds, 0);
    const where = done.map((d) => `${SHORT[d.t.format]}: ${d.t.folder ? d.t.folderText || d.t.folder : `export/${SUB[d.t.format]} beside the scan`}`).join("; ");
    const title = done.map((d) => d.out.files.join(", ") + (d.out.note ? `. ${d.out.note}` : "")).join("\n");
    note(`${files} file${files === 1 ? "" : "s"} in ${Math.round(seconds)} s. ${where}`, title);
    $("saved").textContent = `Exported: ${files} file${files === 1 ? "" : "s"}`;
    $("saved").title = title;
  } catch (e) {
    note(`Export failed: ${e.message}${done.length ? ` (${done.map((d) => SHORT[d.t.format]).join(", ")} written)` : ""}`);
    $("saved").textContent = `Export failed: ${e.message}`;
  } finally {
    running = false;
    $("ex-go").disabled = false;
    count();
  }
}
window.optiscanExport = run;
$("ex-go").onclick = () => run(scan ? scan.frames.filter((f) => ticked.has(f.number)).map((f) => f.number) : []);
$("ex-add").onclick = () => {
  const now = targets(), used = new Set(now.map((t) => t.format));
  now.push({ on: true, format: Object.keys(FORMATS).find((f) => !used.has(f)) || "jpeg", border: "white" });
  keep(now);
  drawTargets();
};

// The window is filled when it is shown, and again when another scan opens while it shows.
const app = $("app");
let shown = false;
const look = () => {
  const now = app.classList.contains("tab-export");
  if (now && !shown) { drawTargets(); loadFrames(); }
  shown = now;
};
new MutationObserver(look).observe(app, { attributes: true, attributeFilter: ["class"] });
window.addEventListener("optiscan:opened", () => { if (shown) loadFrames(); });
drawTargets();
count();
look();  // the page may open on this window (tabs.js keeps the window of the last visit)
