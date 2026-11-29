// Parametric 3D model viewer: renders data/parametric_scene.json (built by
// tools/parametric_model.py) - primitives with fitted heights - on top of the
// DGM base layer. No per-pixel elevation assignment: every mesh comes from a
// fitted primitive (building prism, street/railway ribbon with height profile,
// area/junction slab, bridge deck + piers).
//
// The geometry builders below are pure and exported, so tools/smoke_parametric.mjs
// can run them over the real scene JSON in node; the browser bootstrap only runs
// when document/window exist.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { loadGrid, loadJson, makeSampler, makeLut } from './grid.js';
import { ORIGIN, pointInPoly } from './osm3d.js';
import { buildCarMesh, CarSim } from './car.js';

const isBrowser = typeof document !== 'undefined' && typeof window !== 'undefined';

// shared scene groups (filled by main()); used by the mouse handlers
const groups = { terrain: null, buildings: null, streets: null, railways: null, areas: null, bridges: null, markings: null };
let domS = null;

const RIBBON_LIFT = 0.06;   // keep ribbons/slabs just above the terrain to avoid z-fighting

const CLS_COLORS = {
  motorway: 0x707a86, trunk: 0x7d7a86, primary: 0x8f8a7a, secondary: 0x9a9484,
  tertiary: 0xa39d8d, residential: 0xb0aaa0, living_street: 0xb8b2a8, unclassified: 0xb0aaa0,
  service: 0xbcb6ac, footway: 0xc9c2b4, cycleway: 0xa8b8b0, path: 0xc9c2b4,
  pedestrian: 0xc9c2b4, steps: 0xc9c2b4, default: 0xb0aaa0, junction: 0xa8a29a,
};
const KIND_COLORS = { bridge: 0x8a8f98, ramp: 0x9a9488, viaduct: 0x8a8f98, under: 0xb0aaa0 };

// surface palette ported from the main branch's 2D viewer (src/features.ts
// SURFACE_COLORS), so road/area surfaces get the same colors as the micromaps
const SURFACE_COLORS = {
  asphalt: 0x3d3d42, concrete: 0x8d8d93, 'concrete:plates': 0x9a9aa0,
  sett: 0x7a6a52, paving_stones: 0x75685a, 'paving_stones:lanes': 0x75685a,
  cobblestone: 0x6d6055, 'cobblestone:flattened': 0x6d6055,
  unhewn_cobblestone: 0x5e5347, granite: 0x83756a, gravel: 0xa89c85,
  fine_gravel: 0xb3a892, compacted: 0x96917f, ground: 0x7d745f, dirt: 0x806f52,
  sand: 0xcbb384, grass: 0x5d7a44, grass_paver: 0x688052, metal: 0x9aa4ad,
  wood: 0x8a6f4d, pebblestone: 0x9b9284, woodchips: 0x8a6f4d,
};
const SURFACE_DEFAULT = 0x4a4a50;
const MARKING_COLOR = 0xe8e8e8;

function surfaceColorOf(prim) {
  const sc = prim.surface_colour;
  if (sc) {
    const m = /^#?([0-9a-fA-F]{6})$/.exec(String(sc).trim());
    if (m) return parseInt(m[1], 16);
  }
  const s = prim.surface;
  if (s) {
    const key = String(s);
    if (SURFACE_COLORS[key] !== undefined) return SURFACE_COLORS[key];
    const base = key.split(';')[0].split(':')[0];
    return SURFACE_COLORS[base] ?? SURFACE_DEFAULT;
  }
  return null;
}

function colorFor(prim) {
  if (prim.type === 'railway') return 0x3a3d44;
  if (prim.type === 'bridge') return 0x8a8f98;
  const sc = surfaceColorOf(prim);
  if (sc !== null) return sc;
  if (KIND_COLORS[prim.kind]) return KIND_COLORS[prim.kind];
  return CLS_COLORS[prim.cls] ?? CLS_COLORS.default;
}

// Per-cell clamp grid over the (strided) terrain lattice: the terrain is never
// allowed above featH - so area slabs and ground ribbons (which sit at their
// fitted height) never z-fight or float above the ground. Mirrors the heightfield
// viewer's buildFeatureHeightGrid.
export function buildFeatureHeightGrid(primitives, h) {
  const nc = h.ncols, nr = h.nrows, cs = h.cellsize;
  const fh = new Float32Array(nc * nr).fill(Infinity);
  const mark = (e, n, v) => {
    const col = Math.floor((e - h.origin_x) / cs);
    const row = Math.floor((n - h.origin_y) / cs);
    if (row < 0 || row >= nr || col < 0 || col >= nc) return;
    const i = row * nc + col;
    if (v < fh[i]) fh[i] = v;
  };
  for (const prim of primitives) {
    if (prim.type === 'area' || prim.type === 'junction') {
      const perRing = prim.heights || null;
      for (let ri = 0; ri < prim.rings.length; ri++) {
        const pts = prim.rings[ri].map(([x, z]) => [x + ORIGIN[0], ORIGIN[1] - z]);
        const rh = perRing ? perRing[ri] : null;
        const hgt = (rh ? Math.min(...rh) : prim.height) - 0.15;
        const xs = pts.map((p) => p[0]);
        const ys = pts.map((p) => p[1]);
        const c0 = Math.max(0, Math.floor((Math.min(...xs) - h.origin_x) / cs));
        const c1 = Math.min(nc - 1, Math.ceil((Math.max(...xs) - h.origin_x) / cs));
        const r0 = Math.max(0, Math.floor((Math.min(...ys) - h.origin_y) / cs));
        const r1 = Math.min(nr - 1, Math.ceil((Math.max(...ys) - h.origin_y) / cs));
        for (let row = r0; row <= r1; row++) {
          const n = h.origin_y + (row + 0.5) * cs;
          for (let col = c0; col <= c1; col++) {
            const e = h.origin_x + (col + 0.5) * cs;
            if (!pointInPoly(e, n, pts)) continue;
            if (!rh) { mark(e, n, hgt); continue; }
            // draped area: clamp to the LOCAL ring height (nearest vertex), not
            // the global minimum - otherwise the terrain under the whole slab
            // is carved down to one constant (too deep) level
            let best = 0, bd = Infinity;
            for (let i = 0; i < pts.length; i++) {
              const dd = (pts[i][0] - e) ** 2 + (pts[i][1] - n) ** 2;
              if (dd < bd) { bd = dd; best = i; }
            }
            mark(e, n, rh[best] - 0.15);
          }
        }
      }
    } else if (prim.type === 'street' || prim.type === 'railway') {
      if (prim.kind !== 'ground' && prim.kind !== 'under') continue;
      const pts = prim.line.map(([x, z]) => [x + ORIGIN[0], ORIGIN[1] - z]);
      const r = prim.width / 2;
      for (let i = 0; i < pts.length - 1; i++) {
        const [e0, n0] = pts[i];
        const [e1, n1] = pts[i + 1];
        const d = Math.hypot(e1 - e0, n1 - n0);
        const steps = Math.max(1, Math.ceil(d / (cs / 2)));
        for (let s = 0; s <= steps; s++) {
          const e = e0 + (e1 - e0) * s / steps;
          const n = n0 + (n1 - n0) * s / steps;
          const hv = prim.heights[i] + (prim.heights[i + 1] - prim.heights[i]) * s / steps - 0.1;
          const c0 = Math.max(0, Math.floor((e - r - h.origin_x) / cs));
          const c1 = Math.min(nc - 1, Math.ceil((e + r - h.origin_x) / cs));
          const r0 = Math.max(0, Math.floor((n - r - h.origin_y) / cs));
          const r1 = Math.min(nr - 1, Math.ceil((n + r - h.origin_y) / cs));
          for (let row = r0; row <= r1; row++) {
            const nn = h.origin_y + (row + 0.5) * cs;
            for (let col = c0; col <= c1; col++) {
              const ee = h.origin_x + (col + 0.5) * cs;
              if (Math.hypot(ee - e, nn - n) <= r) mark(ee, nn, hv);
            }
          }
        }
      }
    }
  }
  return fh;
}

