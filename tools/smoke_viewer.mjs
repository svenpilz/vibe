import { readFileSync, writeFileSync, mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const repo = dirname(dirname(fileURLToPath(import.meta.url)));
const tmp = mkdtempSync(join(tmpdir(), 'smoke-'));

let src = readFileSync(join(repo, 'src/osm3d.js'), 'utf8');
src = src.replace("from 'three'", `from ${JSON.stringify(join(repo, 'vendor/three.module.js'))}`)
         .replace("from './utm.js'", `from ${JSON.stringify(join(repo, 'src/utm.js'))}`);
const debugPath = join(tmp, 'osm3d_debug.mjs');
writeFileSync(debugPath, src);

let carSrc = readFileSync(join(repo, 'src/car.js'), 'utf8');
carSrc = carSrc.replace("from 'three'", `from ${JSON.stringify(join(repo, 'vendor/three.module.js'))}`);
const carPath = join(tmp, 'car_debug.mjs');
writeFileSync(carPath, carSrc);

const osm3d = await import(debugPath);
const car = await import(carPath);
const { wgs84ToUtm33 } = await import(join(repo, 'src/utm.js'));

const osm = JSON.parse(readFileSync(join(repo, 'data/osm_friedenauer_bruecke.geojson'), 'utf8'));
const objs = JSON.parse(readFileSync(join(repo, 'data/osm_objects_friedenauer_bruecke.geojson'), 'utf8'));
const domH = JSON.parse(readFileSync(join(repo, 'data/dom_osm_region.json'), 'utf8'));
const domVals = new Float32Array(readFileSync(join(repo, 'data/dom_osm_region.bin')).buffer);
const dgmH = JSON.parse(readFileSync(join(repo, 'data/dgm_osm_region.json'), 'utf8'));
const dgmVals = new Float32Array(readFileSync(join(repo, 'data/dgm_osm_region.bin')).buffer);

function makeSampler(header, values) {
  const nc = header.ncols, nr = header.nrows, cs = header.cellsize;
  return (e, n) => {
    let col = (e - header.origin_x) / cs - 0.5, row = (n - header.origin_y) / cs - 0.5;
    col = Math.min(Math.max(col, 0), nc - 1 - 1e-9); row = Math.min(Math.max(row, 0), nr - 1 - 1e-9);
    const c0 = Math.floor(col), r0 = Math.floor(row), c1 = Math.min(c0 + 1, nc - 1), r1 = Math.min(r0 + 1, nr - 1);
    const fx = col - c0, fy = row - r0;
    const c = [values[r0*nc+c0], values[r0*nc+c1], values[r1*nc+c0], values[r1*nc+c1]];
    return c[0]*(1-fx)*(1-fy) + c[1]*fx*(1-fy) + c[2]*(1-fx)*fy + c[3]*fx*fy;
  };
}

const dgmS = makeSampler(dgmH, dgmVals), domS = makeSampler(domH, domVals);
const domGrid = { header: domH, values: domVals };
const learnedH = JSON.parse(readFileSync(join(repo, 'data/dom_object_mask_osm_region.json'), 'utf8'));
const learnedMask = new Uint8Array(readFileSync(join(repo, 'data/dom_object_mask_osm_region.bin')).buffer);
const protH = JSON.parse(readFileSync(join(repo, 'data/protected_mask_osm_region.json'), 'utf8'));
const protMask = new Uint8Array(readFileSync(join(repo, 'data/protected_mask_osm_region.bin')).buffer);
const protectedGrid = { header: protH, values: protMask };
const vegH = JSON.parse(readFileSync(join(repo, 'data/vegetation_mask_osm_region.json'), 'utf8'));
const vegMask = new Uint8Array(readFileSync(join(repo, 'data/vegetation_mask_osm_region.bin')).buffer);
const vegGrid = { header: vegH, values: vegMask };
const domMask = osm3d.buildDomMask(objs, domGrid, { header: domH, values: dgmVals }, protectedGrid, vegGrid);
const maskFn = (e, n) => osm3d.maskAt(domMask, domH, e, n) || osm3d.maskAt(learnedMask, learnedH, e, n)
  || (!osm3d.maskAt(protMask, protH, e, n) && domS(e, n) - dgmS(e, n) >= 2.0);
const learnedCells = learnedMask.reduce((a, b) => a + b, 0);
const bridgePolys = osm3d.buildBridgePolys(osm);
const deckMed = osm3d.deckMedians(domS, domGrid, bridgePolys, maskFn);
const tgtH = JSON.parse(readFileSync(join(repo, 'data/dom_train_target_osm_region.json'), 'utf8'));
const tgtVals = new Float32Array(readFileSync(join(repo, 'data/dom_train_target_osm_region.bin')).buffer);
const tgtOk = tgtH.ncols === domH.ncols && tgtH.nrows === domH.nrows && tgtVals.length === tgtH.ncols * tgtH.nrows;
const cnnH = JSON.parse(readFileSync(join(repo, 'data/dom_cnn_height_osm_region.json'), 'utf8'));
const cnnVals = new Float32Array(readFileSync(join(repo, 'data/dom_cnn_height_osm_region.bin')).buffer);
// OSM elevation source = region-wide CNN filtered-DOM grid, mirroring src/main.js
const domfS = makeSampler(cnnH, cnnVals);
const cnnOk = cnnH.ncols === domH.ncols && cnnH.nrows === domH.nrows
  && cnnH.origin_x === domH.origin_x && cnnH.origin_y === domH.origin_y && cnnVals.length === cnnH.ncols * cnnH.nrows;
let cnnMin = 1e9, cnnMax = -1e9;
for (let i = 0; i < cnnVals.length; i++) { if (cnnVals[i] !== cnnH.nodata) { if (cnnVals[i] < cnnMin) cnnMin = cnnVals[i]; if (cnnVals[i] > cnnMax) cnnMax = cnnVals[i]; } }
const assign = osm3d.makeHeightAssigner(dgmS, domS, domfS, bridgePolys, deckMed, maskFn);
const colorFor = () => [0.5, 0.5, 0.5];

const renderFeatures = osm3d.dedupeAreas(osm.features);
const dropped = osm.features.length - renderFeatures.length;
let nArea = 0, nLine = 0, nBridge = 0, nRail = 0; const errors = []; const boxes = [];
for (const f of renderFeatures) {
  const p = f.properties;
  if (!osm3d.renderable(p)) continue; // no tunnels except building_passage, no private ways
  const isArea = 'area:highway' in p || p['man_made'] === 'bridge' || ('railway' in p && f.geometry.type === 'Polygon');
  const isLine = ('highway' in p || 'railway' in p) && f.geometry.type === 'LineString';
  if (!isArea && !isLine) continue;
  try {
    const opts = { colorFor,
                   areaMedian: (poly) => osm3d.areaInsetDomMedian(domS, domGrid, poly, 2.0,
                     (e, n) => maskFn(e, n) || osm3d.inBridgeMask(e - osm3d.ORIGIN[0], osm3d.ORIGIN[1] - n, bridgePolys)),
                   bridgePolys, dgmAt: dgmS, domAt: domS, domGrid, maskFn,
                   domWindowMedianAt: (e, n) => osm3d.domWindowMedian(domS, e, n, 2, maskFn) };
    const geos = isArea ? osm3d.buildPolygonGeometry(f, assign, opts) : osm3d.buildLineGeometry(f, assign, opts);
    if (!geos) { errors.push(`null ${p.osm_id}`); continue; }
    if (!geos[0].getAttribute('uv')) errors.push(`missing uv ${p.osm_id}`);
    for (const g of geos) {
      g.computeBoundingBox();
      const bb = g.boundingBox;
      boxes.push({ id: p.osm_id, cls: p['man_made'] || p['area:highway'] || p.highway, area: isArea,
                   wall: p['man_made'] === 'bridge' && geos.length > 1 && g === geos[1],
                   span: +(Math.max(bb.max.x - bb.min.x, bb.max.z - bb.min.z)).toFixed(1),
                   minY: +bb.min.y.toFixed(2), maxY: +bb.max.y.toFixed(2) });
    }
    if (p['man_made'] === 'bridge') nBridge++;
    if (isArea) nArea++; else { nLine++; if (p.railway) nRail++; }
  } catch (e) { errors.push(`${p.osm_id}: ${e.message}`); }
}

const northPt = osm3d.projectRing([[13.337387, 52.472]])[0];
const eastPt = osm3d.projectRing([[13.345, 52.467178]])[0];
const fail0 = [];
// shared-vertex cache: the same OSM node must render at one height even when
// different adjacent objects pass different inset sample points
const firstAreaF = osm.features.find((f) => f.properties['area:highway'] && f.geometry.type === 'Polygon');
if (firstAreaF) {
  const c0 = firstAreaF.geometry.coordinates[0][0];
  const [e0, n0] = wgs84ToUtm33(c0[1], c0[0]);
  const a1 = assign(e0, n0, firstAreaF.properties, null, null, 'area');
  const a2 = assign(e0, n0, firstAreaF.properties, [e0 + 2, n0 + 2], null, 'area');
  if (a1.height !== a2.height) fail0.push(`shared-vertex cache broken: ${a1.height} != ${a2.height}`);
} else {
  fail0.push('no area feature found for shared-vertex cache check');
}
if (learnedCells < 50000) fail0.push(`learned object mask suspiciously small: ${learnedCells}`);
if (!(northPt[1] < -400)) fail0.push(`north must map to -z, got ${JSON.stringify(northPt)}`);
if (!(eastPt[0] > 400)) fail0.push(`east must map to +x, got ${JSON.stringify(eastPt)}`);
const maskedCells = domMask.reduce((a, b) => a + b, 0);
if (maskedCells < 500) fail0.push(`DOM mask too small: ${maskedCells} cells (lamps/trees should mask many cells)`);
if (!cnnOk) fail0.push('dom_cnn_height grid header/size mismatch');
if (!tgtOk) fail0.push('dom_train_target grid header/size mismatch');
// ground layer + extruded buildings
const bld = JSON.parse(readFileSync(join(repo, 'data/osm_buildings_friedenauer_bruecke.geojson'), 'utf8'));
if (!bld.features || bld.features.length < 500) fail0.push(`buildings geojson missing/small: ${bld.features && bld.features.length}`);
const nParts = bld.features.filter((f) => f.properties.building_part).length;
const nParents = bld.features.filter((f) => f.properties.has_parts).length;
if (nParts < 100 || nParents < 50) fail0.push(`building:parts not extracted/linked: ${nParts} parts, ${nParents} parents`);
const bldRings = bld.features.map((f) => osm3d.projectRing(osm3d.ringsOf(f)[0]));
// tunnel=building_passage ways (mirrors src/main.js): rendered at ground level,
// with a cutout corridor in every building they cross; the ground layer stays
// inside the corridors
const passageWays = renderFeatures
  .filter((f) => f.properties.tunnel === 'building_passage' && f.geometry.type === 'LineString' && osm3d.renderable(f.properties))
  .map((f) => ({ props: f.properties, pts: osm3d.projectRing(f.geometry.coordinates) }));
const clearPolys = [];
let nCutBuildings = 0;
for (const ring of bldRings) {
  const cuts = osm3d.passageCutouts(passageWays, ring);
  if (!cuts.length) continue;
  nCutBuildings++;
  for (const c of cuts) clearPolys.push(osm3d.cutoutRect(c));
}
const bmask = osm3d.rasterizePolysMask(domH, bldRings, clearPolys);
const bcells = bmask.reduce((a, b) => a + b, 0);
if (bcells < 20000) fail0.push(`building cutout mask too small: ${bcells}`);
// canyon-filled DGM: bridge area masked, hole interpolated orthogonal to the bridge tangent (no nodata inside bridge footprint)
const harmH = JSON.parse(readFileSync(join(repo, 'data/dgm_canyon_osm_region.json'), 'utf8'));
const harmVals = new Float32Array(readFileSync(join(repo, 'data/dgm_canyon_osm_region.bin')).buffer);
if (harmH.ncols !== domH.ncols || harmVals.length !== domH.ncols * domH.nrows) fail0.push('dgm_canyon region grid header/size mismatch');
let holeBad = 0;
for (const poly of bridgePolys) {
  const xs = poly.map((p) => p[0]), zs = poly.map((p) => p[1]);
  const c0 = Math.max(0, Math.floor((Math.min(...xs) + osm3d.ORIGIN[0] - domH.origin_x) / domH.cellsize - 0.5));
  const c1 = Math.min(domH.ncols - 1, Math.ceil((Math.max(...xs) + osm3d.ORIGIN[0] - domH.origin_x) / domH.cellsize - 0.5));
  const r0 = Math.max(0, Math.floor((osm3d.ORIGIN[1] - Math.max(...zs) - domH.origin_y) / domH.cellsize - 0.5));
  const r1 = Math.min(domH.nrows - 1, Math.ceil((osm3d.ORIGIN[1] - Math.min(...zs) - domH.origin_y) / domH.cellsize - 0.5));
  for (let row = r0; row <= r1; row++) {
    const n = domH.origin_y + (row + 0.5) * domH.cellsize;
    for (let col = c0; col <= c1; col++) {
      const e = domH.origin_x + (col + 0.5) * domH.cellsize;
      const x = e - osm3d.ORIGIN[0], z = osm3d.ORIGIN[1] - n;
      if (osm3d.pointInPoly(x, z, poly) && harmVals[row * domH.ncols + col] === harmH.nodata) holeBad++;
    }
  }
}
if (holeBad > 0) fail0.push(`canyon-filled DGM has ${holeBad} nodata cells inside bridge footprints (hole not filled)`);
// mirror src/main.js: domf ground starts from the CNN filtered-DOM grid, with
// bridge-footprint cells overwritten by the canyon-filled DGM (ground under
// bridges = interpolated ground, not deck)
const domfGroundVals = new Float32Array(cnnVals);
// passage corridors keep the plain DGM in the ground grid (the filtered DOM on a
// building footprint is the roof); the bridge overwrite below wins where both apply
if (clearPolys.length) {
  const pmask = osm3d.rasterizePolysMask(domH, clearPolys);
  for (let i = 0; i < pmask.length; i++) if (pmask[i]) domfGroundVals[i] = dgmVals[i];
}
for (const poly of bridgePolys) {
  const xs = poly.map((q) => q[0]), zs = poly.map((q) => q[1]);
  const pad = Math.ceil(2.5 / domH.cellsize) + 1;
  const c0 = Math.max(0, Math.floor((Math.min(...xs) + osm3d.ORIGIN[0] - domH.origin_x) / domH.cellsize - 0.5) - pad);
  const c1 = Math.min(domH.ncols - 1, Math.ceil((Math.max(...xs) + osm3d.ORIGIN[0] - domH.origin_x) / domH.cellsize - 0.5) + pad);
  const r0 = Math.max(0, Math.floor((osm3d.ORIGIN[1] - Math.max(...zs) - domH.origin_y) / domH.cellsize - 0.5) - pad);
  const r1 = Math.min(domH.nrows - 1, Math.ceil((osm3d.ORIGIN[1] - Math.min(...zs) - domH.origin_y) / domH.cellsize - 0.5) + pad);
  for (let row = r0; row <= r1; row++) {
    const n = domH.origin_y + (row + 0.5) * domH.cellsize;
    for (let col = c0; col <= c1; col++) {
      const e = domH.origin_x + (col + 0.5) * domH.cellsize;
      // same mask as src/main.js: bridge polygon + BRIDGE_BUFFER
      if (osm3d.inBridgeMask(e - osm3d.ORIGIN[0], osm3d.ORIGIN[1] - n, bridgePolys)) {
        domfGroundVals[row * domH.ncols + col] = harmVals[row * domH.ncols + col];
      }
    }
  }
}
// feature-height grid (mirrors src/main.js): the ground is clamped below every
// rendered feature, so roads/rails in a cutting are never covered by ground
const featOpts = { colorFor: () => [0.5, 0.5, 0.5],
                   areaMedian: (poly) => osm3d.areaInsetDomMedian(domS, domGrid, poly, 2.0,
                     (e, n) => maskFn(e, n) || osm3d.inBridgeMask(e - osm3d.ORIGIN[0], osm3d.ORIGIN[1] - n, bridgePolys)),
                   bridgePolys, dgmAt: dgmS, domAt: domS, domGrid, maskFn,
                   domWindowMedianAt: (e, n) => osm3d.domWindowMedian(domS, e, n, 2, maskFn) };
const roadGround = new Uint8Array(domH.ncols * domH.nrows);
const featH = osm3d.buildFeatureHeightGrid(domH, renderFeatures, assign, featOpts, roadGround);
const groundGeo = osm3d.buildGroundMesh({ header: domH, values: domfGroundVals }, bmask, featH, roadGround);
const gstep = domH.ncols * domH.nrows > 1000000 ? 2 : 1;
const fullTris = (Math.ceil(domH.nrows / gstep) - 1) * (Math.ceil(domH.ncols / gstep) - 1) * 2;
const gTris = groundGeo.getIndex().count / 3;
// building cutouts remove triangles; adaptive subdivision of cutting quads adds
// a few back - so allow a small excess over the uniform-step triangle count
if (!(gTris < fullTris * 1.5 && gTris > fullTris * 0.5)) fail0.push(`ground mesh cutout wrong: ${gTris}/${fullTris} tris`);
const bg = osm3d.buildBuildingGeometry(bldRings[0], 60, 45);
if (!bg[0] || !bg[1] || bg[0].getIndex().count === 0 || bg[1].getIndex().count === 0) fail0.push('building geometry empty');
const rg = osm3d.buildBuildingGeometry(bldRings[0], 50, 45, [], true);
rg[1].computeBoundingBox();
if (!(rg[1].boundingBox.min.y > 49)) fail0.push('building=roof must hover as a slab: skirt must not reach the ground');
const gp = groundGeo.getAttribute('position');
if (!(roadGround[0] ? gp.getY(0) <= cnnVals[0] + 1e-6 : gp.getY(0) < cnnVals[0])) fail0.push('ground layer must sit below the filtered-DOM surface (no z-fighting)');
// regression (way/344256561, way/133988508): on cells of road areas that are
// neither on nor below a bridge the rendered ground must NOT be lower than the
// dom-filtered grid - otherwise a ground-level road on a slope looks like a ramp
{
  // vertex map of the actual ground mesh: cell index -> emitted y
  const ox = domH.origin_x - osm3d.ORIGIN[0], oz = osm3d.ORIGIN[1] - domH.origin_y;
  const vY = new Map();
  for (let i = 0; i < gp.count; i++) {
    const col = Math.round((gp.getX(i) - ox) / domH.cellsize - 0.5);
    const row = Math.round((oz - gp.getZ(i)) / domH.cellsize - 0.5);
    vY.set(row * domH.ncols + col, gp.getY(i));
  }
  let rgChecked = 0, rgBad = 0;
  for (let i = 0; i < roadGround.length; i++) {
    if (!roadGround[i] || domfGroundVals[i] === domH.nodata || !vY.has(i)) continue;
    rgChecked++;
    if (vY.get(i) < domfGroundVals[i] - 1e-3) rgBad++; // 1e-3 m: float32 eps at ~50 m is ~4e-6
  }
  if (rgChecked < 1000) fail0.push(`road-area ground mask too small to verify: ${rgChecked} emitted cells`);
  if (rgBad > 0) fail0.push(`ground below dom-filtered on ${rgBad}/${rgChecked} road-area cells not on/below bridges`);
  // the reported ways themselves: ground at their vertices must be at the
  // dom-filtered level (within the line-stamp tolerance), not meters below
  const cellIdx = (e, n) => {
    const col = Math.min(Math.max(Math.floor((e - domH.origin_x) / domH.cellsize - 0.5), 0), domH.ncols - 1);
    const row = Math.min(Math.max(Math.floor((n - domH.origin_y) / domH.cellsize - 0.5), 0), domH.nrows - 1);
    return row * domH.ncols + col;
  };
  for (const wid of [344256561, 133988508]) {
    const wf = osm.features.find((f) => f.properties.osm_id === wid);
    if (!wf) { fail0.push(`way/${wid} not in extract`); continue; }
    for (const [lon, lat] of wf.geometry.coordinates) {
      const [e, n] = wgs84ToUtm33(lat, lon);
      const i = cellIdx(e, n);
      const ground = vY.get(i) ?? groundYAt(e, n);
      if (ground < domfGroundVals[i] - 0.75) {
        fail0.push(`way/${wid}: ground ${ground.toFixed(2)} is below dom-filtered ${domfGroundVals[i].toFixed(2)} at (${e.toFixed(1)},${n.toFixed(1)}) - road would look like a ramp`);
      }
    }
  }
  // building way/118555610 (has_parts parent with only a small roof part): its
  // footprint must be cut out of the ground layer
  const p118 = bld.features.find((f) => f.properties.osm_id === 118555610);
  if (!p118) fail0.push('building way/118555610 not in buildings geojson');
  else {
    const ring118 = osm3d.projectRing(osm3d.ringsOf(p118)[0]);
    const [cx, cz] = osm3d.polygonCentroid(ring118);
    const i = cellIdx(cx + osm3d.ORIGIN[0], osm3d.ORIGIN[1] - cz);
    if (!bmask[i]) fail0.push('building way/118555610 footprint not cut out of the ground layer (ground covers the building)');
  }
  // regression: the ground layer must reach every building footprint edge - no
  // holes/moat around buildings, so the ground connects to the walls. Every
  // sampled footprint-boundary cell (or a direct neighbor) must have an emitted
  // ground vertex; the old coarse-block cutout left these up to 3 cells away
  {
    const groundH = osm3d.groundHeightGrid({ header: domH, values: domfGroundVals }, featH, roadGround).gMin;
    let nSamples = 0, worstDist = 0, worstId = null, nBaseBad = 0;
    for (let bi = 0; bi < bld.features.length; bi += 17) {
      const f = bld.features[bi];
      const ring = osm3d.projectRing(osm3d.ringsOf(f)[0]);
      // wall base as in src/main.js: lowest ground-layer height along the boundary
      const base = osm3d.ringBoundaryMinGridHeight(domH, domfGroundVals, groundH, ring) - osm3d.GROUND_OFFSET - 0.05;
      for (let i = 0; i < ring.length; i++) {
        const j = (i + 1) % ring.length;
        for (const [px, pz] of [[ring[i][0], ring[i][1]], [(ring[i][0] + ring[j][0]) / 2, (ring[i][1] + ring[j][1]) / 2]]) {
          const col = Math.min(Math.max(Math.floor((px + osm3d.ORIGIN[0] - domH.origin_x) / domH.cellsize - 0.5), 0), domH.ncols - 1);
          const row = Math.min(Math.max(Math.floor((osm3d.ORIGIN[1] - pz - domH.origin_y) / domH.cellsize - 0.5), 0), domH.nrows - 1);
          let bd = 99, by = null;
          for (let dr = -3; dr <= 3; dr++) for (let dc = -3; dc <= 3; dc++) {
            const rr = row + dr, cc = col + dc;
            if (rr < 0 || rr >= domH.nrows || cc < 0 || cc >= domH.ncols) continue;
            if (!vY.has(rr * domH.ncols + cc)) continue;
            const d = Math.max(Math.abs(dr), Math.abs(dc));
            if (d < bd) { bd = d; by = vY.get(rr * domH.ncols + cc); }
          }
          nSamples++;
          if (bd > worstDist) { worstDist = bd; worstId = f.properties.osm_id; }
          if (bd > 1) fail0.push(`building way/${f.properties.osm_id}: no ground vertex within 1 cell of the footprint edge (nearest ${bd} cells away) - hole/moat, ground not connected`);
          // the wall base must sit at/below the adjacent ground surface (buried, not floating)
          if (by !== null && base > by + 0.06) { nBaseBad++; if (nBaseBad < 5) fail0.push(`building way/${f.properties.osm_id}: wall base ${base.toFixed(2)} floats ${ (base - by).toFixed(2)} m above the adjacent ground ${by.toFixed(2)}`); }
        }
      }
    }
    if (nSamples < 5000) fail0.push(`footprint-edge ground coverage sample too small: ${nSamples}`);
    console.error(`footprint-edge check: ${nSamples} samples, worst nearest-ground distance ${worstDist} cells (way/${worstId}), base floating: ${nBaseBad}`);
  }
}
// the ground layer comes from the DOM-filtered grid: the viaduct area
// (way/1281699603) must be visible in it (elevated above the local DGM), while
// under the Friedenauer bridge it must stay at the canyon ground, not the deck
function groundYAt(e, n) {
  const x = e - osm3d.ORIGIN[0], z = osm3d.ORIGIN[1] - n;
  let best = null, bd = 1e9;
  for (let i = 0; i < gp.count; i++) {
    const d = (gp.getX(i) - x) ** 2 + (gp.getZ(i) - z) ** 2;
    if (d < bd) { bd = d; best = gp.getY(i); }
  }
  return best;
}
{
  const vf = osm.features.find(f => f.properties.osm_id === 1281699603);
  const vring = osm3d.projectRing(osm3d.ringsOf(vf)[0]);
  const [vcx, vcz] = osm3d.polygonCentroid(vring);
  const vbase = dgmS(vcx + osm3d.ORIGIN[0], osm3d.ORIGIN[1] - vcz);
  const gy = groundYAt(vcx + osm3d.ORIGIN[0], osm3d.ORIGIN[1] - vcz);
  if (!(gy > vbase + 1.0)) fail0.push(`viaduct not visible in the ground layer: groundY ${gy} vs base ${vbase.toFixed(2)}`);
  const bf = osm.features.find(f => f.properties.osm_id === 396510718);
  const bring = osm3d.projectRing(osm3d.ringsOf(bf)[0]);
  const [bcx, bcz] = osm3d.polygonCentroid(bring);
  const bdeck = deckMed[bridgePolys.findIndex(p => p.length && osm3d.pointInPoly(bcx, bcz, p))] ?? Math.max(...deckMed);
  const bgy = groundYAt(bcx + osm3d.ORIGIN[0], osm3d.ORIGIN[1] - bcz);
  if (!(bgy < bdeck - 2.0)) fail0.push(`ground under the bridge must be the canyon ground, not the deck: groundY ${bgy} vs deck ${bdeck}`);
}
// test ALONG the motorways and railway tracks: every motorway/railway vertex and
// segment midpoint inside a bridge footprint must render at the canyon ground
// (below) or snap to the deck (layer=1 / bridge=yes); the ground mesh must sit
// below the feature
{
  const harmS = makeSampler(harmH, harmVals);
  const assignUb = osm3d.makeHeightAssigner(dgmS, domS, domfS, bridgePolys, deckMed, maskFn, harmS);
  let nBelow = 0, nDeck = 0, badUb = 0;
  const checkPt = (e, n, p, kind) => {
    const x = e - osm3d.ORIGIN[0], z = osm3d.ORIGIN[1] - n;
    const pi = bridgePolys.findIndex(poly => osm3d.pointInPoly(x, z, poly));
    if (pi < 0) return;
    const a = assignUb(e, n, p, null, null, kind);
    const canyon = harmS(e, n);
    const deck = deckMed[pi];
    const gy = groundYAt(e, n);
    const isDeck = p.bridge === 'yes' || String(p.layer) === '1';
    if (isDeck) { nDeck++; if (Math.abs(a.height - deck) > 1.5) badUb++; }
    else {
      nBelow++;
      if (a.onBridge || Math.abs(a.height - canyon) > 1.0 || gy > a.height || gy > canyon + 0.01) badUb++;
    }
  };
  for (const f of osm.features) {
    const p = f.properties;
    const isMw = p.highway === 'motorway' || p.highway === 'motorway_link'
      || p['area:highway'] === 'motorway' || p['area:highway'] === 'motorway_link';
    const isRail = !!p.railway;
    if (!isMw && !isRail) continue;
    if (p.tunnel !== undefined && p.tunnel !== null && String(p.tunnel) !== 'no' && String(p.tunnel) !== 'building_passage') continue;
    if (p.access === 'private') continue;
    const kind = f.geometry.type === 'LineString' ? 'line' : 'area';
    const coords = f.geometry.type === 'LineString' ? f.geometry.coordinates
      : (f.geometry.type === 'Polygon' ? f.geometry.coordinates[0]
      : (f.geometry.geometries || []).filter(g => g.type === 'Polygon').flatMap(g => g.coordinates[0]));
    const pts = coords.map(([lon, lat]) => wgs84ToUtm33(lat, lon));
    for (const [e, n] of pts) checkPt(e, n, p, kind);
    if (f.geometry.type === 'LineString') {
      // also sample along the segments, not just at vertices
      for (let i = 0; i + 1 < pts.length; i++) {
        checkPt((pts[i][0] + pts[i + 1][0]) / 2, (pts[i][1] + pts[i + 1][1]) / 2, p, kind);
      }
    }
  }
  if (nBelow < 50) fail0.push(`too few under-bridge motorway/railway sample points to verify (${nBelow})`);
  if (badUb > 0) fail0.push(`under-bridge motorways/railways not at ground level: ${badUb} of ${nDeck + nBelow} samples bad (below ${nBelow}, deck ${nDeck})`);
}
// building passages end-to-end: way/264721657 (Ceciliengaerten, living_street)
// crosses building 118432715 - the way must render at ground level there (the
// filtered DOM on the footprint is the roof), and the building must get a cutout
// starting at ground level along the way tangent
{
  const wf = osm.features.find(f => f.properties.osm_id === 264721657);
  if (!wf || wf.properties.tunnel !== 'building_passage') fail0.push('example way/264721657 is not a building_passage in the data');
  else {
    const bf = bld.features.find(f => f.properties.osm_id === 118432715);
    if (!bf) fail0.push('building 118432715 (crossed by way/264721657) not in the buildings geojson');
    else {
      const ring = osm3d.projectRing(osm3d.ringsOf(bf)[0]);
      const [ccx, ccz] = osm3d.polygonCentroid(ring);
      const ce = ccx + osm3d.ORIGIN[0], cn = osm3d.ORIGIN[1] - ccz;
      const dgmC = dgmS(ce, cn), domC = domS(ce, cn);
      if (!(domC - dgmC > 5)) fail0.push(`building centroid should be roof-high in the DOM: dom ${domC} vs dgm ${dgmC}`);
      const aPass = assign(ce, cn, wf.properties, null, null, 'line');
      const aPlain = assign(ce, cn, { highway: wf.properties.highway }, null, null, 'line');
      if (aPass.onBridge || Math.abs(aPass.height - dgmC) > 0.5) fail0.push(`building_passage must sit at ground level inside the building: ${aPass.height} vs dgm ${dgmC}`);
      if (!(aPlain.height > dgmC + 3)) fail0.push(`same node without the passage rule would render at roof level: ${aPlain.height} vs dgm ${dgmC}`);
      const cuts = osm3d.passageCutouts(passageWays, ring);
      if (cuts.length !== 1) fail0.push(`expected 1 passage cutout in building 118432715, got ${cuts.length}`);
      else {
        const c = cuts[0];
        if (Math.abs(c.halfW - 3) > 1e-6) fail0.push(`living_street passage half-width should be 3 m (width 6), got ${c.halfW}`);
        if (Math.abs(c.dz) < 0.9) fail0.push(`cutout direction must follow the way tangent (mostly along z here): dx=${c.dx} dz=${c.dz}`);
        const base = dgmC, roof = domC;
        const geos = osm3d.buildBuildingGeometry(ring, roof, base,
          cuts.map((cc) => ({ ...cc, top: Math.min(base + osm3d.passageHeightM(cc.props), roof) })));
        if (geos.length !== 3) fail0.push(`building with a cutout must return top+walls+ceiling geos, got ${geos.length}`);
        else {
          const ceilY = geos[2].getAttribute('position').getY(0);
          if (Math.abs(ceilY - (base + 3.5)) > 1e-3) fail0.push(`passage ceiling must be at base+3.5 m (default height), got ${ceilY} vs ${base + 3.5}`);
          // the roof still covers the full footprint (the cutout only removes walls below the passage top)
          const pos = geos[0].getAttribute('position'), idx = geos[0].getIndex();
          let area = 0;
          for (let i = 0; i < idx.count; i += 3) {
            const ax = pos.getX(idx.getX(i)), az = pos.getZ(idx.getX(i));
            const bx = pos.getX(idx.getX(i + 1)), bz = pos.getZ(idx.getX(i + 1));
            const cx2 = pos.getX(idx.getX(i + 2)), cz2 = pos.getZ(idx.getX(i + 2));
            area += Math.abs((bx - ax) * (cz2 - az) - (cx2 - ax) * (bz - az)) / 2;
          }
          let polyArea = 0;
          for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) polyArea += ring[j][0] * ring[i][1] - ring[i][0] * ring[j][1];
          polyArea = Math.abs(polyArea) / 2;
          if (Math.abs(area - polyArea) / polyArea > 0.02) fail0.push(`roof area ${area.toFixed(1)} != footprint ${polyArea.toFixed(1)} (cutout must not remove the roof)`);
          const wp = geos[1].getAttribute('position');
          let wMin = Infinity, wMax = -Infinity, atTop = 0;
          for (let i = 0; i < wp.count; i++) {
            const y = wp.getY(i);
            if (y < wMin) wMin = y;
            if (y > wMax) wMax = y;
            if (Math.abs(y - (base + 3.5)) < 1e-3) atTop++;
          }
          if (Math.abs(wMin - base) > 1e-3 || Math.abs(wMax - roof) > 1e-3) fail0.push(`walls must span base..roof overall (${wMin}..${wMax} vs ${base}..${roof})`);
          if (atTop < 4) fail0.push(`no wall vertices at the passage top (${base + 3.5}) - cut edges not detected`);
        }
        // ground layer: corridor cell cleared in the building mask and domf overwritten to the DGM
        const ccol = Math.floor((c.cx + osm3d.ORIGIN[0] - domH.origin_x) / domH.cellsize - 0.5);
        const crow = Math.floor((osm3d.ORIGIN[1] - c.cz - domH.origin_y) / domH.cellsize - 0.5);
        const ci = crow * domH.ncols + ccol;
        if (bmask[ci] !== 0) fail0.push('ground mask not cleared inside the passage corridor');
        if (Math.abs(domfGroundVals[ci] - dgmS(c.cx + osm3d.ORIGIN[0], osm3d.ORIGIN[1] - c.cz)) > 0.5) fail0.push('domf ground grid not overwritten to the DGM inside the passage corridor');
        const gy = groundYAt(c.cx + osm3d.ORIGIN[0], osm3d.ORIGIN[1] - c.cz);
        const gd = dgmS(c.cx + osm3d.ORIGIN[0], osm3d.ORIGIN[1] - c.cz);
        if (!(gy > gd - 2.0 && gy < gd + 0.5)) fail0.push(`ground layer inside the passage must be at ground level, got ${gy} vs dgm ${gd}`);
      }
    }
    // the rendered passage line sits at ground level, not on the roof
    const wbox = boxes.find(b => b.id === 264721657);
    if (!wbox) fail0.push('way/264721657 not rendered as a line');
    else {
      const wpts = osm3d.projectRing(wf.geometry.coordinates);
      let dmin = Infinity;
      for (const [x, z] of wpts) dmin = Math.min(dmin, dgmS(x + osm3d.ORIGIN[0], osm3d.ORIGIN[1] - z));
      if (!(wbox.maxY < dmin + 2.0)) fail0.push(`passage line must render at ground level: maxY ${wbox.maxY} vs dgm ${dmin}`);
    }
  }
  if (!(nCutBuildings > 50)) fail0.push(`too few buildings with passage cutouts: ${nCutBuildings}`);
}
// car driving surface (driveSurfaceHeight): under a bridge at ground level the
// car must stay on the canyon ground (not pop up to the deck); at deck level it
// stays on the deck; through a building-passage corridor it is forced to the
// DGM (the domf on a footprint is the roof); a ramp near the bridge still lifts
{
  const canyonS = makeSampler(harmH, harmVals);
  const dS = (x, z, carY, inPassage, onBuilding = false) => osm3d.driveSurfaceHeight(x, z, carY, {
    bridgePolys, deckMed,
    dgmS, domfS, canyonS,
    domMedianAt: (e, n) => osm3d.domWindowMedian(domS, e, n, 2, maskFn),
    inBridge: osm3d.inBridgeMask(x, z, bridgePolys),
    inPassage, onBuilding,
  });
  // Friedenauer Bruecke (way/396510718) center
  const brf = osm.features.find(f => f.properties.osm_id === 396510718);
  const bring = osm3d.projectRing(osm3d.ringsOf(brf)[0]);
  const [bcx, bcz] = osm3d.polygonCentroid(bring);
  const bE = bcx + osm3d.ORIGIN[0], bN = osm3d.ORIGIN[1] - bcz;
  const bi = bridgePolys.findIndex(p => p.length && osm3d.pointInPoly(bcx, bcz, p));
  const deck = deckMed[bi];
  const canyon = canyonS(bE, bN);
  const under = dS(bcx, bcz, canyon, false);
  if (!(Math.abs(under - canyon) < 1.0 && under < deck - 2.0)) fail0.push(`car under the bridge must stay on the canyon ground, not the deck: ${under} vs canyon ${canyon} deck ${deck}`);
  const onDeck = dS(bcx, bcz, deck, false);
  if (!(Math.abs(onDeck - deck) < 0.5)) fail0.push(`car already at deck level must stay on the deck: ${onDeck} vs deck ${deck}`);
  // passage corridor through building 118432715 (way/264721657): cutout center
  const wf2 = osm.features.find(f => f.properties.osm_id === 264721657);
  const b118 = bld.features.find(f => f.properties.osm_id === 118432715);
  const ring118 = osm3d.projectRing(osm3d.ringsOf(b118)[0]);
  const cuts118 = osm3d.passageCutouts(passageWays, ring118);
  if (cuts118.length !== 1) fail0.push(`expected 1 cutout in building 118432715, got ${cuts118.length}`);
  else {
    const c = cuts118[0];
    const inPass = clearPolys.some(p => osm3d.pointInPoly(c.cx, c.cz, p));
    if (!inPass) fail0.push('cutout center not inside its corridor rect');
    const cE = c.cx + osm3d.ORIGIN[0], cN = osm3d.ORIGIN[1] - c.cz;
    const gd = dgmS(cE, cN);
    const hPass = dS(c.cx, c.cz, gd, true);
    if (!(Math.abs(hPass - gd) < 1.0)) fail0.push(`car through a building passage must stay on the DGM: ${hPass} vs dgm ${gd}`);
    // sanity: on the footprint the domf is roof-high, so without the passage
    // rule the car would be lifted onto the roof
    const [ccx, ccz] = osm3d.polygonCentroid(ring118);
    const ccE = ccx + osm3d.ORIGIN[0], ccN = osm3d.ORIGIN[1] - ccz;
    const hRoof = dS(ccx, ccz, dgmS(ccE, ccN), false);
    if (!(hRoof > dgmS(ccE, ccN) + 5)) fail0.push(`sanity: domf on the building footprint must be roof-high, got ${hRoof} vs dgm ${dgmS(ccE, ccN)}`);
  }
  // a ramp near the bridge (motorway_link way/4463288) still lifts the car
  const rf = osm.features.find(f => f.properties.osm_id === 4463288);
  const rpts = osm3d.projectRing(rf.geometry.coordinates);
  let rBest = null, rBd = -1;
  for (const [x, z] of rpts) {
    const d = osm3d.distToBridgeOutline(x, z, bridgePolys);
    if (d <= osm3d.RAMP_RADIUS && !osm3d.inBridgeMask(x, z, bridgePolys) && d > rBd) {
      rBd = d; rBest = [x, z];
    }
  }
  if (!rBest) fail0.push('no ramp sample point near the bridge found');
  else {
    const [rx, rz] = rBest;
    const re = rx + osm3d.ORIGIN[0], rn = osm3d.ORIGIN[1] - rz;
    const rd = dgmS(re, rn);
    const rh = dS(rx, rz, rd, false);
    if (!(rh > rd + 1.5)) fail0.push(`ramp near the bridge must lift the car onto it: ${rh} vs dgm ${rd}`);
  }
}
if (!(cnnMin > 20 && cnnMax < 120)) fail0.push(`CNN elevation range implausible: ${cnnMin}..${cnnMax}`);
const lamp = objs.features.find(f => {
  if (f.properties.highway !== 'street_lamp') return false;
  const [e, n] = wgs84ToUtm33(f.geometry.coordinates[1], f.geometry.coordinates[0]);
  return e >= domH.origin_x && e < domH.origin_x + domH.ncols * domH.cellsize
      && n >= domH.origin_y && n < domH.origin_y + domH.nrows * domH.cellsize;
});
if (lamp) {
  const [e, n] = wgs84ToUtm33(lamp.geometry.coordinates[1], lamp.geometry.coordinates[0]);
  if (!maskFn(e, n)) fail0.push('street lamp cell not masked');
} else fail0.push('no in-window street lamp in objects');

