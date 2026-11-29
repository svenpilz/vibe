import * as THREE from 'three';
import { wgs84ToUtm33 } from './utm.js';

export const ORIGIN = wgs84ToUtm33(52.467178, 13.337387);
const BRIDGE_BUFFER = 2.0;
const DECK_CLAMP = 3.0;
const STRUCT_DIFF = 2.0;
export const RAMP_RADIUS = 120.0;
export const TOUCH_RADIUS = 20.0;
const VEHICULAR = new Set(['motorway', 'motorway_link', 'trunk', 'trunk_link', 'primary', 'primary_link',
  'secondary', 'secondary_link', 'tertiary', 'tertiary_link', 'residential', 'living_street',
  'unclassified', 'road']);

export function pointInPoly(x, y, poly) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i];
    const [xj, yj] = poly[j];
    if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

export function distToPolyEdges(x, y, poly) {
  let best = Infinity;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [x1, y1] = poly[j];
    const [x2, y2] = poly[i];
    const dx = x2 - x1;
    const dy = y2 - y1;
    let d;
    if (dx === 0 && dy === 0) {
      d = Math.hypot(x - x1, y - y1);
    } else {
      const t = Math.max(0, Math.min(1, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy)));
      d = Math.hypot(x - (x1 + t * dx), y - (y1 + t * dy));
    }
    best = Math.min(best, d);
  }
  return best;
}

export function projectRing(ringWgs84) {
  return ringWgs84.map(([lon, lat]) => {
    const [e, n] = wgs84ToUtm33(lat, lon);
    return [e - ORIGIN[0], ORIGIN[1] - n];
  });
}

// only potentially visible features are rendered: no tunnels except
// building_passage (a way through a building at ground level - rendered on the
// ground, the crossed buildings get a cutout), no private ways, only railway
// rail/light_rail/tram (not platform_edge/disused/...), no highway=service,
// and highway=footway only with a footway=* tag (building_passages excepted)
const RAILWAY_RENDER = new Set(['rail', 'light_rail', 'tram']);
export function isBuildingPassage(props) {
  return props.tunnel === 'building_passage';
}
export function renderable(props) {
  const passage = isBuildingPassage(props);
  if (props.tunnel && props.tunnel !== 'no' && !passage) return false;
  if (props.access === 'private') return false;
  if (props.railway && !RAILWAY_RENDER.has(props.railway)) return false;
  if (!passage && props.highway === 'service') return false;
  if (!passage && props.highway === 'footway' && !props.footway) return false;
  return true;
}

// roof height for an extruded building: the DOM median on the footprint, unless
// the building maps to ground level there (domRoof - base < MIN_ROOF_M) - then it
// was built after the DOM was captured and we fall back to a heuristic height
// from OSM building:levels (levels x 3 m; height tag; researched typical height
// for height-limited types - garage/garages 3 m, shed 2.5 m, bus shelter 2.5 m,
// toilets 3 m; building=roof hovers 2.5 m over the layer below - ground if no
// other features - else 3 levels). Height-limited types (bus shelters are
// building=yes + amenity=shelter/shelter_type, toilets building=toilets +
// amenity=toilets) are capped at their typical height, DOM outliers included -
// they are one-level structures
export const MIN_ROOF_M = 3.0;
export const LOW_TYPE_HEIGHT_M = { garage: 3.0, garages: 3.0, shed: 2.5, shelter: 2.5, toilets: 3.0 };
export const ROOF_HOVER_FALLBACK_M = 2.5; // standard carport clear height 2.1-2.5 m
function buildingTypeOf(props) {
  if (props.amenity === 'shelter' || props.shelter_type) return 'shelter';
  if (props.amenity === 'toilets') return 'toilets';
  return String(props.building ?? props['building:part'] ?? '').toLowerCase();
}
export function roofHeightWithFallback(domRoof, base, props) {
  const t = buildingTypeOf(props);
  const cap = LOW_TYPE_HEIGHT_M[t] ? base + LOW_TYPE_HEIGHT_M[t] : null;
  if (domRoof !== null && domRoof !== undefined && domRoof - base >= MIN_ROOF_M) {
    return cap !== null ? Math.min(domRoof, cap) : domRoof;
  }
  let h = null;
  const lv = parseFloat(props['building:levels']);
  if (Number.isFinite(lv) && lv > 0) h = lv * 3.0;
  if (h === null) {
    const hh = parseFloat(props.height);
    if (Number.isFinite(hh) && hh > 0) h = hh;
  }
  if (h === null) h = LOW_TYPE_HEIGHT_M[t] ?? (t === 'roof' ? ROOF_HOVER_FALLBACK_M : 9.0);
  const roof = base + h;
  return cap !== null ? Math.min(roof, cap) : roof;
}

export function ringsOf(feature) {
  const g = feature.geometry;
  if (g.type === 'Polygon') return [g.coordinates[0]];
  if (g.type === 'GeometryCollection') return g.geometries.filter((x) => x.type === 'Polygon').map((x) => x.coordinates[0]);
  return [];
}

export function dedupeAreas(features) {
  const isArea = (f) => {
    const p = f.properties || {};
    return 'area:highway' in p || p['man_made'] === 'bridge';
  };
  const infos = [];
  for (const f of features) {
    if (!isArea(f)) continue;
    const rings = ringsOf(f);
    const set = rings.length ? new Set(rings[0].map(([lon, lat]) => `${lon},${lat}`)) : new Set();
    infos.push([f, set]);
  }
  const keep = new Set();
  const kept = [];
  for (const [f, set] of infos) {
    if (f.properties['man_made'] === 'bridge' || set.size < 8) {
      keep.add(f);
      kept.push([f, set]);
      continue;
    }
    let dup = false;
    for (const [, ks] of kept) {
      if (ks.size < 8) continue;
      let inter = 0;
      for (const pt of set) if (ks.has(pt)) inter++;
      if (inter >= 0.9 * Math.min(set.size, ks.size)) { dup = true; break; }
    }
    if (dup) continue;
    keep.add(f);
    kept.push([f, set]);
  }
  return features.filter((f) => !isArea(f) || keep.has(f));
}

export function buildBridgePolys(osm) {
  const polys = [];
  for (const f of osm.features) {
    if (f.properties['man_made'] === 'bridge') {
      for (const ring of ringsOf(f)) polys.push(projectRing(ring));
    }
  }
  return polys;
}

export function inBridgeMask(x, z, bridgePolys) {
  for (const poly of bridgePolys) {
    if (pointInPoly(x, z, poly)) return true;
    if (distToPolyEdges(x, z, poly) <= BRIDGE_BUFFER) return true;
  }
  return false;
}

export function distToBridgeOutline(x, z, bridgePolys) {
  let best = Infinity;
  for (const poly of bridgePolys) best = Math.min(best, distToPolyEdges(x, z, poly));
  return best;
}

export function objectRadius(props) {
  if (props.highway === 'street_lamp') return 2.0;
  if (props.natural === 'tree') {
    const d = parseFloat(props.diameter ?? props.width ?? props.crown_diameter);
    if (Number.isFinite(d)) return Math.min(Math.max(d / 2, 2.0), 8.0);
    return 3.0;
  }
  return 3.0;
}

function markCircle(mask, h, e, n, r) {
  const cs = h.cellsize;
  const col0 = Math.max(0, Math.floor((e - r - h.origin_x) / cs - 0.5));
  const col1 = Math.min(h.ncols - 1, Math.ceil((e + r - h.origin_x) / cs - 0.5));
  const row0 = Math.max(0, Math.floor((n - r - h.origin_y) / cs - 0.5));
  const row1 = Math.min(h.nrows - 1, Math.ceil((n + r - h.origin_y) / cs - 0.5));
  for (let row = row0; row <= row1; row++) {
    const nn = h.origin_y + (row + 0.5) * cs;
    for (let col = col0; col <= col1; col++) {
      const ee = h.origin_x + (col + 0.5) * cs;
      if (Math.hypot(ee - e, nn - n) <= r) mask[row * h.ncols + col] = 1;
    }
  }
}

export const TREE_CROWN_MAX_M = 14.0;
export const CROWN_DIFF_M = 2.0;

