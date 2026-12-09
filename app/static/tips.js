// The hints of the page: one small box for every control, in place of the slow system one. The text is the `title`
// of the element (or `data-tip`); `data-act` names the action whose key is shown after it.
import { keyOf } from "./settings.js";

const WAIT = 350;   // ms the pointer rests before the hint shows
const WARM = 400;   // ms after a hint during which the next one shows at once
const box = document.createElement("div");
box.id = "tip";
box.hidden = true;
if (box.showPopover) box.popover = "manual";  // the top layer: above the settings window too
document.body.append(box);

let owner = null;   // the element the pointer is over
let timer = 0;
let hiddenAt = 0;
let at = [0, 0];

const inside = (el, x, y) => { const r = el.getBoundingClientRect(); return x >= r.left && x < r.right && y >= r.top && y < r.bottom; };
// The element whose hint belongs to this place. A disabled control takes no pointer events, so it is looked for
// by its place among what lies under the one that did get the event.
function ownerOf(e) {
  const target = e.target instanceof Element ? e.target : null;
  if (!target) return null;
  const off = [...target.querySelectorAll(":disabled")].find((el) => inside(el, e.clientX, e.clientY));
  return (off || target).closest("[title], [data-tip]");
}
// The system hint is taken away: the text moves from `title` to `data-tip` (a title set again later wins).
function textOf(el) {
  const title = el.getAttribute("title");
  if (title) { el.dataset.tip = title; el.removeAttribute("title"); }
  return el.dataset.tip || "";
}

function hide() {
  clearTimeout(timer);
  if (box.hidden) return;
  box.hidden = true;
  if (box.popover) box.hidePopover();
  hiddenAt = performance.now();
}

function show(el) {
  const text = textOf(el);
  if (!text || !el.isConnected) return;
  const key = el.dataset.act ? keyOf(el.dataset.act) : "";
  box.replaceChildren(text);
  if (key) { const k = document.createElement("kbd"); k.textContent = key; box.append(k); }
  box.hidden = false;
  if (box.popover) box.showPopover();
  const r = el.getBoundingClientRect(), w = box.offsetWidth, h = box.offsetHeight;
  const big = r.height > 60 || r.width > 320;  // a large thing: the hint goes by the pointer, not under the far edge
  let x = big ? at[0] + 12 : r.left + r.width / 2 - w / 2;
  let y = big ? at[1] + 18 : r.bottom + 6;
  if (y + h > innerHeight - 4) y = (big ? at[1] : r.top) - h - 6;
  x = Math.max(4, Math.min(x, innerWidth - w - 4));
  box.style.left = `${Math.round(x)}px`;
  box.style.top = `${Math.round(Math.max(4, y))}px`;
}

document.addEventListener("mousemove", (e) => {
  at = [e.clientX, e.clientY];
  const el = ownerOf(e);
  if (el === owner) return;  // one hint for each visit: after a click it stays away until the pointer comes back
  owner = el;
  const warm = !box.hidden || performance.now() - hiddenAt < WARM;
  hide();
  if (el && textOf(el)) timer = setTimeout(() => show(el), warm ? 0 : WAIT);
});
for (const name of ["mousedown", "keydown", "wheel"]) document.addEventListener(name, hide, true);
document.addEventListener("scroll", hide, true);
document.documentElement.addEventListener("mouseleave", () => { owner = null; hide(); });
window.addEventListener("blur", () => { owner = null; hide(); });
