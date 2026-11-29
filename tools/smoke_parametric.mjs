// Node smoke test for the parametric viewer geometry: imports src/parametric.js
// (browser bootstrap is guarded), runs every geometry builder over the real
// data/parametric_scene.json and validates the generated index buffers.
// Run: node tools/smoke_parametric.mjs
import { readFileSync, writeFileSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const repo = dirname(dirname(fileURLToPath(import.meta.url)));
const tmp = mkdtempSync(join(tmpdir(), 'smoke-param-'));

function rewrite(srcPath, outPath, extra = []) {
  let src = readFileSync(srcPath, 'utf8');
  src = src.replaceAll("from 'three'", `from ${JSON.stringify(join(repo, 'vendor/three.module.js'))}`);
  for (const [from, to] of extra) src = src.replaceAll(from, to);
  writeFileSync(outPath, src);
  return outPath;
}

// OrbitControls is only used by the browser bootstrap - stub it out in node
const orbitStub = join(tmp, 'orbit_stub.mjs');
writeFileSync(orbitStub, 'export class OrbitControls {}\n');

const osm3dDebug = rewrite(join(repo, 'src/osm3d.js'), join(tmp, 'osm3d_debug.mjs'), [
  ["from './utm.js'", `from ${JSON.stringify(join(repo, 'src/utm.js'))}`],
]);
const carDebug = rewrite(join(repo, 'src/car.js'), join(tmp, 'car_debug.mjs'));
const parametricDebug = rewrite(join(repo, 'src/parametric.js'), join(tmp, 'parametric_debug.mjs'), [
  ["from 'three/addons/controls/OrbitControls.js'", `from ${JSON.stringify(orbitStub)}`],
  ["from './grid.js'", `from ${JSON.stringify(join(repo, 'src/grid.js'))}`],
  ["from './osm3d.js'", `from ${JSON.stringify(osm3dDebug)}`],
  ["from './car.js'", `from ${JSON.stringify(carDebug)}`],
]);

const mod = await import(parametricDebug);
const scene = JSON.parse(readFileSync(join(repo, 'data/parametric_scene.json'), 'utf8'));

function checkGeometry(geo, label) {
  const pos = geo.getAttribute('position');
  if (!pos || pos.count === 0) throw new Error(`${label}: empty geometry`);
  if (pos.count * 3 !== pos.array.length) throw new Error(`${label}: position array mismatch`);
  const idx = geo.getIndex();
  if (idx) {
    for (let i = 0; i < idx.count; i++) {
      const v = idx.getX(i);
      if (!Number.isInteger(v) || v < 0 || v >= pos.count) {
        throw new Error(`${label}: index ${v} out of range 0..${pos.count - 1}`);
      }
    }
  }
  for (const v of pos.array) if (!Number.isFinite(v)) throw new Error(`${label}: non-finite vertex`);
}

let n = 0;
const dgmFlat = () => 45.0;
for (const prim of scene.primitives) {
  if (prim.type === 'building') {
    checkGeometry(mod.buildingGeometry(prim.ring, prim.base, prim.roof, prim.roof_shape || 'flat', prim.roof_height || 0), `building ${prim.osm_id}`);
  } else if (prim.type === 'street' || prim.type === 'railway') {
    if (prim.line.length !== prim.heights.length) {
      throw new Error(`line ${prim.osm_id}: ${prim.line.length} points vs ${prim.heights.length} heights`);
    }
    checkGeometry(mod.ribbonGeometry(prim.line, prim.heights, prim.width), `line ${prim.osm_id}`);
    for (const g of mod.laneMarkingGeometries(prim)) checkGeometry(g, `marking ${prim.osm_id}`);
  } else if (prim.type === 'marking') {
    if (prim.line.length !== prim.heights.length) {
      throw new Error(`marking ${prim.osm_id}: ${prim.line.length} points vs ${prim.heights.length} heights`);
    }
    if (!prim.lanes || prim.lanes < 2) throw new Error(`marking ${prim.osm_id}: needs lanes >= 2`);
    const gs = mod.laneMarkingGeometries(prim);
    if (gs.length === 0) throw new Error(`marking ${prim.osm_id}: no marking geometries`);
    for (const g of gs) checkGeometry(g, `marking ${prim.osm_id}`);
  } else if (prim.type === 'area' || prim.type === 'junction') {
    checkGeometry(mod.slabGeometry(prim.rings, prim.height, dgmFlat, prim.heights || null), `area ${prim.osm_id}`);
  } else if (prim.type === 'bridge') {
    checkGeometry(mod.slabGeometry([prim.ring], prim.deck, dgmFlat), `bridge ${prim.osm_id}`);
  } else {
    throw new Error(`unknown primitive type ${prim.type}`);
  }
  n++;
}
// terrain mesh must face upward (regression: wrong index winding made the whole
// terrain invisible from above, so the scene looked collapsed onto a line)
const dgmH = JSON.parse(readFileSync(join(repo, 'data/dgm_osm_region.json'), 'utf8'));
const dgmVals = new Float32Array(readFileSync(join(repo, 'data/dgm_osm_region.bin')).buffer);
const terr = mod.buildTerrainMesh({ header: dgmH, values: dgmVals }, null, scene.origin_utm33);
{
  const pos = terr.getAttribute('position');
  const idx = terr.getIndex();
  const f = Math.floor(idx.count / 2 / 3) * 3;
  const v = [idx.getX(f), idx.getX(f + 1), idx.getX(f + 2)];
  const p = (i) => [pos.getX(v[i]), pos.getY(v[i]), pos.getZ(v[i])];
  const [a, b, c] = [p(0), p(1), p(2)];
  const ux = b[0] - a[0], uy = b[1] - a[1], uz = b[2] - a[2];
  const wx = c[0] - a[0], wy = c[1] - a[1], wz = c[2] - a[2];
  const ny = uz * wx - ux * wz;
  if (!(ny > 0)) throw new Error(`terrain face normal points down (ny=${ny}) - invisible from above`);
}
// drive grids: deck over the bridge footprint, canyon ground underneath (hollow)
const osm3d = await import(osm3dDebug);
const bridgePolys = scene.primitives.filter((p) => p.type === 'bridge')
  .map((p) => p.ring.map(([x, z]) => [x + osm3d.ORIGIN[0], osm3d.ORIGIN[1] - z]));
const step = 2;
const sh = { origin_x: dgmH.origin_x, origin_y: dgmH.origin_y, cellsize: dgmH.cellsize * step,
             ncols: Math.ceil(dgmH.ncols / step), nrows: Math.ceil(dgmH.nrows / step) };
const terrainAt = (e, n) => {
  for (const poly of bridgePolys) {
    const xs = poly.map((q) => q[0]); const ys = poly.map((q) => q[1]);
    if (e < Math.min(...xs) || e > Math.max(...xs) || n < Math.min(...ys) || n > Math.max(...ys)) continue;
    if (osm3d.pointInPoly(e, n, poly)) return 40.0; // canyon level under decks
  }
  return dgmVals[Math.min(dgmH.nrows - 1, Math.max(0, Math.floor((n - dgmH.origin_y) / dgmH.cellsize))) * dgmH.ncols
    + Math.min(dgmH.ncols - 1, Math.max(0, Math.floor((e - dgmH.origin_x) / dgmH.cellsize)))];
};
const drive = mod.buildDriveGrids(scene.primitives, sh, terrainAt, bridgePolys);
let deckCells = 0, underCells = 0, hollow = 0;
for (const poly of bridgePolys) {
  const xs = poly.map((q) => q[0]); const ys = poly.map((q) => q[1]);
  const cx = (Math.min(...xs) + Math.max(...xs)) / 2, cy = (Math.min(...ys) + Math.max(...ys)) / 2;
  const col = Math.floor((cx - sh.origin_x) / sh.cellsize), row = Math.floor((cy - sh.origin_y) / sh.cellsize);
  if (row < 0 || row >= sh.nrows || col < 0 || col >= sh.ncols) continue;
  const i = row * sh.ncols + col;
  if (drive.deckH[i] > -1e8) { deckCells++; if (drive.deckH[i] - drive.driveH[i] > 2) hollow++; }
  else underCells++;
}
if (deckCells === 0) throw new Error('no deck cells stamped over bridge footprints');
if (hollow === 0) throw new Error('deck not hollow: deckH must exceed driveH under bridges');
// merged per-group geometry (the viewer renders one mesh per group)
{
  const geoms = { buildings: [], streets: [], railways: [], areas: [], bridges: [] };
  let nMarkingGeoms = 0;
  for (const prim of scene.primitives) {
    if (prim.type === 'building') geoms.buildings.push({ geo: mod.buildingGeometry(prim.ring, prim.base, prim.roof, prim.roof_shape || 'flat', prim.roof_height || 0), color: 0xc9c2b4 });
    else if (prim.type === 'street' || prim.type === 'railway') {
      geoms[prim.type === 'railway' ? 'railways' : 'streets'].push({ geo: mod.ribbonGeometry(prim.line, prim.heights, prim.width), color: 0x888888 });
      for (const g of mod.laneMarkingGeometries(prim)) { geoms.markings ||= []; geoms.markings.push({ geo: g, color: 0xe8e8e8 }); nMarkingGeoms++; }
    } else if (prim.type === 'marking') {
      geoms.markings ||= [];
      for (const g of mod.laneMarkingGeometries(prim)) { geoms.markings.push({ geo: g, color: 0xe8e8e8 }); nMarkingGeoms++; }
    }
    else if (prim.type === 'area' || prim.type === 'junction') geoms.areas.push({ geo: mod.slabGeometry(prim.rings, prim.height, dgmFlat, prim.heights || null, prim.kind === 'bridge' && prim.deck_bottom !== undefined ? prim.deck_bottom : null), color: 0x999999 });
    else if (prim.type === 'bridge') geoms.bridges.push({ geo: mod.buildingGeometry(prim.ring, prim.deck_bottom, prim.deck, 'flat', 0), color: 0x8a8f98 });
  }
  if (nMarkingGeoms === 0) throw new Error('no lane marking geometries generated');
  for (const [name, items] of Object.entries(geoms)) {
    if (!items.length) continue;
    checkGeometry(mod.mergeGeometries(items), `merged:${name}`);
  }
}
console.log(`smoke_parametric OK: ${n} primitives, geometry valid, terrain faces up, drive grids OK (${deckCells} deck cells, hollow under deck), merged groups valid`);