export function buildDomMask(objects, domGrid, dgmGrid = null, protectedGrid = null, vegGrid = null) {
  const h = domGrid.header;
  const mask = new Uint8Array(h.ncols * h.nrows);
  const treePts = [];
  for (const f of objects.features) {
    const r = objectRadius(f.properties || {});
    const g = f.geometry;
    if (g.type === 'Point') {
      const [e, n] = wgs84ToUtm33(g.coordinates[1], g.coordinates[0]);
      markCircle(mask, h, e, n, r);
      if ((f.properties || {}).natural === 'tree') treePts.push([e, n]);
    } else if (g.type === 'LineString') {
      const pts = g.coordinates.map(([lon, lat]) => wgs84ToUtm33(lat, lon));
      for (let i = 0; i + 1 < pts.length; i++) {
        const [e0, n0] = pts[i];
        const [e1, n1] = pts[i + 1];
        const steps = Math.max(1, Math.ceil(Math.hypot(e1 - e0, n1 - n0)));
        for (let s = 0; s <= steps; s++) markCircle(mask, h, e0 + ((e1 - e0) * s) / steps, n0 + ((n1 - n0) * s) / steps, r);
      }
      if ((f.properties || {}).natural === 'tree_row') treePts.push(...pts);
    }
  }
  // DOM-derived crown expansion: mapped trees without a diameter tag get r=3 m,
  // but their DOM crowns reach 10+ m. Mark every elevated cell within
  // TREE_CROWN_MAX_M of a mapped tree, except on protected surfaces.
  if (dgmGrid && protectedGrid) {
    const dh = domGrid.header, dvals = domGrid.values, gvals = dgmGrid.values;
    const pmask = protectedGrid.values;
    const nc = dh.ncols, cs = dh.cellsize;
    // vegetation landuse polygons: mask canopy cells (elevated above DGM)
    if (vegGrid) {
      const vmask = vegGrid.values;
      for (let i = 0; i < mask.length; i++) {
        if (vmask[i] && !pmask[i] && dvals[i] - gvals[i] >= CROWN_DIFF_M) mask[i] = 1;
      }
    }
    for (const [e, n] of treePts) {
      const col0 = Math.max(0, Math.floor((e - TREE_CROWN_MAX_M - dh.origin_x) / cs - 0.5));
      const col1 = Math.min(nc - 1, Math.floor((e + TREE_CROWN_MAX_M - dh.origin_x) / cs - 0.5) + 1);
      const row0 = Math.max(0, Math.floor((n - TREE_CROWN_MAX_M - dh.origin_y) / cs - 0.5));
      const row1 = Math.min(dh.nrows - 1, Math.floor((n + TREE_CROWN_MAX_M - dh.origin_y) / cs - 0.5) + 1);
      for (let row = row0; row <= row1; row++) {
        const nn = dh.origin_y + (row + 0.5) * cs;
        for (let col = col0; col <= col1; col++) {
          const ee = dh.origin_x + (col + 0.5) * cs;
          const idx = row * nc + col;
          if (Math.hypot(ee - e, nn - n) <= TREE_CROWN_MAX_M && !pmask[idx]
              && dvals[idx] - gvals[idx] >= CROWN_DIFF_M) mask[idx] = 1;
        }
      }
    }
  }
  return mask;
}

export function maskAt(mask, h, e, n) {
  const cs = h.cellsize;
  const col = Math.min(Math.max(Math.floor((e - h.origin_x) / cs - 0.5), 0), h.ncols - 1);
  const row = Math.min(Math.max(Math.floor((n - h.origin_y) / cs - 0.5), 0), h.nrows - 1);
  return mask[row * h.ncols + col] === 1;
}

export function domWindowMedian(domSampler, e, n, r = 2, maskFn = null) {
  const all = [];
  const vals = [];
  for (let dn = -r; dn <= r; dn++) {
    for (let de = -r; de <= r; de++) {
      const v = domSampler(e + de, n + dn);
      all.push(v);
      if (!maskFn || !maskFn(e + de, n + dn)) vals.push(v);
    }
  }
  const use = vals.length >= 5 ? vals : all;
  use.sort((a, b) => a - b);
  return use[use.length >> 1];
}

export function onStructure(x, z, props, dgm, bridgePolys, kind = 'line', lineRamp = false, areaRamp = false) {
  if (props['man_made'] === 'bridge' || props.bridge === 'yes') return true;
  if (inBridgeMask(x, z, bridgePolys) && String(props.layer) === '1') return true;
  const layerNum = Number(props.layer);
  if (Number.isFinite(layerNum) && layerNum < 0) return false;
  if (kind === 'area') return areaRamp;
  if (!lineRamp) return false;
  const cls = props.highway ?? props['area:highway'];
  if (VEHICULAR.has(cls) && distToBridgeOutline(x, z, bridgePolys) <= RAMP_RADIUS) return true;
  return false;
}

// driving surface for the arcade car at scene coords (x, z), mirroring the
// feature height rules. o: {bridgePolys, deckMed, dgmS, domfS, canyonS,
// domMedianAt, inBridge, inPassage, onBuilding} (samplers take easting/northing).
// The deck median applies only while the car is already at deck level (it got
// there via a ramp) - at ground level inside the bridge footprint the car
// drives UNDER the bridge on the canyon-filled DGM. Inside a building-passage
// corridor it stays on the DGM (the DOM/domf on a footprint is the roof). The
// ramp rule (elevated masked DOM near a bridge outline) lifts the car onto the
// deck, but never under a bridge, through a passage or over a building
export function driveSurfaceHeight(x, z, carY, o) {
  const e = x + ORIGIN[0];
  const n = ORIGIN[1] - z;
  for (let i = 0; i < o.bridgePolys.length; i++) {
    if (o.deckMed[i] != null && pointInPoly(x, z, o.bridgePolys[i])
        && Math.abs(carY - o.deckMed[i]) <= 1.0) return o.deckMed[i];
  }
  let h;
  if (o.inBridge) h = o.canyonS(e, n);
  else if (o.inPassage) h = o.dgmS(e, n);
  else h = Math.max(o.domfS(e, n), o.dgmS(e, n));
  if (!o.inBridge && !o.inPassage && !o.onBuilding
      && distToBridgeOutline(x, z, o.bridgePolys) <= RAMP_RADIUS) {
    const rampH = o.domMedianAt(e, n);
    if (rampH - o.dgmS(e, n) >= 2.0 && rampH > h) h = rampH;
  }
  return h;
}

export function lineIsRamp(pts, props, dgmAt, domWindowMedianAt, bridgePolys) {
  const cls = props.highway ?? props['area:highway'];
  if (!VEHICULAR.has(cls)) return false;
  const layerNum = Number(props.layer);
  if (Number.isFinite(layerNum) && layerNum < 0) return false;
  if (!pts.some(([x, z]) => distToBridgeOutline(x, z, bridgePolys) <= TOUCH_RADIUS)) return false;
  for (const [x, z] of pts) {
    if (distToBridgeOutline(x, z, bridgePolys) > RAMP_RADIUS) continue;
    const e = x + ORIGIN[0];
    const n = ORIGIN[1] - z;
    if (domWindowMedianAt(e, n) - dgmAt(e, n) >= STRUCT_DIFF) return true;
  }
  return false;
}

export function areaIsRamp(contour, props, dgmAt, domWindowMedianAt, bridgePolys) {
  // same rule as lineIsRamp, for area:highway polygons (ramps/motorway links):
  // vehicular area touching the bridge with elevated masked DOM nearby -> the
  // polygon is lifted like its centerline, not left at the DGM
  const cls = props['area:highway'] ?? props.highway;
  if (!VEHICULAR.has(cls)) return false;
  const layerNum = Number(props.layer);
  if (Number.isFinite(layerNum) && layerNum < 0) return false;
  const closed = contour[0] && contour[0][0] === contour[contour.length - 1][0] && contour[0][1] === contour[contour.length - 1][1]
    ? contour.slice(0, -1) : contour;
  const pts = [];
  for (let i = 0; i < closed.length; i++) {
    const [x0, z0] = closed[i];
    const [x1, z1] = closed[(i + 1) % closed.length];
    const steps = Math.max(1, Math.floor(Math.hypot(x1 - x0, z1 - z0) / 5.0));
    for (let s = 0; s <= steps; s++) pts.push([x0 + (x1 - x0) * s / steps, z0 + (z1 - z0) * s / steps]);
  }
  if (!pts.some(([x, z]) => distToBridgeOutline(x, z, bridgePolys) <= TOUCH_RADIUS)) return false;
  for (const [x, z] of pts) {
    if (distToBridgeOutline(x, z, bridgePolys) > RAMP_RADIUS) continue;
    const e = x + ORIGIN[0];
    const n = ORIGIN[1] - z;
    if (domWindowMedianAt(e, n) - dgmAt(e, n) >= STRUCT_DIFF) return true;
  }
  return false;
}

