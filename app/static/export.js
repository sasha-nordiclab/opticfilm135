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
const FITS = { crop: "Crop", pad: "Pad", none: "As is" };
const FIT_TITLES = { crop: "Crop: a frame that is not 4:5 is cut to 4:5, 1080 x 1350", pad: "Pad: the whole frame inside 4:5, the rest of the 1080 x 1350 canvas filled with the border colour", none: "As is: nothing cropped, nothing added; the frame only made smaller to fit 1080 x 1350" };
const COLOURS = { white: "White", black: "Black" };

let scan = null;  // {name, path, frames} of the open scan
let ticked = new Set();
let focus = 0;  // the target the preview shows
let lastFrame = 0;  // the frame clicked last: the one the preview shows (else the first ticked)

// The targets; the export options kept before there were targets (one format, one folder) become the first.
function targets() {
  const kept = pref("export", {});
  const list = Array.isArray(kept.targets) && kept.targets.length ? kept.targets.map((t) => ({ ...t }))
    : [{ on: true, format: FORMATS[kept.format] ? kept.format : "tiff-prophoto", border: kept.border,
      ...(kept.folder ? { folder: kept.folder, folderText: kept.folderText } : {}) }];
  // The Instagram options: what was once one choice "border" (white, black, crop) is now fit, size and colour.
  for (const t of list) {
    if (!FITS[t.fit]) t.fit = t.border === "crop" ? "crop" : "pad";
    t.colour = COLOURS[t.colour] ? t.colour : t.border === "black" ? "black" : "white";
    t.margin = Math.min(20, Math.max(0, Number.isFinite(+t.margin) ? +t.margin : 0));
    delete t.border;
  }
  return list;
}
// What is sent for a target: the options of POST /api/export and of the preview (fit, size and colour only for Instagram).
const options = (t) => ({ format: t.format, ...(t.format === "instagram" ? { border: t.colour, fit: t.fit, margin: t.margin, margin_colour: t.colour } : {}) });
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
      + `<div class="ig"${t.format === "instagram" ? "" : " hidden"}>`
      + `<div class="row"><span class="seg fit" title="What is done with a frame that is not 4:5">${Object.entries(FITS).map(([v, n]) => `<button data-v="${v}" title="${FIT_TITLES[v]}"${v === t.fit ? ' class="on"' : ""}>${n}</button>`).join("")}</span></div>`
      + `<div class="row"><label title="Border: a margin round the picture on all four sides, in per cent of its shorter side (0 to 20)">Border <input type="number" class="margin" min="0" max="20" step="0.5" value="${t.margin}"> %</label>`
      + `<span class="seg quick"><button data-m="5" title="A border of 5 %">5</button><button data-m="10" title="A border of 10 %">10</button></span></div>`
      + `<div class="row"><span class="seg colour" title="The colour of the border and of the padding">${Object.entries(COLOURS).map(([v, n]) => `<button data-v="${v}"${v === t.colour ? ' class="on"' : ""}>${n}</button>`).join("")}</span></div></div>`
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
    el.querySelectorAll(".fit button").forEach((b) => (b.onclick = () => change({ fit: b.dataset.v })));
    el.querySelectorAll(".colour button").forEach((b) => (b.onclick = () => change({ colour: b.dataset.v })));
    el.querySelectorAll(".quick button").forEach((b) => (b.onclick = () => change({ margin: +b.dataset.m })));
    el.querySelector(".margin").onchange = (e) => change({ margin: Math.min(20, Math.max(0, +e.target.value || 0)) });
    el.addEventListener("pointerdown", () => { if (focus !== i) { focus = i; schedulePreview(); } });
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
  schedulePreview();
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

