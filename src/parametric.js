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
import { ORIGIN } from './osm3d.js';

const isBrowser = typeof document !== 'undefined' && typeof window !== 'undefined';

const RIBBON_LIFT = 0.06;   // keep ribbons/slabs just above the terrain to avoid z-fighting

const CLS_COLORS = {
  motorway: 0x707a86, trunk: 0x7d7a86, primary: 0x8f8a7a, secondary: 0x9a9484,
  tertiary: 0xa39d8d, residential: 0xb0aaa0, living_street: 0xb8b2a8, unclassified: 0xb0aaa0,
  service: 0xbcb6ac, footway: 0xc9c2b4, cycleway: 0xa8b8b0, path: 0xc9c2b4,
  pedestrian: 0xc9c2b4, steps: 0xc9c2b4, default: 0xb0aaa0, junction: 0xa8a29a,
};
const KIND_COLORS = { bridge: 0x8a8f98, ramp: 0x9a9488, viaduct: 0x8a8f98, under: 0xb0aaa0 };

function colorFor(prim) {
  if (prim.type === 'railway') return 0x3a3d44;
  if (prim.type === 'bridge') return 0x8a8f98;
  if (KIND_COLORS[prim.kind]) return KIND_COLORS[prim.kind];
  return CLS_COLORS[prim.cls] ?? CLS_COLORS.default;
}