// Drivable surface grids over the strided lattice: driveH is the ground-level
// surface (terrain; canyon-filled under bridge footprints; ground/under roads,
// ramps and viaducts stamped at their fitted heights), deckH is the bridge deck
// over the footprints. The car takes the deck only while already at deck level,
// otherwise it drives on the ground under the bridge (hollow deck).
export function buildDriveGrids(primitives, sh, terrainAt, bridgePolys) {
  const nc = sh.ncols, nr = sh.nrows, cs = sh.cellsize;
  const driveH = new Float32Array(nc * nr);
  const deckH = new Float32Array(nc * nr).fill(-Infinity);
  for (let row = 0; row < nr; row++) {
    for (let col = 0; col < nc; col++) {
      const e = sh.origin_x + (col + 0.5) * cs;
      const n = sh.origin_y + (row + 0.5) * cs;
      driveH[row * nc + col] = terrainAt(e, n);
    }
  }
  const bboxes = bridgePolys.map((poly) => {
    const xs = poly.map((p) => p[0]);
    const ys = poly.map((p) => p[1]);
    return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
  });
  const stampLine = (grid, pts, heights, width) => {
    const r = width / 2;
    for (let i = 0; i < pts.length - 1; i++) {
      const [e0, n0] = pts[i];
      const [e1, n1] = pts[i + 1];
      const d = Math.hypot(e1 - e0, n1 - n0);
      const steps = Math.max(1, Math.ceil(d / (cs / 2)));
      for (let s = 0; s <= steps; s++) {
        const e = e0 + (e1 - e0) * s / steps;
        const n = n0 + (n1 - n0) * s / steps;
        const hv = heights[i] + (heights[i + 1] - heights[i]) * s / steps;
        const c0 = Math.max(0, Math.floor((e - r - sh.origin_x) / cs));
        const c1 = Math.min(nc - 1, Math.ceil((e + r - sh.origin_x) / cs));
        const r0 = Math.max(0, Math.floor((n - r - sh.origin_y) / cs));
        const r1 = Math.min(nr - 1, Math.ceil((n + r - sh.origin_y) / cs));
        for (let row = r0; row <= r1; row++) {
          const nn = sh.origin_y + (row + 0.5) * cs;
          for (let col = c0; col <= c1; col++) {
            const ee = sh.origin_x + (col + 0.5) * cs;
            if (Math.hypot(ee - e, nn - n) <= r) grid[row * nc + col] = hv;
          }
        }
      }
    }
  };
  const stampPoly = (grid, ring, h, ringHeights = null) => {
    const pts = ring.map(([x, z]) => [x + ORIGIN[0], ORIGIN[1] - z]);
    const hv = ringHeights || null;
    const xs = pts.map((p) => p[0]);
    const ys = pts.map((p) => p[1]);
    const c0 = Math.max(0, Math.floor((Math.min(...xs) - sh.origin_x) / cs));
    const c1 = Math.min(nc - 1, Math.ceil((Math.max(...xs) - sh.origin_x) / cs));
    const r0 = Math.max(0, Math.floor((Math.min(...ys) - sh.origin_y) / cs));
    const r1 = Math.min(nr - 1, Math.ceil((Math.max(...ys) - sh.origin_y) / cs));
    for (let row = r0; row <= r1; row++) {
      const n = sh.origin_y + (row + 0.5) * cs;
      for (let col = c0; col <= c1; col++) {
        const e = sh.origin_x + (col + 0.5) * cs;
        if (pointInPoly(e, n, pts)) {
          let hh = h;
          if (hv) {
            let best = 0, bd = Infinity;
            for (let i = 0; i < pts.length; i++) {
              const d = (pts[i][0] - e) ** 2 + (pts[i][1] - n) ** 2;
              if (d < bd) { bd = d; best = i; }
            }
            hh = hv[best];
          }
          grid[row * nc + col] = hh;
        }
      }
    }
  };
  for (const prim of primitives) {
    if (prim.type === 'street' || prim.type === 'railway') {
      const pts = prim.line.map(([x, z]) => [x + ORIGIN[0], ORIGIN[1] - z]);
      if (prim.kind === 'bridge') stampLine(deckH, pts, prim.heights, prim.width);
      else stampLine(driveH, pts, prim.heights, prim.width);
    } else if (prim.type === 'area' || prim.type === 'junction') {
      for (let ri = 0; ri < prim.rings.length; ri++) {
        const rh = prim.heights ? prim.heights[ri] : null;
        if (prim.kind === 'bridge') stampPoly(deckH, prim.rings[ri], prim.height, rh);
        else stampPoly(driveH, prim.rings[ri], prim.height, rh);
      }
    } else if (prim.type === 'bridge') {
      stampPoly(deckH, prim.ring, prim.deck);
    }
  }
  return { header: sh, driveH, deckH, bridgePolys, bboxes };
}

