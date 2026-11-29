import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { loadGrid, loadJson, loadU8, makeSampler, makeLut } from './grid.js';
import { buildCarMesh, CarSim } from './car.js';
import {
  ORIGIN, projectRing, buildBridgePolys, deckMedians, makeHeightAssigner, areaInsetDomMedian,
  buildFeatureHeightGrid,
  buildPolygonGeometry, buildLineGeometry, buildDomMask, maskAt, dedupeAreas, domWindowMedian,
  buildGroundMesh, buildBuildingGeometry, rasterizePolysMask, groundHeightGrid, GROUND_OFFSET,
  polygonCentroid, ringsOf, renderable, roofHeightWithFallback, inBridgeMask, ringBoundaryMinGridHeight,
  pointInPoly, distToBridgeOutline, RAMP_RADIUS,
  passageCutouts, cutoutRect, passageHeightM, driveSurfaceHeight,
} from './osm3d.js';

const splashEl = document.getElementById('splash');
const splashMsgEl = document.getElementById('splashMsg');
const tick = () => new Promise((r) => setTimeout(r, 30)); // let the splash paint between phases
function setSplash(msg) { if (splashMsgEl) splashMsgEl.textContent = msg; }
function hideSplash() { if (splashEl) splashEl.classList.add('hidden'); }
const readoutEl = document.getElementById('readout');

const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setSize(window.innerWidth, window.innerHeight);
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
document.getElementById('app').appendChild(renderer.domElement);

const scene = new THREE.Scene();
scene.background = new THREE.Color(0xdfe4ea);
const camera = new THREE.PerspectiveCamera(55, window.innerWidth / window.innerHeight, 0.1, 9000);
camera.position.set(-260, 220, -320);

const controls = new OrbitControls(camera, renderer.domElement);
controls.target.set(0, 50, 0);
controls.enableDamping = true;
controls.mouseButtons = { LEFT: THREE.MOUSE.PAN, MIDDLE: THREE.MOUSE.DOLLY, RIGHT: THREE.MOUSE.ROTATE };
controls.screenSpacePanning = false;
controls.zoomToCursor = true;
controls.addEventListener('change', scheduleVisibility);

scene.add(new THREE.HemisphereLight(0xffffff, 0x334455, 1.0));
const sun = new THREE.DirectionalLight(0xffffff, 1.6);
sun.position.set(-300, 500, 200);
scene.add(sun);

window.addEventListener('resize', () => {
  camera.aspect = window.innerWidth / window.innerHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(window.innerWidth, window.innerHeight);
});

const state = { terrain: 'none', heightColors: true, showLines: true, showAreas: true, showGround: true };

let grids = {};
let samplers = {};
let luts = {};
let osm = null;
let bridgePolys = [];
let deckMed = [];
let assign = null;
let terrainMesh = null;
let groundMesh = null;
let osmGroup = new THREE.Group();
let maskFn = null;
let renderFeatures = null;
let assignOptsFn = null;
let passagePolys = []; // building-passage corridor rects (scene coords)
let buildingMask = null; // Uint8 ground-cutout mask over the region grid

// drive mode: a small arcade car (GTA/Midtown-Madness style) explored from a
// chase camera; mouse OrbitControls stay the default and take over again on exit
const carSim = new CarSim();
let carMesh = null;
let carMode = false;
let chaseDist = 9;
let driveBounds = null;
const keys = new Set();
const helpEl = document.getElementById('help');

function updateHelp() {
  if (!helpEl) return;
  helpEl.textContent = carMode
    ? 'Drive: W/S or \u2191/\u2193 throttle & brake \u00b7 A/D or \u2190/\u2192 steer \u00b7 Space handbrake \u00b7 wheel camera distance \u00b7 C or Esc mouse controls'
    : 'Controls: left-drag pan \u00b7 right-drag rotate around cursor \u00b7 wheel zoom at cursor \u00b7 C drive the car';
}