// ---------- the preview: the chosen frame as the chosen format writes it, a little after the last change ----------
let previewTimer = 0, previewSeq = 0;
function schedulePreview() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(drawPreview, 350);
}
async function drawPreview() {
  const box = $("ex-preview"), list = targets();
  const n = scan && ticked.has(lastFrame) ? lastFrame : scan?.frames.find((f) => ticked.has(f.number))?.number;
  const t = list[focus] || list[0];
  box.hidden = !n || !t;
  if (box.hidden) return;
  const seq = ++previewSeq, q = new URLSearchParams({ frame: n, ...options(t) });
  $("ex-preview-note").textContent = `Frame ${n}, ${SHORT[t.format]}…`;
  try {
    const r = await fetch(`/api/export/preview?${q}`);
    if (seq !== previewSeq) return;
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.status);
    const dust = r.headers.get("X-Dust"), url = URL.createObjectURL(await r.blob());
    const img = $("ex-preview-img");
    if (img.dataset.url) URL.revokeObjectURL(img.dataset.url);
    img.src = img.dataset.url = url;
    $("ex-preview-note").textContent = `Frame ${n}, ${SHORT[t.format]}${dust === "marks" ? ". Dust repair is made at export" : dust === "repaired" ? ". Dust repaired" : ""}`;
  } catch (e) {
    if (seq === previewSeq) $("ex-preview-note").textContent = `No preview: ${e.message}`;
  }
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
      if (on) lastFrame = f.number;
      schedulePreview();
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
  if (!n) $("ex-preview").hidden = true;
  $("ex-all").disabled = $("ex-none").disabled = !scan;
}
$("ex-all").onclick = () => { ticked = new Set((scan?.frames || []).map((f) => f.number)); drawFrames(); schedulePreview(); };
$("ex-none").onclick = () => { ticked = new Set(); drawFrames(); };

// ---------- the work ----------
// numbers: the frames (null: every frame). Writes every ticked target in turn; the line under the button and the
// footer say how it went. While a format is written the server is asked how far it is (GET /api/export): a frame with
// dust marked in it is repaired first, which takes minutes the first time.
let running = false;
const plural = (n) => (n === 1 ? "" : "s");
const clock = (sec) => `${Math.floor(sec / 60)}:${String(Math.floor(sec % 60)).padStart(2, "0")}`;
// The bar under the Export button: which frame of how many, its file, the time gone and left, the dust repair.
function progress(text, s) {
  const dust = s.what === "dust" && s.total ? s.done / s.total : 0;
  const of = s.of || 1, at = s.at || 1;
  const bar = $("ex-progress");
  bar.hidden = false;
  bar.querySelector("progress").value = Math.min(1, (at - 1 + dust) / of);
  bar.querySelector(".what").textContent = text;
  bar.querySelector(".frame").textContent = `frame ${at} of ${of}${s.file ? ` \u00b7 ${s.file}` : ""}`;
  bar.querySelector(".time").textContent = `${clock(s.elapsed || 0)} gone \u00b7 ${s.eta == null ? "estimating\u2026" : `${clock(s.eta)} left`}`;
  bar.querySelector(".dust").textContent = s.what === "dust" ? `Repairing dust ${Math.round(100 * dust)} %` : "";
  return `${text}: frame ${at} of ${of}${s.what === "dust" ? `, repairing dust ${Math.round(100 * dust)} %` : ""}\u2026`;
}
// What the answers say about the dust marked in the frames: where it was repaired, and where it could not be and why.
function dustText(done) {
  const repaired = [...new Set(done.flatMap((d) => d.out.dust?.repaired || []))];
  const failed = new Map();
  for (const d of done) for (const u of d.out.dust?.unrepaired || []) if (!failed.has(u.frame)) failed.set(u.frame, u.why);
  return [repaired.length ? `Dust repaired in frame${plural(repaired.length)} ${repaired.join(", ")}.` : "",
    ...[...failed].map(([frame, why]) => `Dust NOT repaired in frame ${frame}: ${why}.`)].filter(Boolean).join(" ");
}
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
      const text = `Exporting ${SHORT[t.format]}${list.length > 1 ? ` (${i + 1} of ${list.length})` : ""}`;
      const say = (line) => { note(line); $("saved").textContent = line; };
      say(`${text}…`);
      let asking = true;
      const poll = setInterval(async () => {
        try {
          const s = await (await fetch("/api/export")).json();
          if (asking && s.running && s.format === t.format) say(progress(text, s));
        } catch { /* asked again at the next tick */ }
      }, 500);
      let r, out;
      try {
        r = await fetch("/api/export", { method: "POST", body: JSON.stringify({ ...(numbers ? { frames: numbers } : {}), ...options(t), ...(t.folder ? { folder: t.folder } : {}) }) });
        out = await r.json();
      } finally {
        asking = false;
        clearInterval(poll);
        $("ex-progress").hidden = true;
      }
      if (!r.ok) throw new Error(`${SHORT[t.format]}: ${out.error || r.status}`);
      done.push({ t, out });
    }
    const files = done.reduce((n, d) => n + d.out.files.length, 0), seconds = done.reduce((n, d) => n + d.out.seconds, 0);
    const where = done.map((d) => `${SHORT[d.t.format]}: ${d.t.folder ? d.t.folderText || d.t.folder : `export/${SUB[d.t.format]} beside the scan`}`).join("; ");
    const title = done.map((d) => d.out.files.join(", ") + (d.out.note ? `. ${d.out.note}` : "")).join("\n");
    const dust = dustText(done);  // said in the line itself, not in its tooltip: dust left in a file is to be seen
    note(`${files} file${plural(files)} in ${Math.round(seconds)} s. ${where}${dust ? `. ${dust}` : ""}`, title);
    $("saved").textContent = `Exported: ${files} file${plural(files)}${dust ? `. ${dust}` : ""}`;
    $("saved").title = title;
    $("ex-delete").hidden = false;  // an export is done: the temporary project can go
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