function sampleGrid(sh, arr, e, n) {
  const nc = sh.ncols, nr = sh.nrows, cs = sh.cellsize;
  let col = (e - sh.origin_x) / cs - 0.5;
  let row = (n - sh.origin_y) / cs - 0.5;
  col = Math.min(Math.max(col, 0), nc - 1 - 1e-9);
  row = Math.min(Math.max(row, 0), nr - 1 - 1e-9);
  const c0 = Math.floor(col), r0 = Math.floor(row);
  const c1 = Math.min(c0 + 1, nc - 1), r1 = Math.min(r0 + 1, nr - 1);
  const fx = col - c0, fy = row - r0;
  return (arr[r0 * nc + c0] * (1 - fx) * (1 - fy) + arr[r0 * nc + c1] * fx * (1 - fy)
    + arr[r1 * nc + c0] * (1 - fx) * fy + arr[r1 * nc + c1] * fx * fy);
}

export function buildTerrainMesh(grid, lut, origin, canyonSampler = null, bridgePolys = [], featH = null) {
  const h = grid.header;
  const vals = grid.values;
  const nc = h.ncols, nr = h.nrows, cs = h.cellsize;
  const step = nc * nr > 1000000 ? 2 : 1;
  const snc = Math.ceil(nc / step);
  const snr = Math.ceil(nr / step);
  const sh = { origin_x: h.origin_x, origin_y: h.origin_y, cellsize: cs * step, ncols: snc, nrows: snr };
  const positions = new Float32Array(snc * snr * 3);
  const colors = new Float32Array(snc * snr * 3);
  const index = [];
  // under bridge footprints the raw DGM is not robust (dune artifacts in the
  // occluded cutting) - use the canyon-filled DGM there, so the space under the
  // deck stays open and passable (cars/trains drive through the cut)
  const bboxes = bridgePolys.map((poly) => {
    const xs = poly.map((p) => p[0]);
    const ys = poly.map((p) => p[1]);
    return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
  });
  const underBridge = (e, n) => {
    if (!canyonSampler) return false;
    for (let k = 0; k < bridgePolys.length; k++) {
      const [x0, y0, x1, y1] = bboxes[k];
      if (e < x0 || e > x1 || n < y0 || n > y1) continue;
      if (pointInPoly(e, n, bridgePolys[k])) return true;
    }
    return false;
  };
  // one 3x3 box-blur pass over the strided lattice: the rendered base layer is
  // not bumpy at 1 m DGM noise scale (the fitter keeps using the raw DGM)
  const smooth = new Float32Array(snc * snr);
  for (let sr = 0; sr < snr; sr++) {
    for (let sc = 0; sc < snc; sc++) {
      let acc = 0, cnt = 0;
      for (let dr = -1; dr <= 1; dr++) {
        const row = sr * step + dr * step;
        if (row < 0 || row >= nr) continue;
        for (let dc = -1; dc <= 1; dc++) {
          const col = sc * step + dc * step;
          if (col < 0 || col >= nc) continue;
          const v = vals[row * nc + col];
          if (v === h.nodata) continue;
          acc += v; cnt++;
        }
      }
      smooth[sr * snc + sc] = cnt ? acc / cnt : vals[(sr * step) * nc + sc * step];
    }
  }
  for (let row = 0, sr = 0; row < nr; row += step, sr++) {
    for (let col = 0, sc = 0; col < nc; col += step, sc++) {
      const i = row * nc + col;
      const si = sr * snc + sc;
      const e = h.origin_x + (col + 0.5) * cs;
      const n = h.origin_y + (row + 0.5) * cs;
      let v = underBridge(e, n) ? canyonSampler(e, n) : smooth[si];
      if (featH && featH[si] < v) v = featH[si];   // never above a feature slab/ribbon
      positions[si * 3] = e - origin[0];
      positions[si * 3 + 1] = v === h.nodata ? 0 : v;
      positions[si * 3 + 2] = origin[1] - n;
      let c = [0.35, 0.38, 0.42];
      if (lut && v !== h.nodata) {
        const cc = lut(v);
        c = [cc[0] / 255, cc[1] / 255, cc[2] / 255];
      }
      colors[si * 3] = c[0]; colors[si * 3 + 1] = c[1]; colors[si * 3 + 2] = c[2];
    }
  }
  for (let sr = 0; sr < snr - 1; sr++) {
    for (let sc = 0; sc < snc - 1; sc++) {
      const a = sr * snc + sc;
      // winding with upward face normal (row+1 decreases z): visible from above
      index.push(a, a + 1, a + snc, a + 1, a + snc + 1, a + snc);
    }
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  geo.setAttribute('color', new THREE.BufferAttribute(colors, 3));
  geo.setIndex(index);
  geo.computeVertexNormals();
  return geo;
}

// ear-clipping triangulation of a simple ring [[x,z],...] (scene coords)
export function triangulateRing(ring) {
  if (!ring || ring.length === 0) return [];
  const pts = ring[0][0] === ring[ring.length - 1][0] && ring[0][1] === ring[ring.length - 1][1]
    ? ring.slice(0, -1) : ring.slice();
  const n = pts.length;
  if (n < 3) return [];
  const area2 = pts.reduce((s, p, i) => {
    const q = pts[(i + 1) % n];
    return s + p[0] * q[1] - q[0] * p[1];
  }, 0);
  const ccw = area2 > 0;
  const idx = pts.map((_, i) => i);
  const cross = (a, b, c) => {
    const bax = pts[b][0] - pts[a][0], bay = pts[b][1] - pts[a][1];
    const cax = pts[c][0] - pts[a][0], cay = pts[c][1] - pts[a][1];
    return bax * cay - bay * cax;
  };
  const crossPt = (a, b, p) => {
    const bax = pts[b][0] - pts[a][0], bay = pts[b][1] - pts[a][1];
    return bax * (p[1] - pts[a][1]) - bay * (p[0] - pts[a][0]);
  };
  const inside = (a, b, c, p) => {
    const d1 = crossPt(a, b, p), d2 = crossPt(b, c, p), d3 = crossPt(c, a, p);
    const neg = d1 < 0 || d2 < 0 || d3 < 0;
    const pos = d1 > 0 || d2 > 0 || d3 > 0;
    return !(neg && pos);
  };
  const out = [];
  let guard = 0;
  while (idx.length > 3 && guard++ < n * n) {
    let clipped = false;
    for (let i = 0; i < idx.length; i++) {
      const a = idx[(i - 1 + idx.length) % idx.length], b = idx[i], c = idx[(i + 1) % idx.length];
      const cr = cross(a, b, c);
      if ((ccw && cr <= 0) || (!ccw && cr >= 0)) continue;
      let ok = true;
      for (const j of idx) {
        if (j === a || j === b || j === c) continue;
        if (inside(a, b, c, pts[j])) { ok = false; break; }
      }
      if (!ok) continue;
      out.push(a, b, c);
      idx.splice(i, 1);
      clipped = true;
      break;
    }
    if (!clipped) break;
  }
  if (idx.length === 3) out.push(idx[0], idx[1], idx[2]);
  return out;
}

export function slabGeometry(rings, height, dgmSample, heightsArr = null, skirtTo = null) {
  // slab over each ring at `height` (or per-vertex heightsArr[ri]), plus a skirt
  // down to the ground (or skirtTo, e.g. the deck bottom for on-deck slabs)
  const pos = [];
  const index = [];
  for (let ri = 0; ri < rings.length; ri++) {
    const ring = rings[ri];
    const top = heightsArr ? heightsArr[ri] : null;
    const base = pos.length / 3;
    for (let i = 0; i < ring.length; i++) {
      const [x, z] = ring[i];
      pos.push(x, (top ? top[i] : height) + RIBBON_LIFT, z);
    }
    const tris = triangulateRing(ring);
    for (const t of tris) index.push(base + t);
    const ground = ring.map(([x, z]) => dgmSample(x, z));
    const topMax = top ? Math.max(...top) : height;
    const topMin = top ? Math.min(...top) : height;
    if (skirtTo === null && (topMax - Math.max(...ground) > 0.4 || topMin < Math.max(...ground) - 0.4)) {
      const b0 = pos.length / 3;
      for (let i = 0; i < ring.length; i++) {
        const [x, z] = ring[i];
        pos.push(x, (top ? top[i] : height) + RIBBON_LIFT, z,
          x, Math.max(ground[i], topMin - 30), z);
      }
      for (let i = 0; i < ring.length - 1; i++) {
        const a = b0 + i * 2;
        index.push(a, a + 2, a + 1, a + 1, a + 2, a + 3);
      }
    } else if (skirtTo !== null) {
      const b0 = pos.length / 3;
      for (let i = 0; i < ring.length; i++) {
        const [x, z] = ring[i];
        pos.push(x, (top ? top[i] : height) + RIBBON_LIFT, z, x, skirtTo, z);
      }
      for (let i = 0; i < ring.length - 1; i++) {
        const a = b0 + i * 2;
        index.push(a, a + 2, a + 1, a + 1, a + 2, a + 3);
      }
    }
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(pos), 3));
  geo.setIndex(index);
  geo.computeVertexNormals();
  return geo;
}