// driving surface height at scene coords (x, z) for the arcade car, via the
// shared rule driveSurfaceHeight in src/osm3d.js: deck on a bridge only while
// the car is already at deck level (otherwise it drives UNDER the bridge on the
// canyon-filled DGM), plain DGM through building-passage corridors (the domf
// there would be the roof), filtered DOM elsewhere, ramps near bridges
function driveHeightAt(x, z) {
  const e = x + ORIGIN[0];
  const n = ORIGIN[1] - z;
  return driveSurfaceHeight(x, z, carSim.y, {
    bridgePolys, deckMed,
    dgmS: samplers.dgm, domfS: samplers.domf, canyonS: samplers.dgmCanyon,
    domMedianAt: (ee, nn) => domWindowMedian(samplers.dom, ee, nn, 2, maskFn),
    inBridge: inBridgeMask(x, z, bridgePolys),
    inPassage: passagePolys.some((p) => pointInPoly(x, z, p)),
    onBuilding: !!(buildingMask && maskAt(buildingMask, grids.dom.header, e, n)),
  });
}

function setCarMode(on) {
  if (on === carMode) return;
  carMode = on;
  const cb = document.getElementById('driveMode');
  if (cb) cb.checked = on;
  controls.enabled = !on;
  if (on) {
    const t = controls.target;
    const dx = t.x - camera.position.x;
    const dz = t.z - camera.position.z;
    const heading = Math.hypot(dx, dz) > 1 ? Math.atan2(dx, dz) : 0;
    carSim.reset(t.x, t.z, heading);
    if (!carMesh) {
      carMesh = buildCarMesh();
      scene.add(carMesh);
    }
    carMesh.visible = true;
  } else {
    if (carMesh) carMesh.visible = false;
    controls.target.set(carSim.x, carSim.y, carSim.z);
    scheduleVisibility();
  }
  updateHelp();
}

function carInput() {
  const throttle = (keys.has('KeyW') || keys.has('ArrowUp') ? 1 : 0)
    - (keys.has('KeyS') || keys.has('ArrowDown') ? 1 : 0);
  const steer = (keys.has('KeyA') || keys.has('ArrowLeft') ? 1 : 0)
    - (keys.has('KeyD') || keys.has('ArrowRight') ? 1 : 0);
  return { throttle, steer, handbrake: keys.has('Space') };
}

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

// frustum culling: only render what is potentially visible. A uniform-grid
// spatial index (mesh bounding spheres bucketed into 250 m cells) limits the
// per-update frustum tests to the meshes in the frustum's 2D footprint;
// re-evaluated throttled on camera moves
const VIS_CELL = 250; // m
const frustum = new THREE.Frustum();
const projView = new THREE.Matrix4();
const unproj = new THREE.Vector3();
let visIndex = null; // Map "cx:cz" -> mesh[]
let visTimer = null;
function buildVisIndex() {
  visIndex = new Map();
  for (const m of osmGroup.children) {
    if (!m.geometry.boundingSphere) m.geometry.computeBoundingSphere();
    const bs = m.geometry.boundingSphere;
    const x0 = Math.floor((bs.center.x - bs.radius) / VIS_CELL);
    const x1 = Math.floor((bs.center.x + bs.radius) / VIS_CELL);
    const z0 = Math.floor((bs.center.z - bs.radius) / VIS_CELL);
    const z1 = Math.floor((bs.center.z + bs.radius) / VIS_CELL);
    for (let cx = x0; cx <= x1; cx++) {
      for (let cz = z0; cz <= z1; cz++) {
        const k = cx + ':' + cz;
        let arr = visIndex.get(k);
        if (!arr) visIndex.set(k, arr = []);
        arr.push(m);
      }
    }
  }
}
function updateVisibility() {
  if (!visIndex) buildVisIndex();
  camera.updateMatrixWorld();
  projView.multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse);
  frustum.setFromProjectionMatrix(projView);
  // conservative x/z footprint of the frustum (its 8 NDC corners unprojected)
  let minX = Infinity, maxX = -Infinity, minZ = Infinity, maxZ = -Infinity;
  for (const nx of [-1, 1]) for (const ny of [-1, 1]) for (const nz of [-1, 1]) {
    unproj.set(nx, ny, nz).unproject(camera);
    if (unproj.x < minX) minX = unproj.x;
    if (unproj.x > maxX) maxX = unproj.x;
    if (unproj.z < minZ) minZ = unproj.z;
    if (unproj.z > maxZ) maxZ = unproj.z;
  }
  const cx0 = Math.floor(minX / VIS_CELL), cx1 = Math.floor(maxX / VIS_CELL);
  const cz0 = Math.floor(minZ / VIS_CELL), cz1 = Math.floor(maxZ / VIS_CELL);
  const candidates = new Set();
  for (let cx = cx0; cx <= cx1; cx++) {
    for (let cz = cz0; cz <= cz1; cz++) {
      const arr = visIndex.get(cx + ':' + cz);
      if (arr) for (const m of arr) candidates.add(m);
    }
  }
  for (const m of osmGroup.children) m.visible = false;
  for (const m of candidates) m.visible = frustum.intersectsSphere(m.geometry.boundingSphere);
}
function scheduleVisibility() {
  // throttle (not debounce): while the camera keeps moving, re-cull at most
  // every 120 ms instead of only after movement stops
  if (visTimer) return;
  visTimer = setTimeout(() => { visTimer = null; updateVisibility(); }, 120);
}

