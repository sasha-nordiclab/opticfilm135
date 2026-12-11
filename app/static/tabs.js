// The windows of the editor. "Scan": the scanner, the quality of the scan, the calibration; the pass is shown large
// and raw, the negative as the sensor read it. "Cut table": the same pass as a positive with the frame boxes, to set
// where the frames are cut and which way up they are. "Edit": the corrections of the frames. "Export": which frames
// go out, in which formats, into which folders (export.js). "Dust":
// a page of its own (dust.html) shown in place of the editor, loaded anew at every switch for the scan and the frame
// open now. The first four are the same page: a class on #app says which parts show (style.css).
const $ = (id) => document.getElementById(id);
const tabs = $("tabs"), app = $("app"), dust = $("dust-tab"), strip = $("strip-img");
const KEPT = "optiscan-tab";
let now = "scan";

// The picture of the pass: large and raw in Scan, large and positive on the cut table, the small strip in Edit.
const PICTURE = { scan: "/api/strip.jpg?size=table&look=raw", cut: "/api/strip.jpg?size=table", edit: "/api/strip.jpg" };
function stripPicture() {
  const src = strip.getAttribute("src") || "";
  if (!src.startsWith("/api/strip.jpg") || !PICTURE[now]) return;
  const v = /[?&](v=\d+)/.exec(src)?.[1];  // main.js: which scan, so that another scan is asked for anew
  const want = v ? `${PICTURE[now]}${PICTURE[now].includes("?") ? "&" : "?"}${v}` : PICTURE[now];
  if (src !== want) strip.src = want;
}
new MutationObserver(stripPicture).observe(strip, { attributes: true, attributeFilter: ["src"] });
strip.addEventListener("load", () => {
  if (strip.naturalWidth) $("strip-box").style.setProperty("--strip-ratio", `${strip.naturalWidth} / ${strip.naturalHeight}`);
});

function show(tab) {
  sessionStorage.setItem(KEPT, tab);
  if (window.optiscanStale && tab !== now && (tab !== "cut" || window.optiscanStale === "scan")) { location.reload(); return; }  // the frames were cut again (cut.js): the other windows are loaded anew
  now = tab;
  for (const b of tabs.querySelectorAll("button")) b.classList.toggle("on", b.dataset.tab === tab);
  app.style.display = tab === "dust" ? "none" : "";
  for (const t of ["scan", "cut", "edit", "export"]) app.classList.toggle(`tab-${t}`, tab === t);
  dust.hidden = tab !== "dust";
  if (tab === "dust") {
    const on = document.querySelector("#filmstrip .card.on span");
    dust.src = `dust.html?${Date.now()}#frame=${on ? parseInt(on.textContent, 10) || 1 : 1}`;
    dust.onload = () => dust.contentWindow.focus();
  } else {
    dust.removeAttribute("src");
    window.focus();
    stripPicture();
    window.dispatchEvent(new Event("resize"));  // the picture area was hidden: it is measured again
  }
}

for (const b of tabs.querySelectorAll("button")) b.onclick = () => show(b.dataset.tab);
// A double click on a frame of the cut table opens it in the Edit window.
$("strip-box").addEventListener("dblclick", (e) => { if (now === "cut" && e.target.closest(".win")) show("edit"); });

// Turning on the cut table: the buttons of the Edit window do the work, for the frame chosen there.
$("turn-left").onclick = () => $("rot-left").click();
$("turn-right").onclick = () => $("rot-right").click();
$("turn-auto").onclick = async () => {
  $("turn-auto").disabled = true;
  $("turn-note").textContent = "Looking at the frames…";
  let a;
  try { a = await (await fetch("/api/upright", { method: "POST" })).json(); } catch { a = { error: "The editor did not answer" }; }
  if (a.error) { $("turn-note").textContent = a.error; $("turn-auto").disabled = false; return; }
  const unsure = Object.entries(a.turns).filter(([, t]) => t === null).map(([n]) => window.optiscanLabel?.(n) ?? n);
  sessionStorage.setItem("optiscan-turn-note", unsure.length ? `No clear top in frame ${unsure.join(", ")}: left as ${unsure.length > 1 ? "they were" : "it was"}.` : "Every frame turned by its bright side.");
  location.reload();  // the frames are read again with their new turns
};
$("turn-note").textContent = sessionStorage.getItem("optiscan-turn-note") || "";
sessionStorage.removeItem("optiscan-turn-note");

show(["scan", "cut", "edit", "export"].includes(sessionStorage.getItem(KEPT)) ? sessionStorage.getItem(KEPT) : "scan");