export function ribbonGeometry(line, heights, width) {
  const n = line.length;
  const pos = new Float32Array(n * 2 * 3);
  const index = [];
  const hw = width / 2;
  for (let i = 0; i < n; i++) {
    const p = line[i];
    const q = line[Math.min(i + 1, n - 1)];
    const r = line[Math.max(i - 1, 0)];
    let dx = q[0] - r[0], dz = q[1] - r[1];
    const len = Math.hypot(dx, dz) || 1;
    dx /= len; dz /= len;
    const nx = -dz, nz = dx;
    const y = heights[i] + RIBBON_LIFT;
    pos[i * 6] = p[0] + nx * hw; pos[i * 6 + 1] = y; pos[i * 6 + 2] = p[1] + nz * hw;
    pos[i * 6 + 3] = p[0] - nx * hw; pos[i * 6 + 4] = y; pos[i * 6 + 5] = p[1] - nz * hw;
  }
  for (let i = 0; i < n - 1; i++) {
    const a = i * 2;
    index.push(a, a + 1, a + 2, a + 1, a + 3, a + 2);
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  geo.setIndex(index);
  geo.computeVertexNormals();
  return geo;
}

// Lane markings, ported from the main branch's 2D renderer (main.ts
// drawLaneMarkings): the lanes split the fitted road width equally (laneW =
// width/lanes); the border between opposite directions is solid, borders
// between same-direction lanes are dashed (1.2 m dash / 1.0 m gap). Forward
// lane count exactly like the extractor: a one-way road runs all lanes forward.
// Offsets use the averaged vertex normals of ribbonGeometry (negative = left).
export function laneMarkingGeometries(prim) {
  const lanes = prim.lanes;
  if (!lanes || lanes < 2 || !prim.line || prim.line.length < 2) return [];
  const line = prim.line, heights = prim.heights;
  const n = line.length;
  const laneW = prim.width / lanes;
  const leftM = (lanes * laneW) / 2;
  const fwd = prim.lanes_fwd ?? (prim.oneway ? lanes : Math.ceil(lanes / 2));
  const normals = [];
  for (let i = 0; i < n; i++) {
    const q = line[Math.min(i + 1, n - 1)];
    const r = line[Math.max(i - 1, 0)];
    let dx = q[0] - r[0], dz = q[1] - r[1];
    const len = Math.hypot(dx, dz) || 1;
    normals.push([-dz / len, dx / len]);
  }
  const MARK_W = 0.12, LIFT = 0.12, DASH = 1.2, GAP = 1.0;
  const geoms = [];
  for (let k = 1; k < lanes; k++) {
    const offM = k * laneW - leftM;
    const solid = fwd > 0 && fwd < lanes && k === lanes - fwd;
    const off = line.map((p, i) => [p[0] + normals[i][0] * offM, p[1] + normals[i][1] * offM]);
    const offH = heights.map((h) => h + LIFT);
    if (solid) {
      geoms.push(ribbonGeometry(off, offH, MARK_W));
      continue;
    }
    let cur = null, acc = 0, phase = 0; // phase 0 = dash, 1 = gap
    const limit = () => (phase === 0 ? DASH : GAP);
    for (let i = 0; i < n; i++) {
      if (i === 0) { cur = { pts: [off[0]], hs: [offH[0]] }; continue; }
      const ax = off[i - 1][0], az = off[i - 1][1];
      const bx = off[i][0], bz = off[i][1];
      const d = Math.hypot(bx - ax, bz - az);
      if (d < 1e-9) continue;
      let t = 0;
      while (t < d - 1e-9) {
        const step = Math.min(limit() - acc, d - t);
        const t1 = t + step;
        cur.pts.push([ax + (bx - ax) * t1 / d, az + (bz - az) * t1 / d]);
        cur.hs.push(offH[i - 1] + (offH[i] - offH[i - 1]) * t1 / d);
        acc += step; t = t1;
        if (acc >= limit() - 1e-9) {
          if (phase === 0 && cur.pts.length >= 2) geoms.push(ribbonGeometry(cur.pts, cur.hs, MARK_W));
          cur = { pts: [cur.pts[cur.pts.length - 1]], hs: [cur.hs[cur.hs.length - 1]] };
          acc = 0; phase = 1 - phase;
        }
      }
    }
    if (phase === 0 && cur && cur.pts.length >= 2) geoms.push(ribbonGeometry(cur.pts, cur.hs, MARK_W));
  }
  return geoms;
}

export function buildingGeometry(ring, base, roof, shape = 'flat', roofHeight = 0) {
  // prism with walls base->eave and a roof on top. `roof` is the DOM-fitted
  // mid-roof height, so eave = roof - roofHeight/2, ridge/apex = roof + roofHeight/2.
  const r = ring[0][0] === ring[ring.length - 1][0] && ring[0][1] === ring[ring.length - 1][1]
    ? ring.slice(0, -1) : ring.slice();
  const n = r.length;
  const pos = [];
  const index = [];
  if (shape === 'flat' || roofHeight <= 0) {
    for (const [x, z] of r) pos.push(x, roof, z);
    for (const [x, z] of r) pos.push(x, base, z);
    const tris = triangulateRing(r);
    for (const t of tris) index.push(t);
    for (let i = 0; i < n; i++) {
      const j = (i + 1) % n;
      index.push(n + i, n + j, j, j, i, n + i);
    }
  } else {
    const eave = Math.max(base + 0.3, roof - roofHeight / 2);
    const ridge = roof + roofHeight / 2;
    const xs = r.map((p) => p[0]);
    const zs = r.map((p) => p[1]);
    const cx = (Math.min(...xs) + Math.max(...xs)) / 2;
    const cz = (Math.min(...zs) + Math.max(...zs)) / 2;
    // walls: eave ring (top) + base ring (bottom)
    for (const [x, z] of r) pos.push(x, eave, z);
    for (const [x, z] of r) pos.push(x, base, z);
    for (let i = 0; i < n; i++) {
      const j = (i + 1) % n;
      index.push(n + i, n + j, j, j, i, n + i);
    }
    if (shape === 'pyramidal') {
      const apex = pos.length / 3;
      pos.push(cx, ridge, cz);
      for (let i = 0; i < n; i++) {
        const j = (i + 1) % n;
        index.push(i, j, apex);
      }
    } else {
      // gabled: ridge line along the longer bbox axis through the centroid
      const dx = Math.max(...xs) - Math.min(...xs);
      const dz = Math.max(...zs) - Math.min(...zs);
      const horiz = dx >= dz;
      const L = (horiz ? dx : dz) * 0.8;
      const r1 = [horiz ? cx - L / 2 : cx, horiz ? cz : cz - L / 2];
      const r2 = [horiz ? cx + L / 2 : cx, horiz ? cz : cz + L / 2];
      const sideOf = (p) => (horiz ? p[1] - cz : p[0] - cx);
      for (const sideSign of [1, -1]) {
        // slope polygon in ring order: ridge end -> side vertices -> other ridge end
        const poly2d = [r1, ...r.filter((p) => sideSign * sideOf(p) >= 0), r2];
        const baseOff = pos.length / 3;
        for (const p of poly2d) {
          const isRidge = p === r1 || p === r2;
          pos.push(p[0], isRidge ? ridge : eave, p[1]);
        }
        for (const t of triangulateRing(poly2d)) index.push(baseOff + t);
      }
    }
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(pos), 3));
  geo.setIndex(index);
  geo.computeVertexNormals();
  return geo;
}