const bridge = boxes.filter(b => b.cls === 'bridge');
const areaSpans = boxes.filter(b => b.area).map(b => b.span);
const fail = [...fail0];
if (errors.length) fail.push(`build errors: ${errors.join('; ')}`);
const expectedAreas = renderFeatures.filter(f => osm3d.renderable(f.properties)
  && ('area:highway' in f.properties || f.properties['man_made'] === 'bridge'
  || ('railway' in f.properties && f.geometry.type === 'Polygon'))).length;
// tunnels (except building_passage) / private ways exist in the data but must not be rendered
const nTunnel = renderFeatures.filter(f => f.properties.tunnel && f.properties.tunnel !== 'no' && f.properties.tunnel !== 'building_passage').length;
const nPassage = renderFeatures.filter(f => f.properties.tunnel === 'building_passage').length;
const nPrivate = renderFeatures.filter(f => f.properties.access === 'private').length;
if (renderFeatures.some(f => osm3d.renderable(f.properties) && ((f.properties.tunnel && f.properties.tunnel !== 'no' && f.properties.tunnel !== 'building_passage') || f.properties.access === 'private'))) fail.push('renderable() must reject tunnels (except building_passage)/private');
if (!nPassage) fail.push('no building_passage ways in the extract');
if (!renderFeatures.some(f => f.properties.tunnel === 'building_passage' && osm3d.renderable(f.properties))) fail.push('building_passage ways must render');
if (!osm3d.renderable({ tunnel: 'building_passage', highway: 'service' })) fail.push('service building_passage must render (passages bypass the service/footway skips)');
if (osm3d.renderable({ tunnel: 'yes' })) fail.push('tunnel=yes must not render');
if (osm3d.renderable({ tunnel: 'building_passage', access: 'private' })) fail.push('private building_passage must not render');
// passage cutout dimensions: way tags in meters when present, else defaults
if (osm3d.passageHeightM({}) !== 3.5) fail.push(`default passage height must be 3.5 m, got ${osm3d.passageHeightM({})}`);
if (osm3d.passageHeightM({ height: '4.2' }) !== 4.2) fail.push('height tag must win for the passage height');
if (osm3d.passageHeightM({ maxheight: '3.3' }) !== 3.8) fail.push('numeric maxheight should give passage height max(3.5, maxheight+0.5)');
if (osm3d.passageWidthM({ highway: 'service' }) !== 4) fail.push('default passage width = the road class width (service 4 m)');
if (osm3d.passageWidthM({ highway: 'living_street', width: '7.5' }) !== 7.5) fail.push('width tag must win for the passage width');
if (!osm3d.renderable({ highway: 'residential' })) fail.push('renderable() must accept normal roads');
// only rail/light_rail/tram render as tracks; no service roads; footway only with footway tag
for (const r of ['rail', 'light_rail', 'tram']) if (!osm3d.renderable({ railway: r })) fail.push(`railway=${r} must render`);
for (const r of ['disused', 'platform_edge', 'subway', 'preserved']) if (osm3d.renderable({ railway: r })) fail.push(`railway=${r} must not render`);
if (osm3d.renderable({ highway: 'service' })) fail.push('highway=service must not render');
if (osm3d.renderable({ highway: 'footway' })) fail.push('highway=footway without footway tag must not render');
if (!osm3d.renderable({ highway: 'footway', footway: 'sidewalk' })) fail.push('highway=footway with footway tag must render');
// building roof fallback: DOM ground-level footprint -> building:levels heuristic
if (osm3d.roofHeightWithFallback(45.2, 45.0, { 'building:levels': '4' }) !== 57.0) fail.push('levels fallback wrong');
if (osm3d.roofHeightWithFallback(52.0, 45.0, { 'building:levels': '4' }) !== 52.0) fail.push('DOM roof must win when >= 3 m above base');
if (osm3d.roofHeightWithFallback(null, 45.0, {}) !== 54.0) fail.push('default 3-level fallback wrong');
// height-limited outbuildings: researched typical heights (~one level), capped
// even for DOM roofs / explicit tags (they are one-level, height-limited structures)
if (osm3d.roofHeightWithFallback(null, 45.0, { building: 'garage' }) !== 48.0) fail.push('garage fallback must be ~3 m');
if (osm3d.roofHeightWithFallback(null, 45.0, { building: 'garages' }) !== 48.0) fail.push('garage-row fallback must be ~3 m');
if (osm3d.roofHeightWithFallback(null, 45.0, { building: 'shed' }) !== 47.5) fail.push('shed fallback must be ~2.5 m');
if (osm3d.roofHeightWithFallback(null, 45.0, { amenity: 'shelter', shelter_type: 'public_transport' }) !== 47.5) fail.push('bus shelter fallback must be ~2.5 m');
if (osm3d.roofHeightWithFallback(null, 45.0, { building: 'yes', amenity: 'shelter' }) !== 47.5) fail.push('shelter detection must work via amenity tag on building=yes');
if (osm3d.roofHeightWithFallback(52.0, 45.0, { amenity: 'shelter', shelter_type: 'public_transport' }) !== 47.5) fail.push('bus shelter DOM roof must be capped at ~2.5 m');
if (osm3d.roofHeightWithFallback(52.0, 45.0, { building: 'garage' }) !== 48.0) fail.push('garage DOM roof must be capped at ~3 m');
if (osm3d.roofHeightWithFallback(null, 45.0, { building: 'garage', height: '4.5' }) !== 48.0) fail.push('garage height tag must be capped at ~3 m');
if (osm3d.roofHeightWithFallback(52.0, 45.0, { building: 'apartments' }) !== 52.0) fail.push('normal buildings must not be capped');
// building=roof hovers over the layer below (ground if there are no other features)
if (osm3d.roofHeightWithFallback(null, 45.0, { building: 'roof' }) !== 47.5) fail.push('building=roof fallback must hover ~2.5 m above ground');
if (osm3d.roofHeightWithFallback(52.0, 45.0, { building: 'roof' }) !== 52.0) fail.push('building=roof DOM height must not be capped (may sit on a taller building)');
// amenity=toilets mapped as buildings: one level (~3 m), capped
if (osm3d.roofHeightWithFallback(null, 45.0, { building: 'toilets', amenity: 'toilets' }) !== 48.0) fail.push('toilets fallback must be ~3 m (one level)');
if (osm3d.roofHeightWithFallback(52.0, 45.0, { building: 'yes', amenity: 'toilets' }) !== 48.0) fail.push('toilets DOM roof must be capped at ~3 m');
if (nArea !== expectedAreas) fail.push(`areas ${nArea} != ${expectedAreas} after dedupe`);
if (dropped < 10) fail.push(`dedupe dropped only ${dropped} coincident area polygons`);
if (renderFeatures.some(f => f.properties.osm_id === 1115383773)) fail.push('known duplicate area 1115383773 not deduped');
if (nLine < 1000) fail.push(`too few lines rendered: ${nLine}`);
if (nRail < 5) fail.push(`train tracks (railway=*) not rendered: ${nRail}`);
const expBridge = renderFeatures.filter((f) => f.properties['man_made'] === 'bridge').length;
if (nBridge !== expBridge) fail.push(`bridge features ${nBridge} != ${expBridge}`);
const decks = bridge.filter(b => !b.wall);
const walls = bridge.filter(b => b.wall);
if (bridge.length !== 2 * nBridge || decks.length !== nBridge || walls.length !== nBridge) fail.push(`bridge meshes wrong: decks ${decks.length} walls ${walls.length} features ${nBridge}`);
const wx0 = domH.origin_x - osm3d.ORIGIN[0], wx1 = domH.origin_x + domH.ncols - osm3d.ORIGIN[0];
const wz0 = osm3d.ORIGIN[1] - (domH.origin_y + domH.nrows), wz1 = osm3d.ORIGIN[1] - domH.origin_y;
for (const w of walls) {
  const f = osm.features.find(x => x.properties.osm_id === w.id);
  const rings = osm3d.ringsOf(f);
  if (!rings.length) continue;
  const ring = osm3d.projectRing(rings[0]);
  const xs = ring.map(p => p[0]), zs = ring.map(p => p[1]);
  if (Math.max(...xs) < wx0 || Math.min(...xs) > wx1 || Math.max(...zs) < wz0 || Math.min(...zs) > wz1) continue;
  const c0 = Math.max(0, Math.floor((Math.min(...xs) + osm3d.ORIGIN[0] - domH.origin_x) / domH.cellsize - 0.5));
  const c1 = Math.min(domH.ncols - 1, Math.ceil((Math.max(...xs) + osm3d.ORIGIN[0] - domH.origin_x) / domH.cellsize - 0.5));
  const r0 = Math.max(0, Math.floor((osm3d.ORIGIN[1] - Math.max(...zs) - domH.origin_y) / domH.cellsize - 0.5));
  const r1 = Math.min(domH.nrows - 1, Math.ceil((osm3d.ORIGIN[1] - Math.min(...zs) - domH.origin_y) / domH.cellsize - 0.5));
  let floor = Infinity;
  for (let row = r0; row <= r1; row++) {
    for (let col = c0; col <= c1; col++) {
      const e = domH.origin_x + col + 0.5, n = domH.origin_y + row + 0.5;
      if (osm3d.pointInPoly(e - osm3d.ORIGIN[0], osm3d.ORIGIN[1] - n, ring)) {
        floor = Math.min(floor, dgmS(e, n));
      }
    }
  }
  if (floor !== Infinity && w.minY < floor - 0.01) fail.push(`bridge wall goes below the cutting floor under the deck (wall minY ${w.minY} vs floor ${floor.toFixed(1)}) -> blocks motorway`);
  if (floor !== Infinity) bridge.find(b => b.id === w.id && !b.wall).floor = floor;
} for (const d of decks) {
  if (d.maxY <= 30) fail.push(`bridge deck implausibly low: maxY ${d.maxY}`);
  if (d.id === 396510718 && d.maxY <= 45) fail.push(`Friedenauer Bruecke deck too low: maxY ${d.maxY}`);
  const w = walls.find(x => x.id === d.id);
  if (!w || Math.abs(w.maxY - d.maxY) > 0.01) {
    fail.push(`bridge wall must start at the deck: ${JSON.stringify(w)} vs deck maxY ${d.maxY}`);
  }
  // for high decks the wall must drop ~WALL_DROP from the deck (not to the ground);
  // low bridges (deck close to the cutting floor) drop only down to the local DGM
  if (w && d.maxY - d.floor > 4 && w.minY > d.maxY - 1.5) {
    fail.push(`bridge wall must drop ~2 m from a high deck, not stop early: ${JSON.stringify(w)}`);
  }
}