// Area polygon visibly elevated in the (masked) DOM - e.g. on a viaduct
// (way/1281699603) or an embankment - anywhere in the scene: it keeps its DOM
// elevation. EXCEPT under a bridge: if most of the polygon lies inside a bridge
// footprint the DOM there is the deck, so the area stays on the ground.
// Mirrors heightfield.area_on_dom: median masked DOM-DGM >= 1 m AND flat
// (median 3x3 local DOM std < 0.8 m, computed on the fly for footprint cells).
export function areaOnDom(contour, props, dgmAt, domAt, domGrid, maskFn, bridgePolys) {
  const cls = props['area:highway'] ?? props.highway;
  if (!VEHICULAR.has(cls) && !props.railway) return false;
  const layerNum = Number(props.layer);
  if (Number.isFinite(layerNum) && layerNum < 0) return false;
  if (!contour || contour.length < 3) return false;
  let under = 0;
  for (const [x, z] of contour) if (inBridgeMask(x, z, bridgePolys)) under++;
  if (under >= 0.5 * contour.length) return false;
  const h = domGrid.header;
  const xs = contour.map((p) => p[0]), zs = contour.map((p) => p[1]);
  const c0 = Math.max(0, Math.floor((Math.min(...xs) + ORIGIN[0] - h.origin_x) / h.cellsize - 0.5));
  const c1 = Math.min(h.ncols - 1, Math.ceil((Math.max(...xs) + ORIGIN[0] - h.origin_x) / h.cellsize - 0.5));
  const r0 = Math.max(0, Math.floor((ORIGIN[1] - Math.max(...zs) - h.origin_y) / h.cellsize - 0.5));
  const r1 = Math.min(h.nrows - 1, Math.ceil((ORIGIN[1] - Math.min(...zs) - h.origin_y) / h.cellsize - 0.5));
  const diffs = [], stds = [];
  for (let row = r0; row <= r1; row++) {
    const n = h.origin_y + (row + 0.5) * h.cellsize;
    for (let col = c0; col <= c1; col++) {
      const e = h.origin_x + (col + 0.5) * h.cellsize;
      const x = e - ORIGIN[0], z = ORIGIN[1] - n;
      if (!pointInPoly(x, z, contour) || distToPolyEdges(x, z, contour) < 2.0) continue;
      if (maskFn && maskFn(e, n)) continue;
      diffs.push(domAt(e, n) - dgmAt(e, n));
      let m = 0; const vs = [];
      for (let dr = -1; dr <= 1; dr++) for (let dc = -1; dc <= 1; dc++) vs.push(domAt(e + dc * h.cellsize, n + dr * h.cellsize));
      m = vs.reduce((a, b) => a + b, 0) / vs.length;
      stds.push(Math.sqrt(vs.reduce((a, b) => a + (b - m) * (b - m), 0) / vs.length));
    }
  }
  if (!diffs.length) return false;
  diffs.sort((a, b) => a - b); stds.sort((a, b) => a - b);
  return diffs[diffs.length >> 1] >= 1.0 && stds[stds.length >> 1] < 0.8;
}

export function areaInsetDomMedian(domSampler, domGrid, polyLocal, insetM = BRIDGE_BUFFER, maskFn = null) {
  const h = domGrid.header;
  const vals = domGrid.values;
  const cs = h.cellsize;
  const [minX, minZ, maxX, maxZ] = polyBBox(polyLocal);
  const [col0, col1, row0, row1] = cellRange(h, minX, minZ, maxX, maxZ);
  const inside = [];
  const insideAll = [];
  for (let row = row0; row <= row1; row++) {
    const n = h.origin_y + (row + 0.5) * cs;
    for (let col = col0; col <= col1; col++) {
      const e = h.origin_x + (col + 0.5) * cs;
      const x = e - ORIGIN[0], z = ORIGIN[1] - n;
      if (pointInPoly(x, z, polyLocal) && distToPolyEdges(x, z, polyLocal) >= insetM) {
        const v = vals[row * h.ncols + col];
        if (v !== h.nodata) {
          insideAll.push(v);
          if (!maskFn || !maskFn(e, n)) inside.push(v);
        }
      }
    }
  }
  const use = inside.length ? inside : insideAll;
  if (!use.length) return null;
  use.sort((a, b) => a - b);
  return use[use.length >> 1];
}

function polyBBox(poly) {
  let minX = Infinity, minZ = Infinity, maxX = -Infinity, maxZ = -Infinity;
  for (const [x, z] of poly) {
    if (x < minX) minX = x;
    if (x > maxX) maxX = x;
    if (z < minZ) minZ = z;
    if (z > maxZ) maxZ = z;
  }
  return [minX, minZ, maxX, maxZ];
}

function cellRange(h, minX, minZ, maxX, maxZ) {
  const cs = h.cellsize;
  const col0 = Math.max(0, Math.floor((minX + ORIGIN[0] - h.origin_x) / cs - 0.5));
  const col1 = Math.min(h.ncols - 1, Math.ceil((maxX + ORIGIN[0] - h.origin_x) / cs - 0.5));
  const row0 = Math.max(0, Math.floor((ORIGIN[1] - maxZ - h.origin_y) / cs - 0.5));
  const row1 = Math.min(h.nrows - 1, Math.ceil((ORIGIN[1] - minZ - h.origin_y) / cs - 0.5));
  return [col0, col1, row0, row1];
}

export function deckMedians(domSampler, domGrid, bridgePolys, maskFn = null) {
  const h = domGrid.header;
  const vals = domGrid.values;
  const cs = h.cellsize;
  return bridgePolys.map((poly) => {
    const [minX, minZ, maxX, maxZ] = polyBBox(poly);
    const [col0, col1, row0, row1] = cellRange(h, minX, minZ, maxX, maxZ);
    const inside = [];
    const insideAll = [];
    for (let row = row0; row <= row1; row++) {
      const n = h.origin_y + (row + 0.5) * cs;
      for (let col = col0; col <= col1; col++) {
        const e = h.origin_x + (col + 0.5) * cs;
        const x = e - ORIGIN[0];
        const z = ORIGIN[1] - n;
        if (pointInPoly(x, z, poly) && distToPolyEdges(x, z, poly) >= BRIDGE_BUFFER) {
          const v = vals[row * h.ncols + col];
          if (v !== h.nodata) {
            insideAll.push(v);
            if (!maskFn || !maskFn(e, n)) inside.push(v);
          }
        }
      }
    }
    const use = inside.length ? inside : insideAll;
    if (!use.length) return null;
    use.sort((a, b) => a - b);
    return use[use.length >> 1];
  });
}

function deckAt(x, z, bridgePolys, deckMed) {
  for (let i = 0; i < bridgePolys.length; i++) {
    if (pointInPoly(x, z, bridgePolys[i])) return deckMed[i];
  }
  return undefined;
}

// deck median of the bridge polygon containing the point, else of the nearest
// polygon within BRIDGE_BUFFER (abutment vertices in the buffer zone)
function deckAtBuffered(x, z, bridgePolys, deckMed) {
  let bestD = Infinity;
  let best;
  for (let i = 0; i < bridgePolys.length; i++) {
    if (pointInPoly(x, z, bridgePolys[i])) return deckMed[i];
    const d = distToPolyEdges(x, z, bridgePolys[i]);
    if (d <= BRIDGE_BUFFER && d < bestD) { bestD = d; best = deckMed[i]; }
  }
  return best;
}