const CLASS_COLORS = {
  bridge: [0.75, 0.75, 0.78],
  motorway: [0.25, 0.25, 0.3],
  motorway_link: [0.3, 0.3, 0.36],
  secondary: [0.45, 0.45, 0.5],
  tertiary: [0.5, 0.5, 0.55],
  residential: [0.55, 0.55, 0.6],
  footway: [0.7, 0.65, 0.5],
  cycleway: [0.4, 0.6, 0.7],
  railway: [0.32, 0.24, 0.18],   // train tracks: dark brownish ballast
  default: [0.6, 0.6, 0.65],
};

function makeAsphaltTexture() {
  const c = document.createElement('canvas');
  c.width = c.height = 256;
  const ctx = c.getContext('2d');
  ctx.fillStyle = '#84878d';
  ctx.fillRect(0, 0, 256, 256);
  for (let i = 0; i < 500; i++) {
    const g = 70 + Math.floor(Math.random() * 120);
    ctx.fillStyle = `rgba(${g},${g},${g + 8},0.55)`;
    ctx.beginPath();
    ctx.arc(Math.random() * 256, Math.random() * 256, 3 + Math.random() * 12, 0, 7);
    ctx.fill();
  }
  for (let i = 0; i < 16000; i++) {
    const g = 90 + Math.floor(Math.random() * 130);
    ctx.fillStyle = `rgb(${g},${g},${g})`;
    ctx.fillRect(Math.floor(Math.random() * 256), Math.floor(Math.random() * 256), 1, 1);
  }
  const tex = new THREE.CanvasTexture(c);
  tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = renderer.capabilities.getMaxAnisotropy();
  return tex;
}

const asphaltTexture = makeAsphaltTexture();

function classColor(props) {
  if (props['man_made'] === 'bridge') return CLASS_COLORS.bridge;
  if (props.railway) return CLASS_COLORS.railway;
  return CLASS_COLORS[props.highway] ?? CLASS_COLORS.default;
}

function colorFor(props) {
  const base = classColor(props);
  return () => base;
} 

