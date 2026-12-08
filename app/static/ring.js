// Settings of a frame, the sectors of the ring and the geometry of the canvas.
// The same rules as optiscan/picture/chain.py (the reference).

export const DEFAULTS = { cmy: [0, 0, 0], brightness: 0, contrast: 1.8, saturation: 1.15, rotation: 0, patch: [0.5, 0.5, 0.66] };
export const LIMITS = { brightness: [-60, 60], contrast: [1, 3], saturation: [0, 2] };
export const PATCH_SIZE = [0.05, 1];
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const round4 = (v) => Math.round(v * 1e4) / 1e4;

export function normalizeCmy(cmy) {
  const low = Math.min(...cmy);
  return cmy.map((v) => round4(v - low));
}

export function clean(s) {
  const o = { ...DEFAULTS, ...(s || {}) };
  o.cmy = normalizeCmy((o.cmy || DEFAULTS.cmy).slice(0, 3).map(Number));
  for (const k in LIMITS) o[k] = clamp(Number(o[k]), ...LIMITS[k]);
  o.rotation = ((Math.round(o.rotation / 90) % 4) + 4) % 4 * 90;
  const [cx, cy, size] = o.patch.map(Number);
  o.patch = [clamp(cx, 0, 1), clamp(cy, 0, 1), clamp(size, ...PATCH_SIZE)];
  return o;
}

export function sectorSettings(s, sector, step) {
  const o = clean(s);
  o.cmy = o.cmy.map((c, i) => c + sector.cmy[i] * step);
  o.brightness += sector.brightness * step;
  o.contrast += (sector.contrast * 0.1 * step) / 5;
  return clean(o);
}

export function sectorLabel(s, sector, mode) {
  if (mode === "colour") {
    const parts = s.cmy.map((v, i) => (v ? `${"CMY"[i]} ${+v.toFixed(2)}` : "")).filter(Boolean);
    return `${sector.name} · ${parts.join(" ") || "C 0"}`;
  }
  const b = +s.brightness.toFixed(2);
  return `${sector.name} · ${b > 0 ? "+" : ""}${b} · ×${s.contrast.toFixed(2)}`;
}

// Displayed size of a frame after the rotation.
export function displayed(frame, rotation) {
  return rotation % 180 ? [frame.height, frame.width] : [frame.width, frame.height];
}

// Layout in CSS pixels; g.frame is where the whole displayed frame lies.
// Wheel on: a disc, the centre (out to r0 - gap) is the patch as it is now and
// the sectors (r0 to R) its versions; the frame is enlarged and moved so that
// the patch is under the wheel. The patch is a square around (cx, cy), `size`
// of the frame's width. whole: it spans the wheel, one picture across the
// centre and all the sectors; otherwise it spans a sector's chord at the rim,
// and every sector shows what the centre shows. Wheel off: the frame fills
// the area.
export function geometry(W, H, dw, dh, wheel, n, patch, whole) {
  const g = { W, H, wheel, n, c: [W / 2, H / 2], r0: 0, R: 0, gap: 4 };
  let fw, fh, x, y;
  if (wheel) {
    g.R = Math.max(40, Math.min(W / 2 - 22, H / 2 - 22));
    g.r0 = 0.46 * g.R;
    const [cx, cy, size] = patch;
    fw = Math.max(1e-6, (whole ? 2 * g.R : 2 * g.R * Math.sin(Math.PI / n)) / size);
    fh = (fw * dh) / dw;
    x = g.c[0] - cx * fw;
    y = g.c[1] - cy * fh;
  } else {
    const k = Math.min((W - 40) / dw, (H - 40) / dh);
    fw = dw * k;
    fh = dh * k;
    x = g.c[0] - fw / 2;
    y = g.c[1] - fh / 2;
  }
  g.frame = { x, y, w: fw, h: fh };
  return g;
}

// Which sector (0..n-1) is at the point, or -1.
export function hitSector(g, x, y) {
  if (!g.wheel) return -1;
  const qx = x - g.c[0], qy = y - g.c[1], rho = Math.hypot(qx, qy);
  if (rho < g.r0 || rho > g.R) return -1;
  const sec = (2 * Math.PI) / g.n;
  let a = Math.atan2(-qy, qx);
  if (a < 0) a += 2 * Math.PI;
  const k = Math.round(a / sec) % g.n;
  return k;
}

// Texture coordinates of a displayed position (0..1) in the source picture.
export function sourceUv(rot, u, v) {
  switch (rot) {
    case 90: return [v, 1 - u];
    case 180: return [1 - u, 1 - v];
    case 270: return [1 - v, u];
    default: return [u, v];
  }
}