export function makeHeightAssigner(dgmSampler, domSampler, domfSampler, bridgePolys, deckMed, maskFn = null, dgmUbSampler = null, domfRawSampler = null) {
  // dgmUbSampler: harmonic DGM used under the bridge footprint (the raw DGM is
  // not robust there); features under the bridge sit on the filled ground.
  // domfRawSampler: the raw CNN filtered-DOM grid (domfSampler is canyon-filled
  // under bridges); used for abutment vertices at deck level inside the mask
  const med = deckMed.filter((m) => m !== null);
  const deckRef = med.length ? Math.max(...med) : null;
  // shared-vertex cache: OSM nodes shared by adjacent objects must render at the
  // same position, otherwise adjacent polygons/lines show gaps/cracks. Keyed by
  // the true vertex + structure class (ground vs on-structure stay separate).
  const cache = new Map();
  return function assign(e, n, props, sampleOverride, areaMed, kind = 'line', lineRamp = false, areaRamp = false) {
    const se = sampleOverride ? sampleOverride[0] : e;
    const sn = sampleOverride ? sampleOverride[1] : n;
    const dgm = dgmSampler(se, sn);
    const x = e - ORIGIN[0];
    const z = ORIGIN[1] - n;
    props = props || {};
    const bridgeTag = props['man_made'] === 'bridge' || props.bridge === 'yes';
    const l1 = inBridgeMask(x, z, bridgePolys) && String(props.layer) === '1';
    let domMed = null;
    if (kind === 'line' && !bridgeTag && lineRamp) {
      const cls = props.highway ?? props['area:highway'];
      if (VEHICULAR.has(cls) && distToBridgeOutline(x, z, bridgePolys) <= RAMP_RADIUS) {
        domMed = domWindowMedian(domSampler, se, sn, 2, maskFn);
      }
    }
    const dom = domSampler(se, sn);
    let on = onStructure(x, z, props, dgm, bridgePolys, kind, lineRamp, areaRamp);
    // elevated areas keep their DOM elevation EXCEPT under a bridge: a vertex
    // inside the bridge footprint (not the bridge/layer=1 itself) stays on the
    // canyon-filled ground - the DOM there is the deck
    if (kind === 'area' && on && !bridgeTag && !l1 && inBridgeMask(x, z, bridgePolys)) on = false;
    const key = `${e},${n},${on ? 1 : 0},${isBuildingPassage(props) ? 1 : 0}`;
    if (cache.has(key)) return cache.get(key);
    let result;
    if (!on) {
      // default elevation: the filtered DOM (objects masked back to DGM); under
      // the bridge footprint and for negative layers the DGM stays authoritative.
      // building_passage ways run through a building at ground level: the
      // filtered DOM on the footprint is the roof, so they always take the DGM.
      // Exception: an abutment/rim vertex whose own ground is at deck level (DGM
      // within STRUCT_DIFF of the containing/nearest bridge's deck median) is not
      // in the cut - it keeps the DOM-filtered elevation from the raw CNN grid, so
      // ground-level segments adjacent to a bridge-tagged segment do not drop to
      // the cut floor at their shared abutment nodes
      let h = dgm;
      let neg = false;
      try { neg = props.layer !== undefined && props.layer !== null && parseFloat(props.layer) < 0; } catch (err) { neg = false; }
      if (inBridgeMask(x, z, bridgePolys)) {
        const deck = deckAtBuffered(x, z, bridgePolys, deckMed);
        if (deck !== null && deck !== undefined && dgm >= deck - STRUCT_DIFF && domfRawSampler && !neg && !isBuildingPassage(props)) {
          h = Math.max(domfRawSampler(se, sn), dgm);
        } else if (dgmUbSampler) h = dgmUbSampler(se, sn);
      } else if (domfSampler && !neg && !isBuildingPassage(props)) {
        h = Math.max(domfSampler(se, sn), dgm);
      }
      result = { height: h, dgm, dom, onBridge: false };
    } else {
      let top;
      if (domMed !== null && !bridgeTag && !l1) top = domMed;
      else if (kind === 'area' && areaMed !== null && areaMed !== undefined) top = areaMed;
      else if (bridgeTag || l1) {
        top = deckAt(x, z, bridgePolys, deckMed);
        if (top === null || top === undefined) top = domWindowMedian(domSampler, se, sn, 2, maskFn);
      } else top = domWindowMedian(domSampler, se, sn, 2, maskFn);
      if (deckRef !== null) top = Math.min(Math.max(top, dgm), deckRef + DECK_CLAMP);
      else top = Math.max(top, dgm);
      result = { height: top, dgm, dom, onBridge: true };
    }
    cache.set(key, result);
    return result;
  };
}

const LINE_WIDTH = {
  motorway: 12, motorway_link: 8, trunk: 10, trunk_link: 8,
  primary: 9, secondary: 8, tertiary: 7, secondary_link: 6, tertiary_link: 6,
  residential: 6, living_street: 6, unclassified: 6, service: 4,
  footway: 2, path: 2, cycleway: 3, pedestrian: 3, steps: 2, platform: 3, corridor: 2,
};

const RAILWAY_WIDTH = { rail: 3, light_rail: 3, tram: 2 };

export function lineWidth(props) {
  if (props.railway) return RAILWAY_WIDTH[props.railway] ?? 2.5;
  return LINE_WIDTH[props.highway] ?? 3;
}

// building_passage cutout dimensions: the way's own tags in meters when
// present, else reasonable defaults - height 3.5 m (a numeric maxheight tag is
// a vehicle clearance, so the passage gets that plus a margin), width = the
// per-class road width the way is rendered with
export const PASSAGE_DEFAULT_HEIGHT_M = 3.5;
export function passageHeightM(props) {
  const h = parseFloat(props.height);
  if (Number.isFinite(h) && h > 0) return h;
  const mh = parseFloat(props.maxheight);
  if (Number.isFinite(mh) && mh > 0) return Math.max(PASSAGE_DEFAULT_HEIGHT_M, mh + 0.5);
  return PASSAGE_DEFAULT_HEIGHT_M;
}
export function passageWidthM(props) {
  const w = parseFloat(props.width);
  if (Number.isFinite(w) && w > 0) return w;
  return lineWidth(props);
}

export const AREA_OFFSET = 0.3;
export const LINE_OFFSET = 0.5;
export const POLY_SAMPLE_MARGIN = 2.0;
export const WALL_DROP = 2.0;
export const TEX_SCALE = 4.0;

export function polygonCentroid(poly) {
  let sx = 0, sy = 0;
  for (const [x, z] of poly) { sx += x; sy += z; }
  return [sx / poly.length, sy / poly.length];
}

// minimum ground-layer height along the ring boundary (~1 m spacing), from the
// same height grid the ground mesh is built from (groundHeightGrid; the mesh
// emits gMin[i] - GROUND_OFFSET at cell i). Used as the building base so the
// walls always reach down into the ground layer and the ground connects to the
// buildings: on slopes - and next to roads/rails in cuttings, where the ground
// is clamped below the feature - the ground at the footprint edge can sit meters
// below the DGM at the centroid, which left the walls floating above the ground
export function ringBoundaryMinGridHeight(h, domfVals, groundH, ringLocal, stepM = 1.0) {
  const nc = h.ncols, nr = h.nrows, cs = h.cellsize;
  let mn = Infinity;
  const sample = (px, pz) => {
    const e = px + ORIGIN[0], n = ORIGIN[1] - pz;
    const col = Math.min(Math.max(Math.floor((e - h.origin_x) / cs - 0.5), 0), nc - 1);
    const row = Math.min(Math.max(Math.floor((n - h.origin_y) / cs - 0.5), 0), nr - 1);
    // 5x5 around the sample: the ground vertex the wall meets can sit a cell or
    // two off the boundary cell (eroded cutout), and its height is the 3x3-min
    // gMin of that cell - take the min over the whole band to stay below it
    for (let dr = -2; dr <= 2; dr++) {
      for (let dc = -2; dc <= 2; dc++) {
        const rr = row + dr, cc = col + dc;
        if (rr < 0 || rr >= nr || cc < 0 || cc >= nc) continue;
        const i = rr * nc + cc;
        if (domfVals[i] === h.nodata) continue;
        const v = groundH[i];
        if (v < mn) mn = v;
      }
    }
  };
  for (let i = 0; i < ringLocal.length; i++) {
    const j = (i + 1) % ringLocal.length;
    const [ax, az] = ringLocal[i], [bx, bz] = ringLocal[j];
    const len = Math.hypot(bx - ax, bz - az);
    const steps = Math.max(1, Math.ceil(len / stepM));
    for (let s = 0; s <= steps; s++) sample(ax + (bx - ax) * s / steps, az + (bz - az) * s / steps);
  }
  return mn;
}

export function insetSamplePoint(x, z, poly, margin = POLY_SAMPLE_MARGIN) {
  const [cx, cz] = polygonCentroid(poly);
  const dx = cx - x, dz = cz - z;
  const len = Math.hypot(dx, dz);
  if (len === 0) return [x, z];
  let m = margin;
  for (let i = 0; i < 6; i++) {
    const sx = x + (dx / len) * m;
    const sz = z + (dz / len) * m;
    if (pointInPoly(sx, sz, poly)) return [sx, sz];
    m /= 2;
  }
  return [x, z];
}

function orient(ax, az, bx, bz, cx, cz) {
  const v = (bx - ax) * (cz - az) - (bz - az) * (cx - ax);
  return v > 1e-12 ? 1 : (v < -1e-12 ? -1 : 0);
}