function buildTerrain(name) {
  const grid = grids[name];
  const h = grid.header;
  const vals = grid.values;
  const nc = h.ncols;
  const nr = h.nrows;
  const cs = h.cellsize;
  const step = nc * nr > 1000000 ? 2 : 1; // coarser mesh over the big region grid
  const snc = Math.ceil(nc / step);
  const snr = Math.ceil(nr / step);
  const positions = new Float32Array(snc * snr * 3);
  const colors = new Float32Array(snc * snr * 3);
  const index = [];
  const lut = state.heightColors ? luts[name] : null;
  for (let row = 0, sr = 0; row < nr; row += step, sr++) {
    for (let col = 0, sc = 0; col < nc; col += step, sc++) {
      const i = row * nc + col;
      const si = sr * snc + sc;
      const e = h.origin_x + (col + 0.5) * cs;
      const n = h.origin_y + (row + 0.5) * cs;
      const v = vals[i];
      positions[si * 3] = e - ORIGIN[0];
      positions[si * 3 + 1] = v === h.nodata ? 0 : v;
      positions[si * 3 + 2] = ORIGIN[1] - n;
      let c = [0.35, 0.38, 0.42];
      if (lut) {
        const cc = lut(v === h.nodata ? 0 : v);
        c = [cc[0] / 255, cc[1] / 255, cc[2] / 255];
      }
      colors[si * 3] = c[0];
      colors[si * 3 + 1] = c[1];
      colors[si * 3 + 2] = c[2];
    }
  }
  for (let sr = 0; sr < snr - 1; sr++) {
    for (let sc = 0; sc < snc - 1; sc++) {
      const a = sr * snc + sc;
      index.push(a, a + 1, a + snc, a + 1, a + snc + 1, a + snc);
    }
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  geo.setAttribute('color', new THREE.BufferAttribute(colors, 3));
  geo.setIndex(index);
  geo.computeVertexNormals();
  return new THREE.Mesh(geo, new THREE.MeshLambertMaterial({
    vertexColors: true,
    polygonOffset: true,
    polygonOffsetFactor: 2,
    polygonOffsetUnits: 2,
  }));
}

function refreshTerrain() {
  if (terrainMesh) {
    scene.remove(terrainMesh);
    terrainMesh.geometry.dispose();
    terrainMesh.material.dispose();
    terrainMesh = null;
  }
  if (groundMesh) groundMesh.visible = state.showGround && state.terrain === 'none';
  if (state.terrain === 'none') return;
  terrainMesh = buildTerrain(state.terrain);
  scene.add(terrainMesh);
}

let rebuilding = false;
let rebuildAgain = false;
async function rebuildOsm() {
  if (rebuilding) { rebuildAgain = true; return; }
  rebuilding = true;
  scene.remove(osmGroup);
  for (const m of osmGroup.children) m.geometry.dispose(); // free GPU buffers of the previous build
  osmGroup = new THREE.Group();
  const mat = new THREE.MeshBasicMaterial({ vertexColors: true, side: THREE.DoubleSide, map: asphaltTexture });
  for (let fi = 0; fi < renderFeatures.length; fi++) {
    const f = renderFeatures[fi];
    if (fi % 400 === 0) {
      setSplash(`building OSM geometry… ${fi}/${renderFeatures.length} features`);
      await tick();
    }
    const p = f.properties;
    if (!renderable(p)) continue; // no tunnels except building_passage, no private ways
    const isArea = 'area:highway' in p || p['man_made'] === 'bridge' || ('railway' in p && f.geometry.type === 'Polygon');
    const isLine = ('highway' in p || 'railway' in p) && f.geometry.type === 'LineString';
    if (isArea && !state.showAreas) continue;
    if (isLine && !state.showLines) continue;
    if (!isArea && !isLine) continue;
    try {
      const opts = assignOptsFn();
      opts.colorFor = colorFor(p);
      const geos = isArea ? buildPolygonGeometry(f, assign, opts) : buildLineGeometry(f, assign, opts);
      if (!geos) continue;
      for (const g of geos) {
        const m = new THREE.Mesh(g, mat);
        m.renderOrder = p['man_made'] === 'bridge' ? 10 : isArea ? 5 : 6;
        osmGroup.add(m);
      }
    } catch (e) {
    }
  }
  scene.add(osmGroup);
  buildVisIndex();
  updateVisibility();
  rebuilding = false;
  if (rebuildAgain) { rebuildAgain = false; rebuildOsm(); }
}

const raycaster = new THREE.Raycaster();
const pointer = new THREE.Vector2();
renderer.domElement.addEventListener('pointermove', (ev) => {
  if (!terrainMesh || carMode) return;
  pointer.x = (ev.clientX / window.innerWidth) * 2 - 1;
  pointer.y = -(ev.clientY / window.innerHeight) * 2 + 1;
  raycaster.setFromCamera(pointer, camera);
  const hit = raycaster.intersectObject(terrainMesh)[0];
  if (!hit) {
    readoutEl.textContent = '';
    return;
  }
  const e = hit.point.x + ORIGIN[0];
  const n = ORIGIN[1] - hit.point.z;
  const dgm = samplers.dgm(e, n);
  const dom = samplers.dom(e, n);
  readoutEl.textContent = `E ${e.toFixed(1)} N ${n.toFixed(1)} | DGM ${dgm.toFixed(2)} m | DOM ${dom.toFixed(2)} m | Δ ${(dom - dgm).toFixed(2)} m`;
});
renderer.domElement.addEventListener('contextmenu', (ev) => ev.preventDefault());
renderer.domElement.addEventListener('pointerdown', (ev) => {
  if (carMode) return;
  if (ev.button !== 2) return;
  pointer.x = (ev.clientX / window.innerWidth) * 2 - 1;
  pointer.y = -(ev.clientY / window.innerHeight) * 2 + 1;
  raycaster.setFromCamera(pointer, camera);
  const hit = raycaster.intersectObjects([terrainMesh, groundMesh, osmGroup].filter(Boolean), true)[0];
  if (hit) {
    controls.target.copy(hit.point);
    return;
  }
  const p = raycaster.ray.intersectPlane(new THREE.Plane(new THREE.Vector3(0, 1, 0), -controls.target.y), new THREE.Vector3());
  if (p) controls.target.copy(p);
});

function wireUi() {
  // null-safe: a stale cached index.html must not break loading (missing
  // elements are simply skipped, keyboard shortcuts still work)
  document.querySelectorAll('input[name="terrain"]').forEach((r) => {
    r.addEventListener('change', () => {
      state.terrain = r.value;
      refreshTerrain(); // OSM geometry does not depend on the terrain view
    });
  });
  const onChange = (id, fn) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener('change', fn);
  };
  onChange('heightColors', (ev) => {
    state.heightColors = ev.target.checked;
    refreshTerrain();
  });
  onChange('showLines', (ev) => {
    state.showLines = ev.target.checked;
    rebuildOsm();
  });
  onChange('showAreas', (ev) => {
    state.showAreas = ev.target.checked;
    rebuildOsm();
  });
  onChange('showGround', (ev) => {
    state.showGround = ev.target.checked;
    refreshTerrain();
  });
  onChange('driveMode', (ev) => setCarMode(ev.target.checked));
}

