import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { loadGrid, loadJson, loadU8, makeSampler, makeLut } from './grid.js';
import {
  ORIGIN, projectRing, buildBridgePolys, deckMedians, makeHeightAssigner, areaInsetDomMedian,
  buildPolygonGeometry, buildLineGeometry, buildDomMask, maskAt, dedupeAreas, domWindowMedian,
  buildGroundMesh, buildBuildingGeometry, rasterizePolysMask, rasterizePointsMask,
  polygonCentroid, ringsOf, dilateMask,
} from './osm3d.js';

const statusEl = document.getElementById('status');
const readoutEl = document.getElementById('readout');

const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setSize(window.innerWidth, window.innerHeight);
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
document.getElementById('app').appendChild(renderer.domElement);

const scene = new THREE.Scene();
scene.background = new THREE.Color(0xdfe4ea);
const camera = new THREE.PerspectiveCamera(55, window.innerWidth / window.innerHeight, 0.1, 5000);
camera.position.set(-260, 220, -320);

const controls = new OrbitControls(camera, renderer.domElement);
controls.target.set(0, 50, 0);
controls.enableDamping = true;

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
let geomMaskGrid = null;
let learnedMaskGrid = null;
let tophatMaskGrid = null;

const CLASS_COLORS = {
  bridge: [0.75, 0.75, 0.78],
  motorway: [0.25, 0.25, 0.3],
  motorway_link: [0.3, 0.3, 0.36],
  secondary: [0.45, 0.45, 0.5],
  tertiary: [0.5, 0.5, 0.55],
  residential: [0.55, 0.55, 0.6],
  footway: [0.7, 0.65, 0.5],
  cycleway: [0.4, 0.6, 0.7],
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
  const positions = new Float32Array(nc * nr * 3);
  const colors = new Float32Array(nc * nr * 3);
  const index = [];
  const lut = state.heightColors ? luts[name] : null;
  for (let row = 0; row < nr; row++) {
    for (let col = 0; col < nc; col++) {
      const i = row * nc + col;
      const e = h.origin_x + (col + 0.5) * cs;
      const n = h.origin_y + (row + 0.5) * cs;
      const v = vals[i];
      positions[i * 3] = e - ORIGIN[0];
      positions[i * 3 + 1] = v === h.nodata ? 0 : v;
      positions[i * 3 + 2] = ORIGIN[1] - n;
      let c = [0.35, 0.38, 0.42];
      if (lut) {
        const cc = lut(v === h.nodata ? 0 : v);
        c = [cc[0] / 255, cc[1] / 255, cc[2] / 255];
      }
      colors[i * 3] = c[0];
      colors[i * 3 + 1] = c[1];
      colors[i * 3 + 2] = c[2];
    }
  }
  for (let row = 0; row < nr - 1; row++) {
    for (let col = 0; col < nc - 1; col++) {
      const a = row * nc + col;
      index.push(a, a + 1, a + nc, a + 1, a + nc + 1, a + nc);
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

function rebuildOsm() {
  scene.remove(osmGroup);
  osmGroup = new THREE.Group();
  let nAreas = 0;
  let nLines = 0;
  let nBridge = 0;
  const mat = new THREE.MeshBasicMaterial({ vertexColors: true, side: THREE.DoubleSide, map: asphaltTexture });
  let nErrors = 0;
  for (const f of renderFeatures) {
    const p = f.properties;
    const isArea = 'area:highway' in p || p['man_made'] === 'bridge';
    const isLine = 'highway' in p && f.geometry.type === 'LineString';
    if (isArea && !state.showAreas) continue;
    if (isLine && !state.showLines) continue;
    if (!isArea && !isLine) continue;
    try {
      const opts = {
        colorFor: colorFor(p),
        areaMedian: (poly) => areaInsetDomMedian(samplers.dom, grids.dom, poly, 2.0, maskFn),
        bridgePolys,
        dgmAt: (e, n) => samplers.dgm(e, n),
        domWindowMedianAt: (e, n) => domWindowMedian(samplers.dom, e, n, 2, maskFn),
      };
      const geos = isArea ? buildPolygonGeometry(f, assign, opts) : buildLineGeometry(f, assign, opts);
      if (!geos) continue;
      for (const g of geos) {
        const m = new THREE.Mesh(g, mat);
        m.renderOrder = p['man_made'] === 'bridge' ? 10 : isArea ? 5 : 6;
        osmGroup.add(m);
        if (p['man_made'] === 'bridge') nBridge++;
      }
      if (isArea) nAreas++;
      else nLines++;
    } catch (e) {
      nErrors++;
    }
  }
  scene.add(osmGroup);
  const terrainLabel = state.terrain === 'none' ? 'off'
    : state.terrain === 'domf' ? `DOM filtered - CNN elevations (height colors ${state.heightColors ? 'on' : 'off'})`
    : state.terrain === 'domth' ? `DOM top-hat (height colors ${state.heightColors ? 'on' : 'off'})`
    : state.terrain === 'domt' ? `CNN training target - DGM + DOM on protected (height colors ${state.heightColors ? 'on' : 'off'})`
    : `${state.terrain.toUpperCase()} (height colors ${state.heightColors ? 'on' : 'off'})`;
  statusEl.textContent = `terrain ${terrainLabel} | areas ${nAreas} (bridges ${nBridge}) | lines ${nLines}${nErrors ? ` | build errors ${nErrors}` : ''} | deck median DOM ${deckMed.map((m) => (m === null ? 'n/a' : m.toFixed(2) + ' m')).join(', ')}`;
}

const raycaster = new THREE.Raycaster();
const pointer = new THREE.Vector2();
renderer.domElement.addEventListener('pointermove', (ev) => {
  if (!terrainMesh) return;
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

function wireUi() {
  document.querySelectorAll('input[name="terrain"]').forEach((r) => {
    r.addEventListener('change', () => {
      state.terrain = r.value;
      refreshTerrain();
      rebuildOsm();
    });
  });
  document.getElementById('heightColors').addEventListener('change', (ev) => {
    state.heightColors = ev.target.checked;
    refreshTerrain();
    rebuildOsm();
  });
  document.getElementById('showLines').addEventListener('change', (ev) => {
    state.showLines = ev.target.checked;
    rebuildOsm();
  });
  document.getElementById('showAreas').addEventListener('change', (ev) => {
    state.showAreas = ev.target.checked;
    rebuildOsm();
  });
  document.getElementById('showGround').addEventListener('change', (ev) => {
    state.showGround = ev.target.checked;
    refreshTerrain();
  });
}

(async () => {
  try {
    wireUi();
    const [dgm, dom, osmData, objData, bldData, learnedMask, tophatMask, protectedMask, vegMask, cnnHeight, trainTarget, lutDom, lutDgm] = await Promise.all([
      loadGrid('data/dgm_friedenauer_bruecke'),
      loadGrid('data/dom_friedenauer_bruecke'),
      loadJson('data/osm_friedenauer_bruecke.geojson'),
      loadJson('data/osm_objects_friedenauer_bruecke.geojson'),
      loadJson('data/osm_buildings_friedenauer_bruecke.geojson'),
      loadU8('data/dom_object_mask'),
      loadU8('data/dom_tophat_mask'),
      loadU8('data/protected_mask'),
      loadU8('data/vegetation_mask'),
      loadGrid('data/dom_cnn_height'),
      loadGrid('data/dom_train_target'),
      loadJson('data/raw/dom_height_lut.json'),
      loadJson('data/raw/dgm_height_lut.json'),
    ]);
    grids = { dgm, dom };
    samplers = { dgm: makeSampler(dgm), dom: makeSampler(dom) };
    luts = { dom: makeLut(lutDom), dgm: makeLut(lutDgm) };
    osm = osmData;
    renderFeatures = dedupeAreas(osm.features);
    const domMask = buildDomMask(objData, dom, dgm, protectedMask, vegMask);
    geomMaskGrid = { header: dom.header, values: domMask };
    learnedMaskGrid = learnedMask;
    tophatMaskGrid = tophatMask;
    maskFn = (e, n) => maskAt(domMask, dom.header, e, n)
      || maskAt(learnedMask.values, learnedMask.header, e, n)
      || maskAt(tophatMask.values, tophatMask.header, e, n)
      // catch-all: any spike >= 2 m above the DGM outside protected surfaces is
      // an object (tree/lamp/mast/car) - the filtered DOM is the DGM there
      || (!maskAt(protectedMask.values, protectedMask.header, e, n)
          && samplers.dom(e, n) - samplers.dgm(e, n) >= 2.0);
    const domthValues = new Float32Array(dom.values.length);
    for (let i = 0; i < dom.values.length; i++) {
      const e = dom.header.origin_x + (i % dom.header.ncols + 0.5) * dom.header.cellsize;
      const n = dom.header.origin_y + (Math.floor(i / dom.header.ncols) + 0.5) * dom.header.cellsize;
      domthValues[i] = maskAt(tophatMask.values, tophatMask.header, e, n) ? dgm.values[i] : dom.values[i];
    }
    grids.domth = { header: dom.header, values: domthValues };
    samplers.domth = makeSampler(grids.domth);
    luts.domth = luts.dom;
    const domfValues = new Float32Array(dom.values.length);
    for (let i = 0; i < dom.values.length; i++) {
      // strict filtered DOM for elevations: DOM only on protected surfaces,
      // DGM everywhere else (the DGM is the target on ground/residential roads)
      domfValues[i] = maskAt(protectedMask.values, protectedMask.header,
        dom.header.origin_x + (i % dom.header.ncols + 0.5) * dom.header.cellsize,
        dom.header.origin_y + (Math.floor(i / dom.header.ncols) + 0.5) * dom.header.cellsize)
        ? dom.values[i] : dgm.values[i];
    }
    // OSM default elevations use the CNN training target (DGM on ground,
    // spike-cleaned DOM on protected surfaces) for now; the CNN output grid
    // (DOM -> CNN -> filtered elevations) stays as the domf terrain view
    grids.domfStrict = { header: dom.header, values: domfValues };
    samplers.domf = makeSampler(trainTarget);
    grids.domf = cnnHeight && cnnHeight.values ? cnnHeight : trainTarget;
    luts.domf = luts.dom;
    grids.domt = trainTarget;
    samplers.domt = makeSampler(grids.domt);
    luts.domt = luts.dom;
    bridgePolys = buildBridgePolys(osm);
    deckMed = deckMedians(samplers.dom, dom, bridgePolys, maskFn);
    assign = makeHeightAssigner(samplers.dgm, samplers.dom, samplers.domf, bridgePolys, deckMed, maskFn);
    // virtual placeholder ground (grass) with building holes; under bridges it
    // stays at the lowest-layer level (min(DGM, filtered DOM) + 3x3 min filter),
    // always >= GROUND_OFFSET below every OSM feature -> no z-fighting
    const inGrid = (ring) => {
      const [cx, cz] = polygonCentroid(ring);
      const e = cx + ORIGIN[0], n = ORIGIN[1] - cz;
      return e >= dom.header.origin_x && e < dom.header.origin_x + dom.header.ncols * dom.header.cellsize
        && n >= dom.header.origin_y && n < dom.header.origin_y + dom.header.nrows * dom.header.cellsize;
    };
    const bldFeats = bldData.features
      .map((f) => [f, projectRing(ringsOf(f)[0])])
      .filter(([, ring]) => inGrid(ring));
    const bldRings = bldFeats.map(([, ring]) => ring);
    const bmask = rasterizePolysMask(dom.header, bldRings);
    // wide-min-filter mask: bridge footprint (+2 m) plus all layer-0 (default
    // layer) road lines/areas - there a DGM dune must not rise over the road
    const bridgeMask = dilateMask(rasterizePolysMask(dom.header, bridgePolys),
                                  dom.header.ncols, dom.header.nrows, 2);
    const lowMask = new Uint8Array(dom.header.ncols * dom.header.nrows);
    for (const f of renderFeatures) {
      const p = f.properties;
      if (p.layer !== undefined && String(p.layer) !== '0') continue;
      if (!p.highway && !p['area:highway']) continue;
      if (f.geometry.type === 'LineString') {
        const pts = projectRing(f.geometry.coordinates);
        const dense = [];
        for (let i = 0; i < pts.length - 1; i++) {
          const [x0, z0] = pts[i];
          const [x1, z1] = pts[i + 1];
          const steps = Math.max(1, Math.ceil(Math.hypot(x1 - x0, z1 - z0) / 2));
          for (let s = 0; s < steps; s++) dense.push([x0 + (x1 - x0) * s / steps, z0 + (z1 - z0) * s / steps]);
        }
        dense.push(pts[pts.length - 1]);
        const m = rasterizePointsMask(dom.header, dense, 7); // >= half the widest road
        for (let i = 0; i < lowMask.length; i++) lowMask[i] |= m[i];
      } else {
        for (const ringWgs of ringsOf(f)) {
          const m = rasterizePolysMask(dom.header, [projectRing(ringWgs)]); // full area, not just edges
          for (let i = 0; i < lowMask.length; i++) lowMask[i] |= m[i];
        }
      }
    }
    const flatMask = new Uint8Array(dom.header.ncols * dom.header.nrows);
    for (let i = 0; i < flatMask.length; i++) flatMask[i] = bridgeMask[i] || lowMask[i] ? 1 : 0;
    groundMesh = new THREE.Mesh(
      buildGroundMesh(grids.dgm, grids.domf, bmask, flatMask),
      new THREE.MeshLambertMaterial({ vertexColors: true, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 }),
    );
    groundMesh.renderOrder = 1;
    scene.add(groundMesh);
    // extruded OSM buildings, roof height from the DOM elevation data on the footprint
    const bldMat = new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide });
    for (const [, ring] of bldFeats) {
      const [cx, cz] = polygonCentroid(ring);
      const roof = areaInsetDomMedian(samplers.dom, dom, ring, 2.0, maskFn)
        ?? domWindowMedian(samplers.dom, cx + ORIGIN[0], ORIGIN[1] - cz, 2, maskFn);
      const base = samplers.dgm(cx + ORIGIN[0], ORIGIN[1] - cz);
      for (const g of buildBuildingGeometry(ring, roof, base)) {
        const m = new THREE.Mesh(g, bldMat);
        m.renderOrder = 4;
        scene.add(m);
      }
    }
    refreshTerrain();
    rebuildOsm();
    renderer.setAnimationLoop(() => {
      controls.update();
      renderer.render(scene, camera);
    });
  } catch (err) {
    statusEl.textContent = `failed: ${err.message} (serve the repo root, e.g. python3 -m http.server)`;
  }
})();