function segIntersectsSeg(a, b, c, d) {
  const o1 = orient(a[0], a[1], b[0], b[1], c[0], c[1]);
  const o2 = orient(a[0], a[1], b[0], b[1], d[0], d[1]);
  const o3 = orient(c[0], c[1], d[0], d[1], a[0], a[1]);
  const o4 = orient(c[0], c[1], d[0], d[1], b[0], b[1]);
  return o1 !== o2 && o3 !== o4;
}

export function segIntersectsPoly(a, b, poly) {
  if (pointInPoly(a[0], a[1], poly) || pointInPoly(b[0], b[1], poly)) return true;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    if (segIntersectsSeg(a, b, poly[j], poly[i])) return true;
  }
  return false;
}

// cutouts for one building ring (local coords) from tunnel=building_passage
// ways: passageWays = [{props, pts: [[x,z] local]}]. The cutout direction is
// the tangent of the way segment crossing the building (the one closest to the
// ring centroid); it spans the whole building along that tangent
export function passageCutouts(passageWays, ringLocal) {
  const cuts = [];
  const [ccx, ccz] = polygonCentroid(ringLocal);
  let minX = Infinity, minZ = Infinity, maxX = -Infinity, maxZ = -Infinity;
  for (const [x, z] of ringLocal) {
    if (x < minX) minX = x; if (x > maxX) maxX = x;
    if (z < minZ) minZ = z; if (z > maxZ) maxZ = z;
  }
  const halfLen = Math.hypot(maxX - minX, maxZ - minZ) / 2 + 5;
  for (const w of passageWays) {
    let best = -1, bestD = Infinity;
    for (let i = 0; i + 1 < w.pts.length; i++) {
      if (!segIntersectsPoly(w.pts[i], w.pts[i + 1], ringLocal)) continue;
      const mx = (w.pts[i][0] + w.pts[i + 1][0]) / 2;
      const mz = (w.pts[i][1] + w.pts[i + 1][1]) / 2;
      const d = (mx - ccx) * (mx - ccx) + (mz - ccz) * (mz - ccz);
      if (d < bestD) { bestD = d; best = i; }
    }
    if (best < 0) continue;
    const [ax, az] = w.pts[best];
    const [bx, bz] = w.pts[best + 1];
    let dx = bx - ax, dz = bz - az;
    const len = Math.hypot(dx, dz);
    if (len < 1e-9) continue;
    dx /= len; dz /= len;
    cuts.push({
      cx: (ax + bx) / 2, cz: (az + bz) / 2, dx, dz,
      halfW: passageWidthM(w.props) / 2, halfLen, props: w.props,
    });
  }
  return cuts;
}

// the cutout corridor as a rectangle polygon (local coords), e.g. to keep the
// ground layer inside the passage
export function cutoutRect(c) {
  const nx = -c.dz, nz = c.dx;
  const hl = c.halfLen, hw = c.halfW;
  return [
    [c.cx + c.dx * hl + nx * hw, c.cz + c.dz * hl + nz * hw],
    [c.cx + c.dx * hl - nx * hw, c.cz + c.dz * hl - nz * hw],
    [c.cx - c.dx * hl - nx * hw, c.cz - c.dz * hl - nz * hw],
    [c.cx - c.dx * hl + nx * hw, c.cz - c.dz * hl + nz * hw],
  ];
}

export function buildPolygonGeometry(feature, assign, opts) {
  const rings = ringsOf(feature);
  if (!rings.length) return null;
  const props = feature.properties;
  const isBridge = props['man_made'] === 'bridge';
  const ring = projectRing(rings[0]);
  const contour = ring.slice(0, ring[0][0] === ring[ring.length - 1][0] && ring[0][1] === ring[ring.length - 1][1] ? ring.length - 1 : ring.length);
  const pts = contour.map(([x, z]) => new THREE.Vector2(x, z));
  const isL1 = String(props.layer) === '1';
  const ramp = !isBridge && !isL1 && opts.bridgePolys && opts.dgmAt && opts.domWindowMedianAt
    ? areaIsRamp(contour, props, opts.dgmAt, opts.domWindowMedianAt, opts.bridgePolys)
      || (opts.domAt && opts.domGrid
        ? areaOnDom(contour, props, opts.dgmAt, opts.domAt, opts.domGrid, opts.maskFn, opts.bridgePolys)
        : false)
    : false;
  const areaMed = opts.areaMedian && (isBridge || isL1 || ramp) ? opts.areaMedian(contour) : null;
  const heights = contour.map(([x, z]) => {
    const [sx, sz] = insetSamplePoint(x, z, contour);
    return assign(x + ORIGIN[0], ORIGIN[1] - z, feature.properties, [sx + ORIGIN[0], ORIGIN[1] - sz], areaMed, 'area', false, ramp);
  });
  const tris = THREE.ShapeUtils.triangulateShape(pts, []);
  const positions = [];
  const colors = [];
  const uvs = [];
  const offset = isBridge ? 0 : AREA_OFFSET;
  contour.forEach(([x, z], i) => {
    const a = heights[i];
    positions.push(x, a.height + offset, z);
    uvs.push(x / TEX_SCALE, z / TEX_SCALE);
    const c = opts.colorFor(a);
    colors.push(c[0], c[1], c[2]);
  });
  const index = tris.flat();
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  geo.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));
  geo.setAttribute('uv', new THREE.Float32BufferAttribute(uvs, 2));
  geo.setIndex(index);
  if (isBridge) {
    const wallPos = [];
    const wallCol = [];
    const wallUv = [];
    const wallIdx = [];
    const base = 0;
    for (let i = 0; i < contour.length; i++) {
      const j = (i + 1) % contour.length;
      const [xi, zi] = contour[i];
      const [xj, zj] = contour[j];
      const ai = heights[i];
      const aj = heights[j];
      const h0 = ai.height + offset;
      const h1 = aj.height + offset;
      const g0 = Math.max(ai.dgm, h0 - WALL_DROP);
      const g1 = Math.max(aj.dgm, h1 - WALL_DROP);
      wallPos.push(xi, h0, zi, xj, h1, zj, xj, g1, zj, xi, g0, zi);
      wallUv.push(xi / TEX_SCALE, zi / TEX_SCALE, xj / TEX_SCALE, zj / TEX_SCALE,
                  xj / TEX_SCALE, zj / TEX_SCALE, xi / TEX_SCALE, zi / TEX_SCALE);
      const ci = opts.colorFor(ai);
      const cj = opts.colorFor(aj);
      wallCol.push(...ci, ...cj, ...cj, ...ci);
      const b = base + i * 4;
      wallIdx.push(b, b + 1, b + 2, b, b + 2, b + 3);
    }
    const wallGeo = new THREE.BufferGeometry();
    wallGeo.setAttribute('position', new THREE.Float32BufferAttribute(wallPos, 3));
    wallGeo.setAttribute('color', new THREE.Float32BufferAttribute(wallCol, 3));
    wallGeo.setAttribute('uv', new THREE.Float32BufferAttribute(wallUv, 2));
    wallGeo.setIndex(wallIdx);
    return [geo, wallGeo];
  }
  return [geo];
}

export function buildLineGeometry(feature, assign, opts) {
  const g = feature.geometry;
  if (g.type !== 'LineString') return null;
  const pts = g.coordinates.map(([lon, lat]) => {
    const [e, n] = wgs84ToUtm33(lat, lon);
    return [e - ORIGIN[0], ORIGIN[1] - n];
  });
  if (pts.length < 2) return null;
  const w = lineWidth(feature.properties) / 2;
  const ramp = opts.bridgePolys && opts.dgmAt && opts.domWindowMedianAt
    ? lineIsRamp(pts, feature.properties, opts.dgmAt, opts.domWindowMedianAt, opts.bridgePolys)
    : false;
  const positions = [];
  const colors = [];
  const uvs = [];
  const index = [];
  const hts = pts.map(([x, z]) => assign(x + ORIGIN[0], ORIGIN[1] - z, feature.properties, null, null, 'line', ramp));
  pts.forEach(([x, z], i) => {
    const a = hts[i];
    const [px, pz] = i === 0 ? [pts[1][0] - x, pts[1][1] - z] : [x - pts[i - 1][0], z - pts[i - 1][1]];
    const len = Math.hypot(px, pz) || 1;
    const nx = (-pz / len) * w;
    const nz = (px / len) * w;
    const y = a.height + LINE_OFFSET;
    positions.push(x + nx, y, z + nz, x - nx, y, z - nz);
    uvs.push(x / TEX_SCALE, z / TEX_SCALE, x / TEX_SCALE, z / TEX_SCALE);
    const c = opts.colorFor(a);
    colors.push(c[0], c[1], c[2], c[0], c[1], c[2]);
    if (i > 0) {
      const b = (i - 1) * 2;
      index.push(b, b + 1, b + 2, b + 1, b + 3, b + 2);
    }
  });
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  geo.setAttribute('color', new THREE.Float32BufferAttribute(colors, 3));
  geo.setAttribute('uv', new THREE.Float32BufferAttribute(uvs, 2));
  geo.setIndex(index);
  return [geo];
}