(async () => {
  try {
    wireUi();
    setSplash('downloading data: DGM/DOM 1 m region grids, masks, CNN elevation grid, OSM extract, buildings…');
    await tick();
    const [dgm, dgmCanyon, dom, osmData, objData, bldData, learnedMask, protectedMask, vegMask, cnnHeight, trainTarget, lutDom, lutDgm] = await Promise.all([
      loadGrid('data/dgm_osm_region'),
      loadGrid('data/dgm_canyon_osm_region'),
      loadGrid('data/dom_osm_region'),
      loadJson('data/osm_friedenauer_bruecke.geojson'),
      loadJson('data/osm_objects_friedenauer_bruecke.geojson'),
      loadJson('data/osm_buildings_friedenauer_bruecke.geojson'),
      loadU8('data/dom_object_mask_osm_region'),
      loadU8('data/protected_mask_osm_region'),
      loadU8('data/vegetation_mask_osm_region'),
      loadGrid('data/dom_cnn_height_osm_region'),
      loadGrid('data/dom_train_target_osm_region'),
      loadJson('data/raw/dom_height_lut.json'),
      loadJson('data/raw/dgm_height_lut.json'),
    ]);
    grids = { dgm, dgmCanyon, dom };
    samplers = { dgm: makeSampler(dgm), dgmCanyon: makeSampler(dgmCanyon), dom: makeSampler(dom) };
    luts = { dom: makeLut(lutDom), dgm: makeLut(lutDgm) };
    osm = osmData;
    renderFeatures = dedupeAreas(osm.features);
    setSplash('building the DOM object mask (street lamps, trees, vegetation)…');
    await tick();
    const domMask = buildDomMask(objData, dom, dgm, protectedMask, vegMask);
    maskFn = (e, n) => maskAt(domMask, dom.header, e, n)
      || maskAt(learnedMask.values, learnedMask.header, e, n)
      // catch-all: any spike >= 2 m above the DGM outside protected surfaces is
      // an object (tree/lamp/mast/car) - the filtered DOM is the DGM there
      || (!maskAt(protectedMask.values, protectedMask.header, e, n)
          && samplers.dom(e, n) - samplers.dgm(e, n) >= 2.0);
    // the whole scene uses the region-wide pipeline outputs: masks
    // (protected/vegetation/learned), the CNN filtered-DOM grid and
    // the CNN training-target grid all cover the full OSM region
    // (dgm/dom_osm_region), so the filtered DOM - not the raw DGM - drives
    // elevations everywhere, incl. S Schoeneberg and Innsbrucker Platz
    // bridge polygons in scene coordinates - needed BEFORE the ground-grid
    // overwrite below (the canyon fill must know where the bridges are)
    bridgePolys = buildBridgePolys(osm);
    // buildings rendered as prisms; buildings with building:parts render as one
    // prism per part (each with its own DOM roof height) - the parent footprint
    // is then covered by the part cutouts. Plain buildings get one prism.
    const inGrid = (ring) => {
      const [cx, cz] = polygonCentroid(ring);
      const e = cx + ORIGIN[0], n = ORIGIN[1] - cz;
      return e >= dom.header.origin_x && e < dom.header.origin_x + dom.header.ncols * dom.header.cellsize
        && n >= dom.header.origin_y && n < dom.header.origin_y + dom.header.nrows * dom.header.cellsize;
    };
    const bldFeats = bldData.features
      .map((f) => [f, projectRing(ringsOf(f)[0])])
      .filter(([, ring]) => inGrid(ring));
    const isPart = ([f]) => !!f.properties.building_part;
    const hasParts = ([f]) => !!f.properties.has_parts;
    const isRoofType = (p) => (p.building ?? p['building_part']) === 'roof';
    const renderFeats = bldFeats.filter((bf) => isPart(bf) || !hasParts(bf));
    // the ground cutout covers ALL building footprints - incl. has_parts
    // parents, whose parts need not tile the whole parent - EXCEPT building=roof:
    // those slabs hover over the layer below (ground if there are no other
    // features), so the ground stays under them
    const bldRings = bldFeats.filter(([f]) => !isRoofType(f.properties)).map(([, ring]) => ring);
    // tunnel=building_passage ways pass through buildings at ground level: they
    // render on the ground, and every building they cross gets a cutout starting
    // at ground level, along the way tangent (passageCutouts in src/osm3d.js)
    const passageWays = renderFeatures
      .filter((f) => f.properties.tunnel === 'building_passage' && f.geometry.type === 'LineString' && renderable(f.properties))
      .map((f) => ({ props: f.properties, pts: projectRing(f.geometry.coordinates) }));
    const bldCuts = new Map(); // building feature -> passage cutouts
    const clearPolys = []; // passage corridors: the ground layer stays inside them
    for (const [f, ring] of bldFeats) {
      const cuts = passageCutouts(passageWays, ring);
      if (!cuts.length) continue;
      bldCuts.set(f, cuts);
      for (const c of cuts) clearPolys.push(cutoutRect(c));
    }
    passagePolys = clearPolys; // the car stays on the ground inside these corridors
    // DOM-filtered everywhere at ground level, EXCEPT under bridge footprints:
    // there the canyon-filled (rim-interpolated) DGM is used instead of the deck.
    // The mask is the bridge polygon + BRIDGE_BUFFER (inBridgeMask, the same mask
    // the canyon grid and the under-bridge feature assignment use), so the ground
    // field is masked over the whole bridge area and the boundary values come from
    // outside it - rim cells aligned with the polygon would recreate the deck height
    setSplash('masking bridge footprints in the ground grid with the canyon-filled DGM…');
    await tick();
    const domfGround = { header: dom.header, values: new Float32Array(cnnHeight.values) };
    // building-passage corridors keep the plain DGM in the ground grid (the
    // filtered DOM on a building footprint is the roof, so the passage floor
    // would float at roof height); the bridge overwrite below wins where both apply
    if (clearPolys.length) {
      const pmask = rasterizePolysMask(dom.header, clearPolys);
      const dgmVals = dgm.values;
      for (let i = 0; i < pmask.length; i++) if (pmask[i]) domfGround.values[i] = dgmVals[i];
    }
    for (const poly of bridgePolys) {
      const xs = poly.map((q) => q[0]), zs = poly.map((q) => q[1]);
      const pad = Math.ceil(2.5 / dom.header.cellsize) + 1; // cover the BRIDGE_BUFFER around the polygon
      const c0 = Math.max(0, Math.floor((Math.min(...xs) + ORIGIN[0] - dom.header.origin_x) / dom.header.cellsize - 0.5) - pad);
      const c1 = Math.min(dom.header.ncols - 1, Math.ceil((Math.max(...xs) + ORIGIN[0] - dom.header.origin_x) / dom.header.cellsize - 0.5) + pad);
      const r0 = Math.max(0, Math.floor((ORIGIN[1] - Math.max(...zs) - dom.header.origin_y) / dom.header.cellsize - 0.5) - pad);
      const r1 = Math.min(dom.header.nrows - 1, Math.ceil((ORIGIN[1] - Math.min(...zs) - dom.header.origin_y) / dom.header.cellsize - 0.5) + pad);
      for (let row = r0; row <= r1; row++) {
        const n = dom.header.origin_y + (row + 0.5) * dom.header.cellsize;
        for (let col = c0; col <= c1; col++) {
          const e = dom.header.origin_x + (col + 0.5) * dom.header.cellsize;
          if (inBridgeMask(e - ORIGIN[0], ORIGIN[1] - n, bridgePolys)) {
            domfGround.values[row * dom.header.ncols + col] = dgmCanyon.values[row * dom.header.ncols + col];
          }
        }
      }
    }
    samplers.domf = makeSampler(domfGround);
    // raw CNN filtered-DOM grid (not canyon-overwritten under bridges): used for
    // abutment vertices at deck level inside the bridge mask
    samplers.cnn = makeSampler(cnnHeight);
    grids.domf = domfGround;
    luts.domf = luts.dom;
    grids.domt = trainTarget;
    samplers.domt = makeSampler(grids.domt);
    luts.domt = luts.dom;
    const dh = dom.header;
    driveBounds = {
      minX: dh.origin_x - ORIGIN[0],
      maxX: dh.origin_x + dh.ncols * dh.cellsize - ORIGIN[0],
      minZ: ORIGIN[1] - (dh.origin_y + dh.nrows * dh.cellsize),
      maxZ: ORIGIN[1] - dh.origin_y,
      margin: 4,
    };
    deckMed = deckMedians(samplers.dom, dom, bridgePolys, maskFn);
    assign = makeHeightAssigner(samplers.dgm, samplers.dom, samplers.domf, bridgePolys, deckMed, maskFn, samplers.dgmCanyon, samplers.cnn);
    assignOptsFn = () => ({
      colorFor,
      // area medians skip object cells AND cells under bridge footprints (the
      // DOM there is the deck, not the area's own surface)
      areaMedian: (poly) => areaInsetDomMedian(samplers.dom, grids.dom, poly, 2.0,
        (e, n) => maskFn(e, n) || inBridgeMask(e - ORIGIN[0], ORIGIN[1] - n, bridgePolys)),
      bridgePolys,
      dgmAt: (e, n) => samplers.dgm(e, n),
      domAt: (e, n) => samplers.dom(e, n),
      domGrid: grids.dom,
      maskFn,
      domWindowMedianAt: (e, n) => domWindowMedian(samplers.dom, e, n, 2, maskFn),
    });
    // per-cell minimum rendered feature height: the ground layer is clamped below
    // every feature, so roads/rails in a cutting are never covered by ground.
    // roadGround marks cells of road areas that are neither on nor below a
    // bridge: there the ground keeps the dom-filtered level (a ground-level
    // link like way/344256561 must not look like a ramp)
    setSplash('computing per-feature heights (ground is clamped below every feature)…');
    await tick();
    const roadGround = new Uint8Array(dom.header.ncols * dom.header.nrows);
    const featH = buildFeatureHeightGrid(dom.header, renderFeatures, assign, assignOptsFn(), roadGround);
    // virtual placeholder ground (grass) with building holes (but not inside the
    // building-passage corridors); base = canyon-filled DGM (bridge hole filled
    // along the cut centerline, so no DGM artifacts under the bridge) in min()
    // with the filtered DOM + 3x3 min filter, always >= GROUND_OFFSET below
    // every OSM feature -> no z-fighting
    const bmask = rasterizePolysMask(dom.header, bldRings, clearPolys);
    buildingMask = bmask;
    // the ground height grid is also used for the building bases below, so the
    // walls reach the exact ground surface (incl. where it is clamped below
    // roads/rails in cuttings next to a building) and the ground layer connects
    // to every building
    const groundH = groundHeightGrid(grids.domf, featH, roadGround).gMin;
    setSplash('building the ground layer mesh (adaptive resolution)…');
    await tick();
    groundMesh = new THREE.Mesh(
      buildGroundMesh(grids.domf, bmask, featH, roadGround),  // ground layer from the DOM-filtered grid; grids.domf is canyon-filled under bridges; featH clamps it below every feature; roadGround cells keep the domf level
      new THREE.MeshLambertMaterial({ vertexColors: true, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 }),
    );
    groundMesh.renderOrder = 1;
    scene.add(groundMesh);
    // extruded OSM buildings, roof height from the DOM elevation data on the footprint
    const bldMat = new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide });
    for (const [f, ring] of renderFeats) {
      const [cx, cz] = polygonCentroid(ring);
      const domRoof = areaInsetDomMedian(samplers.dom, dom, ring, 2.0, maskFn)
        ?? domWindowMedian(samplers.dom, cx + ORIGIN[0], ORIGIN[1] - cz, 2, maskFn);
      // walls down to the lowest ground-layer height along the footprint
      // boundary (minus the mesh's GROUND_OFFSET and a small margin), so they
      // always connect to the ground layer - on slopes and next to cuttings the
      // ground at the downhill edge can be meters below the DGM at the centroid
      const base = ringBoundaryMinGridHeight(dom.header, grids.domf.values, groundH, ring) - GROUND_OFFSET - 0.05;
      // DOM roof height, or the building:levels heuristic if the footprint maps
      // to ground level in the DOM (building newer than the DOM capture)
      const roof = roofHeightWithFallback(domRoof, base, f.properties);
      // passage cutouts: from ground level (base) up to the passage height
      // (way height tag, else the default), clamped to the roof
      const cuts = (bldCuts.get(f) || [])
        .map((c) => ({ ...c, top: Math.min(base + passageHeightM(c.props), roof) }));
      // building=roof: hovering slab (no passage cutouts, thin skirt not walls)
      const hover = isRoofType(f.properties);
      for (const g of buildBuildingGeometry(ring, roof, base, hover ? [] : cuts, hover)) {
        const m = new THREE.Mesh(g, bldMat);
        m.renderOrder = 4;
        scene.add(m);
      }
    }
    setSplash('building OSM geometry (areas, roads, rails, bridges, buildings)…');
    await tick();
    refreshTerrain();
    await rebuildOsm();
    hideSplash();
    updateHelp();
    const clock = new THREE.Clock();
    renderer.setAnimationLoop(() => {
      const dt = Math.min(clock.getDelta(), 0.05);
      if (carMode && driveBounds) {
        const input = carInput();
        carSim.update(dt, input, driveHeightAt, driveBounds);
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
        scheduleVisibility();
        if (readoutEl) readoutEl.textContent = `\u{1F697} ${Math.abs(carSim.speed * 3.6).toFixed(0)} km/h | E ${(carSim.x + ORIGIN[0]).toFixed(1)} N ${(ORIGIN[1] - carSim.z).toFixed(1)} | ${carSim.y.toFixed(2)} m`;
      } else {
        controls.update();
      }
      renderer.render(scene, camera);
    });
  } catch (err) {
    setSplash(`failed: ${err.message} (serve the repo root, e.g. python3 -m http.server)`);
  }
})();
