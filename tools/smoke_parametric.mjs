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
const parametricDebug = rewrite(join(repo, 'src/parametric.js'), join(tmp, 'parametric_debug.mjs'), [
  ["from 'three/addons/controls/OrbitControls.js'", `from ${JSON.stringify(orbitStub)}`],
  ["from './grid.js'", `from ${JSON.stringify(join(repo, 'src/grid.js'))}`],
  ["from './osm3d.js'", `from ${JSON.stringify(osm3dDebug)}`],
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
    checkGeometry(mod.buildingGeometry(prim.ring, prim.base, prim.roof), `building ${prim.osm_id}`);
  } else if (prim.type === 'street' || prim.type === 'railway') {
    if (prim.line.length !== prim.heights.length) {
      throw new Error(`line ${prim.osm_id}: ${prim.line.length} points vs ${prim.heights.length} heights`);
    }
    checkGeometry(mod.ribbonGeometry(prim.line, prim.heights, prim.width), `line ${prim.osm_id}`);
  } else if (prim.type === 'area' || prim.type === 'junction') {
    checkGeometry(mod.slabGeometry(prim.rings, prim.height, dgmFlat), `area ${prim.osm_id}`);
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
console.log(`smoke_parametric OK: ${n} primitives, all geometry buffers valid, terrain faces up`);