export const GROUND_OFFSET = 0.15; // ground layer sits this far below every feature -> no z-fighting

export function rasterizePolysMask(h, polysLocal, clearPolys = []) {
  // Uint8 grid, 1 where a cell center lies inside any polygon (building
  // footprints); cells inside clearPolys (building-passage corridors) are
  // cleared again so the ground layer stays inside the passage
  const nc = h.ncols, nr = h.nrows, cs = h.cellsize;
  const mask = new Uint8Array(nc * nr);
  const ox = h.origin_x - ORIGIN[0];
  const oz = ORIGIN[1] - h.origin_y;
  const fill = (poly, v) => {
    let minx = Infinity, maxx = -Infinity, minz = Infinity, maxz = -Infinity;
    for (const [x, z] of poly) {
      if (x < minx) minx = x; if (x > maxx) maxx = x;
      if (z < minz) minz = z; if (z > maxz) maxz = z;
    }
    const col0 = Math.max(0, Math.floor((minx - ox) / cs));
    const col1 = Math.min(nc - 1, Math.ceil((maxx - ox) / cs));
    const row0 = Math.max(0, Math.floor((oz - maxz) / cs - 0.5));
    const row1 = Math.min(nr - 1, Math.ceil((oz - minz) / cs - 0.5) + 1);
    for (let row = row0; row <= row1; row++) {
      const z = oz - (row + 0.5) * cs;
      for (let col = col0; col <= col1; col++) {
        if (pointInPoly(ox + (col + 0.5) * cs, z, poly)) mask[row * nc + col] = v;
      }
    }
  };
  for (const poly of polysLocal) fill(poly, 1);
  for (const poly of clearPolys) fill(poly, 0);
  return mask;
}

// per-cell minimum rendered feature height (Infinity where no feature): the
// ground layer is clamped to sit below every feature, so a road/rail running in
// a cutting (DGM below the protected DOM surface) is never covered by ground.
// If roadGround (Uint8Array, same size as the grid) is passed, it is filled with
// 1 on cells of road areas that are neither on nor below a bridge (not
// bridge/layer=1/ramp/viaduct, not inside the bridge mask, layer >= 0): there
// the ground must not be lower than the dom-filtered grid, so a ground-level
// road area on a slope never looks like a ramp
export function buildFeatureHeightGrid(h, features, assign, opts, roadGround = null) {
  const nc = h.ncols, nr = h.nrows, cs = h.cellsize;
  const fh = new Float32Array(nc * nr).fill(Infinity);
  const stamp = (e, n, hv, r) => {
    const c0 = Math.max(0, Math.floor((e - r - h.origin_x) / cs - 0.5));
    const c1 = Math.min(nc - 1, Math.ceil((e + r - h.origin_x) / cs - 0.5));
    const r0 = Math.max(0, Math.floor((n - r - h.origin_y) / cs - 0.5));
    const r1 = Math.min(nr - 1, Math.ceil((n + r - h.origin_y) / cs - 0.5));
    for (let row = r0; row <= r1; row++) {
      const nn = h.origin_y + (row + 0.5) * cs;
      for (let col = c0; col <= c1; col++) {
        const ee = h.origin_x + (col + 0.5) * cs;
        if (Math.hypot(ee - e, nn - n) <= r) {
          const i = row * nc + col;
          if (hv < fh[i]) fh[i] = hv;
        }
      }
    }
  };
  for (const f of features) {
    const p = f.properties;
    if (!renderable(p)) continue;
    const isArea = 'area:highway' in p || p['man_made'] === 'bridge' || ('railway' in p && f.geometry.type === 'Polygon');
    const isLine = ('highway' in p || 'railway' in p) && f.geometry.type === 'LineString';
    if (!isArea && !isLine) continue;
    const kind = isLine ? 'line' : 'area';
    const coords = f.geometry.type === 'LineString' ? f.geometry.coordinates
      : (f.geometry.type === 'Polygon' ? f.geometry.coordinates[0]
      : (f.geometry.geometries || []).filter(g => g.type === 'Polygon').flatMap(g => g.coordinates[0]));
    const r = isLine ? (isBuildingPassage(p) ? passageWidthM(p) : lineWidth(p)) / 2 + 1.5 : 2.0;
    // mirror buildPolygonGeometry: same ramp detection + inset sample points
    const isBridge = p['man_made'] === 'bridge';
    const isL1 = String(p.layer) === '1';
    let ring = null, contour = null, ramp = false, am = null;
    if (isArea) {
      ring = ringOf(f);
      contour = ring.slice(0, ring[0][0] === ring[ring.length - 1][0] && ring[0][1] === ring[ring.length - 1][1] ? ring.length - 1 : ring.length);
      ramp = !isBridge && !isL1 && opts.bridgePolys && opts.dgmAt && opts.domWindowMedianAt
        ? areaIsRamp(contour, p, opts.dgmAt, opts.domWindowMedianAt, opts.bridgePolys)
          || (opts.domAt && opts.domGrid
            ? areaOnDom(contour, p, opts.dgmAt, opts.domAt, opts.domGrid, opts.maskFn, opts.bridgePolys)
            : false)
        : false;
      am = (isBridge || isL1 || ramp) && opts.areaMedian ? opts.areaMedian(contour) : null;
    }
    const heights = [];
    const heightsOn = []; // on-structure (elevated) vertex heights only
    const ptsEn = coords.map(([lon, lat]) => wgs84ToUtm33(lat, lon));
    for (let i = 0; i < ptsEn.length; i++) {
      const [e, n] = ptsEn[i];
      let a;
      if (isArea) {
        const [sx, sz] = insetSamplePoint(e - ORIGIN[0], ORIGIN[1] - n, contour);
        a = assign(e, n, p, [sx + ORIGIN[0], ORIGIN[1] - sz], am, 'area', false, ramp);
      } else {
        a = assign(e, n, p, null, null, 'line');
      }
      if (a && Number.isFinite(a.height)) {
        heights.push(a.height);
        if (a.onBridge) heightsOn.push(a.height);
        if (isLine) stamp(e, n, a.height, r);
      }
      // walk along the segment so midpoints of long segments are stamped too
      if (isLine && i + 1 < ptsEn.length) {
        const [e1, n1] = ptsEn[i + 1];
        const segLen = Math.hypot(e1 - e, n1 - n);
        const steps = Math.max(1, Math.ceil(segLen / 2));
        for (let s = 1; s < steps; s++) {
          const ee = e + (e1 - e) * s / steps;
          const nn = n + (n1 - n) * s / steps;
          const aa = assign(ee, nn, p, null, null, 'line');
          if (aa && Number.isFinite(aa.height)) stamp(ee, nn, aa.height, r);
        }
      }
    }
    if (isArea && heights.length) {
      // fill the footprint with the minimum ON-STRUCTURE vertex height when the
      // area is elevated (viaduct/ramp): under-bridge vertices sit at the canyon
      // and must not drag the ground down under the elevated part (the canyon
      // overwrite already keeps the ground below the under-bridge part)
      const ring = ringOf(f);
      const hmin = heightsOn.length ? Math.min(...heightsOn) : Math.min(...heights);
      const layerNum = Number(p.layer);
      const groundArea = !isBridge && !isL1 && !ramp && !(Number.isFinite(layerNum) && layerNum < 0);
      const xs = ring.map(q => q[0] + ORIGIN[0]), zs = ring.map(q => q[1]);
      const c0 = Math.max(0, Math.floor((Math.min(...xs) - h.origin_x) / cs - 0.5));
      const c1 = Math.min(nc - 1, Math.ceil((Math.max(...xs) - h.origin_x) / cs - 0.5));
      const r0 = Math.max(0, Math.floor((ORIGIN[1] - Math.max(...zs) - h.origin_y) / cs - 0.5));
      const r1 = Math.min(nr - 1, Math.ceil((ORIGIN[1] - Math.min(...zs) - h.origin_y) / cs - 0.5));
      for (let row = r0; row <= r1; row++) {
        const n = h.origin_y + (row + 0.5) * cs;
        for (let col = c0; col <= c1; col++) {
          const e = h.origin_x + (col + 0.5) * cs;
          if (pointInPoly(e - ORIGIN[0], ORIGIN[1] - n, ring)
              || distToPolyEdges(e - ORIGIN[0], ORIGIN[1] - n, ring) <= 1.5) {
            const i = row * nc + col;
            if (hmin < fh[i]) fh[i] = hmin;
            // road area not on/below a bridge: the ground keeps the dom-filtered
            // level here (see buildGroundMesh)
            if (roadGround && groundArea && opts.bridgePolys
                && !inBridgeMask(e - ORIGIN[0], ORIGIN[1] - n, opts.bridgePolys)) {
              roadGround[i] = 1;
            }
          }
        }
      }
    }
  }
  return fh;
}