// Merge many small geometries (absolute positions) into one vertex-colored
// geometry: cuts the draw calls from ~11k meshes to one per group.
export function mergeGeometries(items) {
  let vTotal = 0;
  let iTotal = 0;
  for (const { geo } of items) {
    vTotal += geo.getAttribute('position').count;
    iTotal += geo.getIndex().count;
  }
  const pos = new Float32Array(vTotal * 3);
  const col = new Float32Array(vTotal * 3);
  const idx = new Uint32Array(iTotal);
  let vo = 0;
  let io = 0;
  for (const { geo, color } of items) {
    const p = geo.getAttribute('position');
    pos.set(p.array, vo * 3);
    const c = new THREE.Color(color);
    for (let i = 0; i < p.count; i++) {
      col[(vo + i) * 3] = c.r;
      col[(vo + i) * 3 + 1] = c.g;
      col[(vo + i) * 3 + 2] = c.b;
    }
    const gi = geo.getIndex();
    for (let i = 0; i < gi.count; i++) idx[io + i] = gi.getX(i) + vo;
    vo += p.count;
    io += gi.count;
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  geo.setAttribute('color', new THREE.BufferAttribute(col, 3));
  geo.setIndex(new THREE.BufferAttribute(idx, 1));
  geo.computeVertexNormals();
  return geo;
}

async function main() {
  const splashEl = document.getElementById('splash');
  const splashMsgEl = document.getElementById('splashMsg');
  const readoutEl = document.getElementById('readout');
  const setSplash = (msg) => { if (splashMsgEl) splashMsgEl.textContent = msg; };

  setSplash('loading parametric scene…');
  // grid.js appends the build-id cache-buster (window.__BUILD_ID__, injected by
  // tools/build_static.mjs) to every asset URL, so a new deploy is never served
  // from a stale browser cache
  const [sceneJson, dgmGrid, canyonGrid, domGrid, lutJson] = await Promise.all([
    loadJson('data/parametric_scene.json'),
    loadGrid('data/dgm_osm_region'),
    loadGrid('data/dgm_canyon_osm_region'),
    loadGrid('data/dom_osm_region'),
    loadJson('data/raw/dgm_height_lut.json'),
  ]);
  const lut = makeLut(lutJson);
  const dgmS = makeSampler(dgmGrid);
  const canyonS = makeSampler(canyonGrid);
  domS = makeSampler(domGrid);
  const dgmSample = (x, z) => dgmS(x + ORIGIN[0], ORIGIN[1] - z);
  const bridgePolysUtm = sceneJson.primitives
    .filter((p) => p.type === 'bridge')
    .map((p) => p.ring.map(([x, z]) => [x + ORIGIN[0], ORIGIN[1] - z]));

  setSplash('building terrain (DGM base layer)…');
  await new Promise((r) => setTimeout(r, 30));
  const step = dgmGrid.header.ncols * dgmGrid.header.nrows > 1000000 ? 2 : 1;
  const stridedHeader = {
    origin_x: dgmGrid.header.origin_x, origin_y: dgmGrid.header.origin_y,
    cellsize: dgmGrid.header.cellsize * step,
    ncols: Math.ceil(dgmGrid.header.ncols / step), nrows: Math.ceil(dgmGrid.header.nrows / step),
  };
  const featH = buildFeatureHeightGrid(sceneJson.primitives, stridedHeader);
  groups.terrain = new THREE.Mesh(
    buildTerrainMesh(dgmGrid, lut, ORIGIN, canyonS, bridgePolysUtm, featH),
    new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: 2, polygonOffsetUnits: 2 }));

  // drivable surface from the fitted primitives: ground-level driveH (canyon
  // ground under bridges, ramps/viaducts at their fitted heights) + deckH over
  // the bridge footprints
  const bridgeBoxesUtm = bridgePolysUtm.map((poly) => {
    const xs = poly.map((p) => p[0]);
    const ys = poly.map((p) => p[1]);
    return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
  });
  const terrainAt = (e, n) => {
    for (let k = 0; k < bridgePolysUtm.length; k++) {
      const [x0, y0, x1, y1] = bridgeBoxesUtm[k];
      if (e < x0 || e > x1 || n < y0 || n > y1) continue;
      if (pointInPoly(e, n, bridgePolysUtm[k])) return canyonS(e, n);
    }
    return dgmS(e, n);
  };
  const drive = buildDriveGrids(sceneJson.primitives, stridedHeader, terrainAt, bridgePolysUtm);
  const driveBounds = {
    minX: stridedHeader.origin_x - ORIGIN[0], maxX: stridedHeader.origin_x + stridedHeader.ncols * stridedHeader.cellsize - ORIGIN[0],
    minZ: ORIGIN[1] - (stridedHeader.origin_y + stridedHeader.nrows * stridedHeader.cellsize), maxZ: ORIGIN[1] - stridedHeader.origin_y,
  };
  const driveHeightAt = (x, z) => {
    const e = x + ORIGIN[0];
    const n = ORIGIN[1] - z;
    for (let k = 0; k < drive.bridgePolys.length; k++) {
      const [x0, y0, x1, y1] = drive.bboxes[k];
      if (e < x0 || e > x1 || n < y0 || n > y1) continue;
      if (!pointInPoly(e, n, drive.bridgePolys[k])) continue;
      const deck = sampleGrid(drive.header, drive.deckH, e, n);
      // deck only while already at deck level - otherwise the hollow space
      // under the bridge stays drivable on the canyon ground
      if (deck > -1e8 && carSim.y >= deck - 1.0) return deck;
      break;
    }
    return sampleGrid(drive.header, drive.driveH, e, n);
  };
  scene.add(groups.terrain);

  let counts = {};
  setSplash(`building ${sceneJson.primitives.length} primitives…`);
  // collect per-group geometry lists, then merge each group into a single
  // vertex-colored mesh (one draw call per group instead of one per primitive)
  const geoms = { buildings: [], streets: [], railways: [], areas: [], bridges: [], markings: [] };
  const bridgeDecks = sceneJson.primitives.filter((p) => p.type === 'bridge');
  for (const prim of sceneJson.primitives) {
    if ((prim.type === 'area' || prim.type === 'junction') && prim.kind === 'bridge' && prim.deck_bottom === undefined) {
      // on-deck slab: find the bridge whose footprint contains the centroid
      const ring = prim.rings[0];
      const cx = ring.reduce((a, q) => a + q[0], 0) / ring.length + ORIGIN[0];
      const cz = ORIGIN[1] - ring.reduce((a, q) => a + q[1], 0) / ring.length;
      let best = null, bd = Infinity;
      for (const b of bridgeDecks) {
        const bp = b.ring.map(([x, z]) => [x + ORIGIN[0], ORIGIN[1] - z]);
        const xs = bp.map((q) => q[0]); const ys = bp.map((q) => q[1]);
        if (cx < Math.min(...xs) || cx > Math.max(...xs) || cz < Math.min(...ys) || cz > Math.max(...ys)) continue;
        if (!pointInPoly(cx, cz, bp)) continue;
        const d = 0;
        if (d < bd) { bd = d; best = b; }
      }
      if (best) prim.deck_bottom = best.deck_bottom;
    }
    if (prim.type === 'marking') {
      // suppressed centerline: only its lane markings are rendered (like main)
      for (const g of laneMarkingGeometries(prim)) geoms.markings.push({ geo: g, color: MARKING_COLOR });
    } else if (prim.type === 'building') {
      geoms.buildings.push({
        geo: buildingGeometry(prim.ring, prim.base, prim.roof),  // flat roofs (vertex budget)
        color: prim.fallback ? 0xb9a88f : 0xc9c2b4,
      });
    } else if (prim.type === 'street' || prim.type === 'railway') {
      geoms[prim.type === 'railway' ? 'railways' : 'streets'].push({
        geo: ribbonGeometry(prim.line, prim.heights, prim.width),
        color: colorFor(prim),
      });
      if (prim.type === 'street') {
        for (const g of laneMarkingGeometries(prim)) geoms.markings.push({ geo: g, color: MARKING_COLOR });
      }
    } else if (prim.type === 'area' || prim.type === 'junction') {
      // on-deck slabs skirt only to the deck bottom (the bridge deck itself is
      // the extruded span; the space under it stays hollow)
      const skirtTo = prim.kind === 'bridge' && prim.deck_bottom !== undefined ? prim.deck_bottom : null;
      geoms.areas.push({
        geo: slabGeometry(prim.rings, prim.height, dgmSample, prim.heights || null, skirtTo),
        color: colorFor(prim),
      });
    } else if (prim.type === 'bridge') {
      // only the deck: an extruded slab of the researched typical thickness,
      // spanning the cut - hollow underneath
      geoms.bridges.push({ geo: buildingGeometry(prim.ring, prim.deck_bottom, prim.deck, 'flat', 0), color: 0x8a8f98 });
    }
    counts[prim.type + ':' + (prim.kind || '')] = (counts[prim.type + ':' + (prim.kind || '')] || 0) + 1;
  }
  const mergedMat = new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide });
  const buildingMat = new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide, flatShading: true });
  for (const [name, items] of Object.entries(geoms)) {
    if (!items.length) continue;
    groups[name] = new THREE.Mesh(mergeGeometries(items), name === 'buildings' ? buildingMat : mergedMat);
    scene.add(groups[name]);
  }

  for (const [key, id] of [['terrain', 'showTerrain'], ['buildings', 'showBuildings'],
    ['streets', 'showStreets'], ['railways', 'showRailways'], ['areas', 'showAreas'],
    ['bridges', 'showBridges'], ['markings', 'showMarkings']]) {
    const el = document.getElementById(id);
    if (el) el.addEventListener('change', () => { if (groups[key]) groups[key].visible = el.checked; });
  }
  const driveCb = document.getElementById('driveMode');
  if (driveCb) driveCb.addEventListener('change', () => setCarMode(driveCb.checked));

  // same mouse controls as the heightfield viewer (src/main.js): wheel zooms at
  // the cursor (zoomToCursor), left-drag pans in the ground plane
  // (screenSpacePanning=false), right-drag rotates around the point under the
  // cursor (pointerdown raycast sets the orbit target)
  const raycaster = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  renderer.domElement.addEventListener('contextmenu', (ev) => ev.preventDefault());
  renderer.domElement.addEventListener('pointermove', (ev) => {
    if (!groups.terrain) return;
    pointer.x = (ev.clientX / window.innerWidth) * 2 - 1;
    pointer.y = -(ev.clientY / window.innerHeight) * 2 + 1;
    raycaster.setFromCamera(pointer, camera);
    const hit = raycaster.intersectObject(groups.terrain)[0];
    if (!hit) {
      readoutEl.textContent = '';
      return;
    }
    const e = hit.point.x + ORIGIN[0];
    const n = ORIGIN[1] - hit.point.z;
    const dgm = dgmS(e, n);
    const dom = domS ? domS(e, n) : dgm;
    readoutEl.textContent = `E ${e.toFixed(1)} N ${n.toFixed(1)} | DGM ${dgm.toFixed(2)} m | DOM ${dom.toFixed(2)} m | Δ ${(dom - dgm).toFixed(2)} m`;
  });
  renderer.domElement.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 2) return;
    pointer.x = (ev.clientX / window.innerWidth) * 2 - 1;
    pointer.y = -(ev.clientY / window.innerHeight) * 2 + 1;
    raycaster.setFromCamera(pointer, camera);
    const hit = raycaster.intersectObjects(
      Object.values(groups).filter(Boolean), true)[0];
    if (hit) {
      controls.target.copy(hit.point);
      return;
    }
    const p = raycaster.ray.intersectPlane(
      new THREE.Plane(new THREE.Vector3(0, 1, 0), -controls.target.y), new THREE.Vector3());
    if (p) controls.target.copy(p);
  });

  splashEl.classList.add('hidden');
  console.log('parametric scene counts:', counts);

  // drive mode (same arcade car as the heightfield viewer, C toggles): the car
  // follows the fitted drive surface - no jumps, because shared vertices of
  // connected ways carry identical fitted heights and the deck/ground rule is
  // continuous
  const clock = new THREE.Clock();
  renderer.setAnimationLoop(() => {
    const dt = Math.min(clock.getDelta(), 0.05);
    if (carMode) {
      const input = carInput();
      carSim.update(dt, input, driveHeightAt, driveBounds);
      if (!carMesh) {
        carMesh = buildCarMesh();
        scene.add(carMesh);
      }
      carMesh.position.set(carSim.x, carSim.y + 0.02, carSim.z);
      carMesh.rotation.order = 'YXZ';
      carMesh.rotation.set(carSim.pitch, carSim.heading, carSim.roll);
      const spin = (carSim.speed / carSim.p.wheelRadius) * dt;
      for (const w of carMesh.userData.wheels) {
        w.spin.rotation.x += spin;
        if (w.steer) w.steer.rotation.y = -input.steer * 0.45;
      }
      const fx = Math.sin(carSim.heading);
      const fz = Math.cos(carSim.heading);
      const k = 1 - Math.exp(-8 * dt);
      camera.position.x += (carSim.x - fx * chaseDist - camera.position.x) * k;
      camera.position.y += (carSim.y + 3.2 - camera.position.y) * k;
      camera.position.z += (carSim.z - fz * chaseDist - camera.position.z) * k;
      camera.lookAt(carSim.x + fx * 6, carSim.y + 1.4, carSim.z + fz * 6);
      const fov = 55 + Math.min(12, Math.abs(carSim.speed) * 0.25);
      if (Math.abs(camera.fov - fov) > 0.05) {
        camera.fov = fov;
        camera.updateProjectionMatrix();
      }
      controls.target.set(carSim.x, carSim.y, carSim.z);
      readoutEl.textContent = `car ${Math.abs(carSim.speed * 3.6).toFixed(0)} km/h | E ${(carSim.x + ORIGIN[0]).toFixed(1)} N ${(ORIGIN[1] - carSim.z).toFixed(1)} | ${carSim.y.toFixed(2)} m`;
    } else {
      controls.update();
    }
    // lane markings are 0.12 m wide - only worth rendering when zoomed in
    if (groups.markings) {
      const cb = document.getElementById('showMarkings');
      groups.markings.visible = !!(cb && cb.checked) && camera.position.distanceTo(controls.target) < 300;
    }
    renderer.render(scene, camera);
  });
}