export function buildTerrainMesh(grid, lut, origin) {
  const h = grid.header;
  const vals = grid.values;
  const nc = h.ncols, nr = h.nrows, cs = h.cellsize;
  const step = nc * nr > 1000000 ? 2 : 1;
  const snc = Math.ceil(nc / step);
  const snr = Math.ceil(nr / step);
  const positions = new Float32Array(snc * snr * 3);
  const colors = new Float32Array(snc * snr * 3);
  const index = [];
  for (let row = 0, sr = 0; row < nr; row += step, sr++) {
    for (let col = 0, sc = 0; col < nc; col += step, sc++) {
      const i = row * nc + col;
      const si = sr * snc + sc;
      const e = h.origin_x + (col + 0.5) * cs;
      const n = h.origin_y + (row + 0.5) * cs;
      const v = vals[i];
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

export function slabGeometry(rings, height, dgmSample) {
  // flat slab at `height` over each ring, plus a skirt down to the DGM where elevated
  const pos = [];
  const index = [];
  for (const ring of rings) {
    const base = pos.length / 3;
    for (const [x, z] of ring) pos.push(x, height + RIBBON_LIFT, z);
    const tris = triangulateRing(ring);
    for (const t of tris) index.push(base + t);
    const ground = ring.map(([x, z]) => dgmSample(x, z));
    if (height - Math.max(...ground) > 0.4 || Math.min(...ground) < height - 0.4) {
      const b0 = pos.length / 3;
      for (let i = 0; i < ring.length; i++) {
        const [x, z] = ring[i];
        pos.push(x, height + RIBBON_LIFT, z, x, Math.max(ground[i], height - 30), z);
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

export function buildingGeometry(ring, base, roof) {
  // prism: top ring at roof, bottom ring at base, side walls
  const r = ring[0][0] === ring[ring.length - 1][0] && ring[0][1] === ring[ring.length - 1][1]
    ? ring.slice(0, -1) : ring.slice();
  const n = r.length;
  const pos = [];
  const index = [];
  for (const [x, z] of r) pos.push(x, roof, z);
  for (const [x, z] of r) pos.push(x, base, z);
  const tris = triangulateRing(r);
  for (const t of tris) index.push(t);
  for (let i = 0; i < n; i++) {
    const j = (i + 1) % n;
    index.push(n + i, n + j, j, j, i, n + i);
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(pos), 3));
  geo.setIndex(index);
  geo.computeVertexNormals();
  return geo;
}

function bridgeMeshes(prim, dgmSample, lambert) {
  const meshes = [new THREE.Mesh(slabGeometry([prim.ring], prim.deck, dgmSample), lambert(0x8a8f98))];
  for (const [x, z, ground] of prim.piers || []) {
    const h = Math.max(0.5, prim.deck - ground);
    const box = new THREE.Mesh(new THREE.BoxGeometry(1.4, h, 1.4), lambert(0x777d88));
    box.position.set(x, ground + h / 2, z);
    meshes.push(box);
  }
  return meshes;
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
  const [sceneJson, dgmGrid, lutJson] = await Promise.all([
    loadJson('data/parametric_scene.json'),
    loadGrid('data/dgm_osm_region'),
    loadJson('data/raw/dgm_height_lut.json'),
  ]);
  const lut = makeLut(lutJson);
  const dgmS = makeSampler(dgmGrid);
  const dgmSample = (x, z) => dgmS(x + ORIGIN[0], ORIGIN[1] - z);

  const groups = { terrain: null, buildings: null, streets: null, railways: null, areas: null, bridges: null };
  setSplash('building terrain (DGM base layer)…');
  await new Promise((r) => setTimeout(r, 30));
  groups.terrain = new THREE.Mesh(buildTerrainMesh(dgmGrid, lut, ORIGIN),
    new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: 2, polygonOffsetUnits: 2 }));
  scene.add(groups.terrain);

  // DoubleSide: ribbon/slab windings depend on travel/ring direction, and the
  // scene must render from any orbit angle
  const lambert = (color) => new THREE.MeshLambertMaterial({ color, side: THREE.DoubleSide });
  let counts = {};
  setSplash(`building ${sceneJson.primitives.length} primitives…`);
  for (const prim of sceneJson.primitives) {
    if (prim.type === 'building') {
      if (!groups.buildings) { groups.buildings = new THREE.Group(); scene.add(groups.buildings); }
      groups.buildings.add(new THREE.Mesh(buildingGeometry(prim.ring, prim.base, prim.roof),
        lambert(prim.fallback ? 0xb9a88f : 0xc9c2b4)));
    } else if (prim.type === 'street' || prim.type === 'railway') {
      const g = prim.type === 'railway' ? 'railways' : 'streets';
      if (!groups[g]) { groups[g] = new THREE.Group(); scene.add(groups[g]); }
      groups[g].add(new THREE.Mesh(ribbonGeometry(prim.line, prim.heights, prim.width), lambert(colorFor(prim))));
    } else if (prim.type === 'area' || prim.type === 'junction') {
      if (!groups.areas) { groups.areas = new THREE.Group(); scene.add(groups.areas); }
      groups.areas.add(new THREE.Mesh(slabGeometry(prim.rings, prim.height, dgmSample), lambert(colorFor(prim))));
    } else if (prim.type === 'bridge') {
      if (!groups.bridges) { groups.bridges = new THREE.Group(); scene.add(groups.bridges); }
      groups.bridges.add(...bridgeMeshes(prim, dgmSample, lambert));
    }
    counts[prim.type + ':' + (prim.kind || '')] = (counts[prim.type + ':' + (prim.kind || '')] || 0) + 1;
  }

  for (const [key, id] of [['terrain', 'showTerrain'], ['buildings', 'showBuildings'],
    ['streets', 'showStreets'], ['railways', 'showRailways'], ['areas', 'showAreas'],
    ['bridges', 'showBridges']]) {
    const el = document.getElementById(id);
    if (el) el.addEventListener('change', () => { if (groups[key]) groups[key].visible = el.checked; });
  }

  const raycaster = new THREE.Raycaster();
  const mouse = new THREE.Vector2();
  renderer.domElement.addEventListener('pointermove', (ev) => {
    mouse.x = (ev.clientX / window.innerWidth) * 2 - 1;
    mouse.y = -(ev.clientY / window.innerHeight) * 2 + 1;
    raycaster.setFromCamera(mouse, camera);
    const hit = groups.terrain ? raycaster.intersectObject(groups.terrain)[0] : null;
    if (hit) {
      const e = hit.point.x + ORIGIN[0];
      const n = ORIGIN[1] - hit.point.z;
      readoutEl.textContent = `UTM33 ${e.toFixed(1)} E / ${n.toFixed(1)} N · DGM ${hit.point.y.toFixed(2)} m`;
    }
  });

  splashEl.classList.add('hidden');
  console.log('parametric scene counts:', counts);
  renderer.setAnimationLoop(() => {
    controls.update();
    renderer.render(scene, camera);
  });
}

let renderer = null;
let scene = null;
let camera = null;
let controls = null;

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

  main().then(() => { window.__parametric.ready = true; }).catch((e) => {
    const el = document.getElementById('splashMsg');
    if (el) el.textContent = 'error: ' + e.message;
    console.error(e);
  });
}