function ringOf(f) {
  return projectRing(ringsOf(f)[0]);
}

// per-cell ground heights of the ground layer (BEFORE the GROUND_OFFSET):
// g is the DOM-FILTERED grid (domf) clamped below every rendered feature
// (featH - 0.3), gMin is g with a 3x3 minimum filter. domf already is the DGM
// on plain ground and keeps the DOM on elevated surfaces (viaducts, ramps,
// embankments), while bridge-footprint cells were overwritten with the
// canyon-filled DGM by the caller - under bridges the ground therefore stays at
// the interpolated ground level, not the deck.
// roadGround (from buildFeatureHeightGrid) marks cells of road areas that are
// neither on nor below a bridge: there the ground level must NOT be lower than
// the dom-filtered grid (a ground-level road area on a slope must not look
// like a ramp), so the per-feature clamp is skipped and the 3x3 min filter may
// not pull the cell below domf + GROUND_OFFSET (features on it render
// >= domf + 0.3, so still no z-fighting).
// Exported separately so building bases can follow the exact same surface
// (see ringBoundaryMinGridHeight).
export function groundHeightGrid(domfGrid, featH = null, roadGround = null) {
  const h = domfGrid.header;
  const nc = h.ncols, nr = h.nrows;
  const nodata = h.nodata;
  const fvals = domfGrid.values;
  const g = new Float32Array(nc * nr);
  for (let i = 0; i < nc * nr; i++) {
    const f = fvals[i];
    if (f === nodata) { g[i] = 0; continue; }
    if (roadGround && roadGround[i]) { g[i] = f; continue; }
    g[i] = featH && featH[i] - 0.3 < f ? featH[i] - 0.3 : f;
  }
  const gMin = new Float32Array(g);
  for (let row = 0; row < nr; row++) {
    for (let col = 0; col < nc; col++) {
      const i = row * nc + col;
      let m = g[i];
      for (let dr = -1; dr <= 1; dr++) {
        for (let dc = -1; dc <= 1; dc++) {
          const rr = row + dr, cc = col + dc;
          if (rr >= 0 && rr < nr && cc >= 0 && cc < nc && g[rr * nc + cc] < m) m = g[rr * nc + cc];
        }
      }
      gMin[i] = m;
    }
  }
  if (roadGround) {
    for (let i = 0; i < nc * nr; i++) {
      if (roadGround[i] && fvals[i] !== nodata && gMin[i] < fvals[i] + GROUND_OFFSET) gMin[i] = fvals[i] + GROUND_OFFSET;
    }
  }
  return { g, gMin };
}

export function buildGroundMesh(domfGrid, buildingMask, featH = null, roadGround = null) {
  // Virtual placeholder ground from the DOM-FILTERED grid (domf), with a 3x3
  // minimum filter, minus GROUND_OFFSET, so it sits strictly below every OSM
  // feature -> no occlusion, no z-fighting. The mesh is coarse (step 2) over
  // the big region grid but adaptively subdivided to full resolution where a
  // quad's interior dips below its corners (cuttings) or where it touches a
  // building footprint (cell-resolution cutout).
  const h = domfGrid.header;
  const nc = h.ncols, nr = h.nrows, cs = h.cellsize;
  const ox = h.origin_x - ORIGIN[0];
  const oz = ORIGIN[1] - h.origin_y;
  const { g, gMin } = groundHeightGrid(domfGrid, featH, roadGround);
  // building cutout mask, eroded by one cell: the cutout follows the footprint
  // eroded by ~1 cell, so the ground reaches under the building walls (the walls
  // hide the <=1-cell overlap). Cutting out every boundary cell instead left a
  // thin slit of missing ground (holes) along the footprint edges, so the ground
  // never touched the walls
  let cutMask = buildingMask;
  if (buildingMask) {
    cutMask = new Uint8Array(buildingMask);
    for (let row = 0; row < nr; row++) {
      for (let col = 0; col < nc; col++) {
        const i = row * nc + col;
        if (!buildingMask[i]) continue;
        for (let dr = -1; dr <= 1; dr++) {
          for (let dc = -1; dc <= 1; dc++) {
            if (!dr && !dc) continue;
            const rr = row + dr, cc = col + dc;
            if (rr < 0 || rr >= nr || cc < 0 || cc >= nc || !buildingMask[rr * nc + cc]) { cutMask[i] = 0; dr = 2; break; }
          }
        }
      }
    }
  }
  const step = nc * nr > 1000000 ? 2 : 1; // coarser mesh over the big region grid
  // adaptive resolution: a coarse quad whose interior dips > DIP below its
  // corners (a cutting/trench the coarse mesh would bridge over, burying the
  // road/rail running in it) is subdivided to full resolution
  const DIP = 0.3;
  const vid = new Int32Array(nc * nr).fill(-1);
  const pos = [];
  const colArr = [];
  let seed = 7;
  const rnd = () => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed / 0x7fffffff; };
  const emitVertex = (row, col) => {
    const i = row * nc + col;
    if (vid[i] !== -1) return vid[i];
    const id = pos.length / 3;
    vid[i] = id;
    pos.push(ox + (col + 0.5) * cs, gMin[i] - GROUND_OFFSET, oz - (row + 0.5) * cs);
    const s = 0.85 + 0.3 * rnd();
    colArr.push(0.23 * s, 0.40 * s, 0.17 * s);   // generic placeholder grass
    return id;
  };
  // building cutout: true if any cell of the (row..row+drs, col..col+dcs) block
  // is inside a building footprint. Coarse blocks only use it to decide whether
  // to subdivide; the fine quads then drop exactly their own masked cell, so the
  // cutout edge follows the footprint at cell resolution instead of removing
  // whole coarse blocks (which left holes/moats around buildings)
  const blockMasked = (row, col, drs, dcs) => {
    if (!cutMask) return false;
    for (let dr = 0; dr <= drs; dr++) {
      for (let dc = 0; dc <= dcs; dc++) {
        if (cutMask[(row + dr) * nc + col + dc]) return true;
      }
    }
    return false;
  };
  const index = [];
  for (let row = 0; row < nr; row += step) {
    const row1 = Math.min(row + step, nr - 1); // clamp: cover the last row/col too
    for (let col = 0; col < nc; col += step) {
      const col1 = Math.min(col + step, nc - 1);
      if (row1 === row || col1 === col) continue; // degenerate edge block (the clamped neighbor covers it)
      const drs = row1 - row, dcs = col1 - col;
      // building cutout at CELL resolution: a coarse block that touches the mask
      // is subdivided into fine quads and only the fine quads on masked cells are
      // dropped - dropping the whole coarse block left a 1-2 cell wide hole (moat)
      // around every building, so the ground never touched the building walls
      const maskedHit = blockMasked(row, col, drs, dcs);
      if (maskedHit && drs <= 1 && dcs <= 1) continue; // already full resolution: cut out
      const a = emitVertex(row, col);
      const b = emitVertex(row, col1);
      const c = emitVertex(row1, col);
      const d = emitVertex(row1, col1);
      // dip test on the RAW grid (not gMin): subdivide when an interior cell sits
      // > DIP below the bilinear surface of the 4 corners - i.e. the coarse mesh
      // would bridge over a narrow cutting and bury the road/rail in it
      const g00 = g[row * nc + col];
      const g01 = g[row * nc + col1];
      const g10 = g[row1 * nc + col];
      const g11 = g[row1 * nc + col1];
      let needFine = false;
      for (let dr = 0; dr <= drs && !needFine; dr++) {
        for (let dc = 0; dc <= dcs && !needFine; dc++) {
          if ((dr === 0 || dr === drs) && (dc === 0 || dc === dcs)) continue; // corner
          const u = dr / drs, v = dc / dcs;
          const bil = g00 * (1 - u) * (1 - v) + g01 * (1 - u) * v + g10 * u * (1 - v) + g11 * u * v;
          if (g[(row + dr) * nc + col + dc] < bil - DIP) needFine = true;
        }
      }
      if ((needFine || maskedHit) && (drs > 1 || dcs > 1)) {
        // subdivide this quad block into drs x dcs fine (1-cell) quads
        const v = [];
        for (let dr = 0; dr <= drs; dr++) {
          v[dr] = [];
          for (let dc = 0; dc <= dcs; dc++) v[dr][dc] = emitVertex(row + dr, col + dc);
        }
        for (let dr = 0; dr < drs; dr++) {
          for (let dc = 0; dc < dcs; dc++) {
            if (blockMasked(row + dr, col + dc, 0, 0)) continue; // building cutout: drop only this fine quad
            index.push(v[dr][dc], v[dr][dc + 1], v[dr + 1][dc],
                       v[dr][dc + 1], v[dr + 1][dc + 1], v[dr + 1][dc]);
          }
        }
      } else {
        index.push(a, b, c, b, d, c);
      }
    }
  }
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(pos), 3));
  geo.setAttribute('color', new THREE.BufferAttribute(new Float32Array(colArr), 3));
  geo.setIndex(index);
  geo.computeVertexNormals();
  return geo;
}

