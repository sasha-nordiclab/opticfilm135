// A check of the shader against the numpy reference (optiscan/picture/chain.py):
// canvas pixels are read back and compared with what the server computes for
// the same place of the frame and the same settings (/api/frame/<n>/pixel).
// Run from the console: await selfCheck(), or open the page as /?check.
import { hitSector, sectorSettings, sourceUv } from "./ring.js";

const EDGE = 4;        // CSS pixels kept clear of the edges of a sector, of the centre and of the rim
const MODES = ["colour", "tone"];

// A small seeded generator, so that a run can be repeated.
function mulberry32(seed) {
  return () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// A place on the canvas: a third of the points in the centre disc, the others
// over the sectors; null when it is too near an edge to be told apart.
function pick(g, random) {
  const sec = (2 * Math.PI) / g.n;
  let rho, a;
  if (random() < 1 / 3) {
    rho = Math.sqrt(random()) * (g.r0 - g.gap);
  } else {
    rho = g.r0 + random() * (g.R - g.r0);
  }
  a = random() * 2 * Math.PI;
  if (rho > g.r0 - g.gap - EDGE && rho < g.r0 + EDGE) return null;  // the rim of the centre and the gap
  if (rho > g.R - EDGE) return null;                                  // the outer rim
  if (rho > g.r0) {
    const off = Math.abs(((a / sec + 0.5) % 1 + 1) % 1 - 0.5) * sec;  // angle from the nearest sector centre
    if ((sec / 2 - off) * rho < EDGE) return null;                    // too near the edge between two sectors
  }
  return [g.c[0] + rho * Math.cos(a), g.c[1] - rho * Math.sin(a)];
}

const sizes = new Map();  // "frame/level" -> [w, h] of that level of the density
async function levelSize(n, level) {
  const key = `${n}/${level}`;
  if (!sizes.has(key)) {
    const r = await fetch(`/api/frame/${n}/density?level=${level}`);
    sizes.set(key, [+r.headers.get("X-Width"), +r.headers.get("X-Height")]);
    await r.arrayBuffer();
  }
  return sizes.get(key);
}

export async function selfCheck(count = 40) {
  const dbg = window.debug, state = dbg.state;
  const canvas = document.getElementById("gl");
  const saved = { mode: state.mode, whole: state.whole, lod: state.lod, wheel: state.wheel, hover: state.hover };
  const random = mulberry32(135);
  const details = [];
  let points = 0, worst = 0, off = 0;
  try {
    dbg.setWheel(true);
    const combos = [];  // mode x whole x mip level
    for (const mode of MODES) for (const whole of [true, false]) for (const lod of [0, 1]) combos.push({ mode, whole, lod });
    const each = Math.ceil(count / combos.length);
    for (const { mode, whole, lod } of combos) {
      if (points >= count) break;
      dbg.setMode(mode);
      dbg.setWhole(whole);
      dbg.setLod(lod);
      state.hover = -1;
      dbg.draw();
      const g = dbg.geom, n = state.frame, dpr = canvas.width / canvas.clientWidth;
      const settings = state.settings[n];
      const [w, h] = await levelSize(n, lod);
      let done = 0, tries = 0;
      while (done < each && points < count && tries++ < 400) {
        const p = pick(g, random);
        if (!p) continue;
        const [x, y] = p;
        const px = (Math.round(x * dpr) + 0.5) / dpr, py = (Math.round(y * dpr) + 0.5) / dpr;
        let tx = (px - g.frame.x) / g.frame.w, ty = (py - g.frame.y) / g.frame.h;
        const k = hitSector(g, px, py);  // -1: the centre (rho < r0 - gap), the saved settings
        let s = settings;
        if (k >= 0) {
          s = sectorSettings(settings, state.scan.sectors[mode][k], state.step);
          if (!state.whole) {
            const a = (2 * Math.PI * k) / g.n, mid = 0.5 * (g.r0 + g.R);
            tx -= (mid * Math.cos(a)) / g.frame.w;
            ty -= (-mid * Math.sin(a)) / g.frame.h;
          }
        }
        if (tx < 0 || tx > 1 || ty < 0 || ty > 1) continue;  // the grey of the table
        const [u, v] = sourceUv(settings.rotation, tx, ty);
        const got = window.debugPixel(x, y);
        const url = `/api/frame/${n}/pixel?x=${u * w}&y=${v * h}&level=${lod}&settings=${encodeURIComponent(JSON.stringify(s))}`;
        const want = (await (await fetch(url)).json()).rgb;
        if (!want) continue;
        const diff = Math.max(...got.map((c, i) => Math.abs(c - want[i])));
        worst = Math.max(worst, diff);
        if (diff > 1) off++;
        points++; done++;
        details.push({ x: +x.toFixed(1), y: +y.toFixed(1), mode, whole, lod, sector: k, got, want, diff });
      }
    }
  } finally {
    dbg.setMode(saved.mode);
    dbg.setWhole(saved.whole);
    dbg.setWheel(saved.wheel);
    dbg.setLod(saved.lod);
    state.hover = saved.hover;
    dbg.draw();
  }
  return { points, worst, off_by_more_than_1: off, details };
}