let renderer = null;
let scene = null;
let camera = null;
let controls = null;

// drive mode state (car.js CarSim), C toggles car vs mouse controls
const carSim = new CarSim();
let carMesh = null;
let carMode = false;
let chaseDist = 9;
const keys = new Set();

function carInput() {
  const throttle = (keys.has('KeyW') || keys.has('ArrowUp') ? 1 : 0)
    - (keys.has('KeyS') || keys.has('ArrowDown') ? 1 : 0);
  const steer = (keys.has('KeyA') || keys.has('ArrowLeft') ? 1 : 0)
    - (keys.has('KeyD') || keys.has('ArrowRight') ? 1 : 0);
  return { throttle, steer, handbrake: keys.has('Space') };
}

function setCarMode(on) {
  if (on === carMode) return;
  carMode = on;
  const cb = document.getElementById('driveMode');
  if (cb) cb.checked = on;
  if (controls) controls.enabled = !on;
  if (on) {
    const t = controls.target;
    const dx = t.x - camera.position.x;
    const dz = t.z - camera.position.z;
    const heading = Math.hypot(dx, dz) > 1 ? Math.atan2(dx, dz) : 0;
    carSim.reset(t.x, t.z, heading);
  }
  const helpEl = document.getElementById('help');
  if (helpEl) {
    helpEl.textContent = carMode
      ? 'Drive: W/S or ↑/↓ throttle & brake · A/D or ←/→ steer · Space handbrake · wheel camera distance · C or Esc mouse controls'
      : 'Controls: left-drag pan · right-drag rotate around cursor · wheel zoom at cursor · C drive the car';
  }
}