// Sutherland-Hodgman: keep the half-plane dot(q - p, n) <= 0
function clipHalfplane(poly, px, pz, nx, nz) {
  const out = [];
  const n = poly.length;
  if (!n) return out;
  let prev = poly[n - 1];
  let prevD = (prev[0] - px) * nx + (prev[1] - pz) * nz;
  for (let i = 0; i < n; i++) {
    const cur = poly[i];
    const curD = (cur[0] - px) * nx + (cur[1] - pz) * nz;
    const prevIn = prevD <= 1e-9, curIn = curD <= 1e-9;
    if (curIn !== prevIn) {
      const t = prevD / (prevD - curD);
      out.push([prev[0] + (cur[0] - prev[0]) * t, prev[1] + (cur[1] - prev[1]) * t]);
    }
    if (curIn) out.push(cur);
    prev = cur; prevD = curD;
  }
  return out;
}

// if the edge a-b lies on one of the piece's cut lines, return that cut's top
function edgeCutTop(cuts, a, b) {
  for (const c of cuts) {
    if (Math.abs((a[0] - c.px) * c.nx + (a[1] - c.pz) * c.nz) <= 1e-6
        && Math.abs((b[0] - c.px) * c.nx + (b[1] - c.pz) * c.nz) <= 1e-6) return c.top;
  }
  return null;
}

export function buildBuildingGeometry(ringLocal, roofH, baseH, cutouts = [], hover = false) {
  // extruded OSM building: flat roof at the DOM-derived height, walls down to the
  // ground. cutouts (tunnel=building_passage): a passage-shaped hole from ground
  // level (baseH) up to cut.top, running along the way tangent (cut.dx/cut.dz)
  // with half-width cut.halfW. The footprint is split along each corridor into
  // side pieces (solid base..roof; on the cut edges the walls stop at the
  // passage top) plus a lintel piece over the corridor (solid top..roof; its
  // underside is the passage ceiling).
  // hover=true (building=roof): a hovering slab - no cutouts, and the piece
  // bottom is a 0.25 m skirt under the roof instead of baseH, so the roof
  // hovers over the layer below (ground if there are no other features)
  if (hover) cutouts = [];
  let contour = ringLocal;
  if (contour.length > 1 && contour[0][0] === contour[contour.length - 1][0]
      && contour[0][1] === contour[contour.length - 1][1]) contour = contour.slice(0, -1);
  let pieces = [{ poly: contour, bottom: hover ? roofH - 0.25 : baseH, cuts: [] }];
  for (const c of cutouts) {
    const top = Math.min(c.top, roofH);
    if (top <= baseH + 1e-6) continue;
    const nx = -c.dz, nz = c.dx;
    const pA = [c.cx + nx * c.halfW, c.cz + nz * c.halfW]; // corridor line dot(q-c,n) = +halfW
    const pB = [c.cx - nx * c.halfW, c.cz - nz * c.halfW]; // corridor line dot(q-c,n) = -halfW
    const cutA = { px: pA[0], pz: pA[1], nx: -nx, nz: -nz, top };
    const cutB = { px: pB[0], pz: pB[1], nx, nz, top };
    const next = [];
    for (const piece of pieces) {
      const L = clipHalfplane(piece.poly, pA[0], pA[1], -nx, -nz); // keep dot(q-c,n) >= halfW
      const R = clipHalfplane(piece.poly, pB[0], pB[1], nx, nz);    // keep dot(q-c,n) <= -halfW
      const M = clipHalfplane(clipHalfplane(piece.poly, pA[0], pA[1], nx, nz), pB[0], pB[1], -nx, -nz); // the corridor strip
      if (L.length >= 3) next.push({ poly: L, bottom: piece.bottom, cuts: [...piece.cuts, cutA] });
      if (R.length >= 3) next.push({ poly: R, bottom: piece.bottom, cuts: [...piece.cuts, cutB] });
      if (M.length >= 3 && top < roofH - 1e-6) {
        next.push({ poly: M, bottom: Math.max(piece.bottom, top), cuts: [...piece.cuts, cutA, cutB] });
      }
      // top >= roofH: the passage is open to the roof, no lintel piece
    }
    pieces = next;

  }
  const topPos = [], topCol = [], topIdx = [];
  const ceilPos = [], ceilCol = [], ceilIdx = [];
  const wallPos = [], wallCol = [], wallIdx = [];
  let tBase = 0, cBase = 0, wBase = 0;
  for (const piece of pieces) {
    const pts = piece.poly.map(([x, z]) => new THREE.Vector2(x, z));
    const tris = THREE.ShapeUtils.triangulateShape(pts, []);
    const hasCeil = piece.bottom > baseH + 1e-6;
    for (const [x, z] of piece.poly) {
      topPos.push(x, roofH + 0.02, z);
      topCol.push(0.62, 0.60, 0.58);
      if (hasCeil) {
        ceilPos.push(x, piece.bottom, z);
        ceilCol.push(0.45, 0.43, 0.41);
      }
    }
    for (const t of tris) {
      topIdx.push(tBase + t[0], tBase + t[1], tBase + t[2]);
      if (hasCeil) ceilIdx.push(cBase + t[0], cBase + t[1], cBase + t[2]);
    }
    tBase += piece.poly.length;
    if (hasCeil) cBase += piece.poly.length;
    const n = piece.poly.length;
    for (let i = 0; i < n; i++) {
      const j = (i + 1) % n;
      const a = piece.poly[i], b = piece.poly[j];
      const ct = edgeCutTop(piece.cuts, a, b);
      let wTop = roofH;
      if (ct !== null && piece.bottom < ct) wTop = ct;
      const wBot = piece.bottom;
      wallPos.push(a[0], wTop, a[1], b[0], wTop, b[1], b[0], wBot, b[1], a[0], wBot, a[1]);
      for (let k = 0; k < 4; k++) wallCol.push(0.45, 0.43, 0.41);
      wallIdx.push(wBase, wBase + 1, wBase + 2, wBase, wBase + 2, wBase + 3);
      wBase += 4;
    }
  }
  const topGeo = new THREE.BufferGeometry();
  topGeo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(topPos), 3));
  topGeo.setAttribute('color', new THREE.BufferAttribute(new Float32Array(topCol), 3));
  topGeo.setIndex(topIdx);
  topGeo.computeVertexNormals();
  const wallGeo = new THREE.BufferGeometry();
  wallGeo.setAttribute('position', new THREE.Float32BufferAttribute(wallPos, 3));
  wallGeo.setAttribute('color', new THREE.Float32BufferAttribute(wallCol, 3));
  wallGeo.setIndex(wallIdx);
  wallGeo.computeVertexNormals();
  const out = [topGeo, wallGeo];
  if (ceilIdx.length) {
    const ceilGeo = new THREE.BufferGeometry();
    ceilGeo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(ceilPos), 3));
    ceilGeo.setAttribute('color', new THREE.BufferAttribute(new Float32Array(ceilCol), 3));
    ceilGeo.setIndex(ceilIdx);
    ceilGeo.computeVertexNormals();
    out.push(ceilGeo);
  }
  return out;
}