// ---------- deleting the project: the strip just scanned is temporary ----------
// Asked inside the page (a dialog): which folder, how large, that it cannot be undone. Keep is the default, and so is
// closing the question. The Mac app asks the same when its window is closed with a scan open (window.optiscanClosing).
const ask = $("project-ask");
const size = (bytes) => (bytes >= 1e9 ? `${(bytes / 1e9).toFixed(1)} GB` : bytes >= 1e6 ? `${Math.round(bytes / 1e6)} MB` : `${Math.max(1, Math.round(bytes / 1e3))} kB`);
let closing = false;  // asked because the app is being closed: whatever is answered, the app closes then
const quit = () => window.pywebview?.api?.quit?.();
async function askProject(forClosing) {
  closing = !!forClosing;
  let info;
  try {
    const r = await fetch("/api/project");
    info = await r.json();
    if (!r.ok) throw new Error(info.error || r.status);
  } catch (e) {
    if (closing) quit();  // nothing to ask about (no scan open)
    else { note(`Delete project: ${e.message}`); }
    return false;
  }
  $("project-ask-error").hidden = true;
  const del = $("project-delete");
  if (info.exports_inside) {
    if (closing) { quit(); return false; }  // nothing can be deleted: the app just closes
    $("project-ask-text").textContent = `Exported files lie inside ${info.folder}. Deleting it would delete them too, so it stays. Export into another folder first (Export, Into a folder), or keep the project.`;
    del.hidden = true;
  } else {
    $("project-ask-text").textContent = `Delete the scan ${info.name} (${size(info.bytes)}) for good? The folder ${info.folder} and everything in it will be removed. This cannot be undone. Exported files in other folders are not touched.`;
    del.hidden = false;
  }
  del.dataset.name = info.name;
  ask.showModal();
  $("project-keep").focus();
  return true;
}
ask.addEventListener("close", () => { if (closing && ask.returnValue !== "deleted") quit(); });  // Keep, Esc: kept, and the app closes
$("project-keep").onclick = () => ask.close("keep");
$("project-delete").onclick = async () => {
  const del = $("project-delete");
  del.disabled = true;
  try {
    const r = await fetch("/api/project/delete", { method: "POST", body: JSON.stringify({ confirm: del.dataset.name }) });
    const out = await r.json();
    if (!r.ok) throw new Error(out.error || r.status);
    ask.close("deleted");
    if (closing) { quit(); return; }
    sessionStorage.removeItem("optiscan-frame-picks");
    sessionStorage.setItem("optiscan-tab", "scan");
    location.reload();  // every window anew, with nothing open
  } catch (e) {
    $("project-ask-error").textContent = `Not deleted: ${e.message}`;
    $("project-ask-error").hidden = false;
  } finally {
    del.disabled = false;
  }
};
$("ex-delete").onclick = () => askProject(false);
window.optiscanClosing = () => { askProject(true); return true; };  // the app's window is closing with a scan open
$("ex-go").onclick = () => run(scan ? scan.frames.filter((f) => ticked.has(f.number)).map((f) => f.number) : []);
$("ex-add").onclick = () => {
  const now = targets(), used = new Set(now.map((t) => t.format));
  now.push({ on: true, format: Object.keys(FORMATS).find((f) => !used.has(f)) || "jpeg", fit: "pad", colour: "white", margin: 0 });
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