if (isBrowser) {
  renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setSize(window.innerWidth, window.innerHeight);
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  document.getElementById('app').appendChild(renderer.domElement);

  scene = new THREE.Scene();
  scene.background = new THREE.Color(0xdfe4ea);
  camera = new THREE.PerspectiveCamera(55, window.innerWidth / window.innerHeight, 0.1, 9000);
  camera.position.set(-150, 95, -215);

  controls = new OrbitControls(camera, renderer.domElement);
  controls.target.set(0, 48, 0);
  controls.enableDamping = true;
  controls.mouseButtons = { LEFT: THREE.MOUSE.PAN, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.ROTATE };
  controls.screenSpacePanning = false;
  controls.zoomToCursor = true;

  scene.add(new THREE.HemisphereLight(0xffffff, 0x334455, 1.0));
  const sun = new THREE.DirectionalLight(0xffffff, 1.6);
  sun.position.set(-300, 500, 200);
  scene.add(sun);

  window.addEventListener('resize', () => {
    camera.aspect = window.innerWidth / window.innerHeight;
    camera.updateProjectionMatrix();
    renderer.setSize(window.innerWidth, window.innerHeight);
  });

  // debug/testing hook (used by tools/e2e_parametric.mjs to inspect the live scene)
  window.__parametric = {
    get scene() { return scene; },
    get camera() { return camera; },
    get renderer() { return renderer; },
    ready: false,
  };

  window.addEventListener('keydown', (ev) => {
    if (ev.code === 'KeyC' && !ev.repeat) { setCarMode(!carMode); return; }
    if (ev.code === 'Escape' && carMode) { setCarMode(false); return; }
    keys.add(ev.code);
    if (carMode && ['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Space'].includes(ev.code)) ev.preventDefault();
  });
  window.addEventListener('keyup', (ev) => keys.delete(ev.code));
  window.addEventListener('blur', () => keys.clear());
  renderer.domElement.addEventListener('wheel', (ev) => {
    if (!carMode) return;
    ev.preventDefault();
    chaseDist = Math.min(20, Math.max(5, chaseDist + ev.deltaY * 0.01));
  }, { passive: false });

  main().then(() => { window.__parametric.ready = true; }).catch((e) => {
    const el = document.getElementById('splashMsg');
    if (el) el.textContent = 'error: ' + e.message;
    console.error(e);
  });
}