if (Math.max(...areaSpans) < 50) fail.push(`area polygons not projected (max span ${Math.max(...areaSpans)} m)`);
const motorwayAreas = boxes.filter(b => b.area && b.cls === 'motorway');
if (!motorwayAreas.length) fail.push('no motorway area polygons');
// elevated areas keep their DOM elevation anywhere (viaduct way/1281699603),
// except under a bridge: the area must render visibly above the local DGM
const viaduct = boxes.find(b => b.id === 1281699603 && b.area);
if (!viaduct) fail.push('viaduct area way/1281699603 not rendered');
else {
  const vf = osm.features.find(f => f.properties.osm_id === 1281699603);
  const ring = osm3d.projectRing(osm3d.ringsOf(vf)[0]);
  const [cx, cz] = osm3d.polygonCentroid(ring);
  const base = dgmS(cx + osm3d.ORIGIN[0], osm3d.ORIGIN[1] - cz);
  if (!(viaduct.maxY - base >= 1.0)) fail.push(`viaduct area way/1281699603 not lifted from the DOM: maxY ${viaduct.maxY} vs base ${base.toFixed(2)}`);
}

// car: mesh + arcade sim (drive mode) smoke checks
{
  const mesh = car.buildCarMesh();
  if (!mesh.userData.wheels || mesh.userData.wheels.length !== 4) fail.push('car mesh must have 4 wheels');
  if (!mesh.userData.wheels.some(w => w.steer)) fail.push('car mesh must have steerable front wheels');
  const hFlat = () => 45.0;
  const sim = new car.CarSim();
  sim.reset(0, 0, 0);
  for (let i = 0; i < 200; i++) sim.update(1 / 60, { throttle: 1, steer: 0, handbrake: false }, hFlat, null);
  if (!(sim.speed > 20)) fail.push(`car should accelerate to >20 m/s, got ${sim.speed.toFixed(1)}`);
  if (!(sim.z > 20 && Math.abs(sim.x) < 1e-6)) fail.push(`heading 0 must drive along +z, got x=${sim.x.toFixed(2)} z=${sim.z.toFixed(2)}`);
  if (Math.abs(sim.y - 45) > 1e-9) fail.push(`car y must follow the driving surface, y=${sim.y}`);
  const sim2 = new car.CarSim();
  sim2.reset(0, 0, 0);
  for (let i = 0; i < 120; i++) sim2.update(1 / 60, { throttle: 1, steer: 0, handbrake: false }, hFlat, null);
  const h0 = sim2.heading;
  for (let i = 0; i < 60; i++) sim2.update(1 / 60, { throttle: 0.5, steer: 1, handbrake: false }, hFlat, null);
  if (!(sim2.heading > h0 + 0.05)) fail.push(`steer +1 must turn the car (${h0.toFixed(2)} -> ${sim2.heading.toFixed(2)})`);
  const sim3 = new car.CarSim();
  sim3.reset(0, 0, 0);
  const bnds = { minX: -50, maxX: 50, minZ: -50, maxZ: 50, margin: 4 };
  for (let i = 0; i < 600; i++) sim3.update(1 / 60, { throttle: 1, steer: 0, handbrake: false }, hFlat, bnds);
  if (!(sim3.z <= 46 + 1e-9 && sim3.z > 40)) fail.push(`car must clamp at the world bounds, z=${sim3.z.toFixed(2)}`);
  const hSlope = (x, z) => 45 + z * 0.1;
  const sim4 = new car.CarSim();
  sim4.reset(0, 0, 0);
  sim4.update(1 / 60, { throttle: 0, steer: 0, handbrake: false }, hSlope, null);
  if (!(sim4.pitch < -0.05)) fail.push(`nose-up on a rising slope must pitch the car (pitch ${sim4.pitch.toFixed(3)})`);
  const deck = 53.4, ground = 45.5;
  const hPlat = (x, z) => (Math.abs(x) < 30 && z > -30 && z < 30) ? deck : ground;
  const sim5 = new car.CarSim();
  sim5.reset(0, 0, 0);
  sim5.update(1 / 60, { throttle: 0, steer: 0, handbrake: false }, hPlat, null);
  if (Math.abs(sim5.y - deck) > 1e-9) fail.push(`on a bridge deck the car must sit at deck height, y=${sim5.y}`);
  const sim6 = new car.CarSim();
  sim6.reset(0, 0, 0);
  for (let i = 0; i < 120; i++) sim6.update(1 / 60, { throttle: 1, steer: 0, handbrake: false }, hFlat, null);
  const vNoHb = sim6.speed;
  const sim7 = new car.CarSim();
  sim7.reset(0, 0, 0);
  for (let i = 0; i < 120; i++) sim7.update(1 / 60, { throttle: 1, steer: 0, handbrake: false }, hFlat, null);
  for (let i = 0; i < 60; i++) sim7.update(1 / 60, { throttle: 0, steer: 1, handbrake: true }, hFlat, null);
  if (!(sim7.heading > 0.3)) fail.push(`handbrake must allow a drift turn (heading ${sim7.heading.toFixed(2)})`);
  const sim8 = new car.CarSim();
  sim8.reset(0, 0, 0);
  for (let i = 0; i < 120; i++) sim8.update(1 / 60, { throttle: 1, steer: 0, handbrake: false }, hFlat, null);
  for (let i = 0; i < 180; i++) sim8.update(1 / 60, { throttle: -1, steer: 0, handbrake: false }, hFlat, null);
  if (!(sim8.speed < 0)) fail.push(`brake+reverse must end up driving backwards, speed ${sim8.speed.toFixed(1)}`);
  if (!(vNoHb > 20)) fail.push('sanity: car reached speed');
}

console.log(JSON.stringify({ areas: nArea, lines: nLine, railLines: nRail, bridgeFeatures: nBridge, deduped: dropped, errors: errors.length, tunnelsSkipped: nTunnel, passages: nPassage, passageCutBuildings: nCutBuildings, privateSkipped: nPrivate,
  bridge, motorwayAreas: motorwayAreas.length, maxAreaSpan: Math.max(...areaSpans) }, null, 1));
if (fail.length) {
  console.error('SMOKE FAIL:', fail.join(' | '));
  process.exit(1);
}
console.log('SMOKE OK');
