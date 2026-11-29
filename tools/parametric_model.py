"""Parametric 3D model fitted to OSM + DGM/DOM (see docs/parametric-model.md).

Builds a scene of primitives (buildings, streets, junctions, railways, bridges,
ramps, viaducts) whose heights are fitted to the elevation rasters by robust
per-primitive statistics (medians over inset interior cells, OSM lamp/tree cells
excluded). No CNN, no preprocessing of the elevation data: the DGM is the base
layer, the DOM only enters through medians, so isolated object pixels (lamps,
trees, cars) can never move a fitted parameter.

Usage:
    python3 tools/parametric_model.py            # region grids -> data/parametric_scene.json
    python3 tools/parametric_model.py window     # 600x600 bridge window -> data/parametric_scene_window.json

Stdlib only. Grids are loaded as array('f') (28 MB each for the region).
"""
import json
import math
import os
import sys
from array import array

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import heightfield as hf
from heightfield import (
    point_in_poly, dist_to_poly_edges, project_ring, geojson_rings, dedupe_areas,
    sample, dom_window_median, area_inset_dom_median, area_elevated, local_std3,
    VEHICULAR, BRIDGE_BUFFER, TOUCH_RADIUS, RAMP_RADIUS,
    STRUCT_DIFF, BRIDGE_E, BRIDGE_N,
)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')

RAILWAY_RENDER = {'rail', 'light_rail', 'tram'}
RAILWAY_WIDTH_M = {'rail': 2.5, 'light_rail': 3.0, 'tram': 3.0}
ROAD_WIDTH_M = {
    'motorway': 12.0, 'trunk': 10.0, 'primary': 10.0, 'secondary': 8.0,
    'tertiary': 7.0, 'residential': 6.5, 'living_street': 6.0, 'unclassified': 6.5,
    'road': 6.5, 'service': 4.0, 'footway': 2.0, 'cycleway': 2.0, 'path': 1.5,
    'pedestrian': 4.0, 'steps': 1.5, 'track': 4.0,
}
LOW_TYPE_HEIGHT_M = {'garage': 3.0, 'garages': 3.0, 'shed': 2.5, 'shelter': 2.5}
MIN_ROOF_M = 3.0
# roof:shape -> parametric roof class. Berlin roofs are mostly untagged (=> flat);
# saltbox/skillion/gambrel are approximated as gabled, hipped/mansard/dome as
# pyramidal.
ROOF_SHAPE_MAP = {
    'gabled': 'gabled', 'saltbox': 'gabled', 'double_saltbox': 'gabled',
    'quadruple_saltbox': 'gabled', 'skillion': 'gabled', 'gambrel': 'gabled',
    'hipped': 'pyramidal', 'side_hipped': 'pyramidal', 'pyramidal': 'pyramidal',
    'mansard': 'pyramidal', 'dome': 'pyramidal', 'round': 'pyramidal',
}
ROOF_PITCH_FACTOR = 0.35   # roof height ~= 0.35 x shorter footprint side (pitch ~35 deg)
ROOF_HEIGHT_MIN_M = 1.5
ROOF_HEIGHT_MAX_M = 8.0
VIADUCT_DIFF_M = 1.0       # median masked DOM-DGM along the line for a viaduct
VIADUCT_FRAC = 0.6         # fraction of samples that must be elevated
VIADUCT_STD_M = 0.8        # median 3x3 local DOM std: a real viaduct deck is a flat
                           # plateau (std ~0.05), tree canopy is bumpy (std > 2)
PIER_SPACING_M = 15.0
INSET_M = 2.0              # interior inset for polygon medians
# Deck (superstructure) thickness model, from bridge-design practice: solid RC
# slab bridges run ~span/15..span/25 (0.6-1.1 m for 10-20 m), composite steel/
# concrete highway decks are ~1.1-1.2 m total (250 mm slab + ~900 mm girder,
# girder depth ~span/25..span/32), box girders ~span/15..span/20 (1.5-2.5 m for
# 30-40 m). We take the crossed gap (shorter bbox side of the deck ring) as the
# span and use span/15, clamped to [0.8, 2.5] m.
DECK_SPAN_RATIO = 15.0
DECK_MIN_M = 0.8
DECK_MAX_M = 2.5
UNDER_CLEARANCE_M = 5.0    # a line vertex this deep inside a bridge footprint means
                           # the road passes under the deck, not onto it


def load_grid_arr(name):
    """(header, array('f')) grid - 4 bytes/cell, so the 7.1 M-cell region grids
    stay at 28 MB instead of a multi-hundred-MB python float list."""
    with open(os.path.join(DATA, f'{name}.json'), encoding='utf-8') as f:
        header = json.load(f)
    vals = array('f')
    with open(os.path.join(DATA, f'{name}.bin'), 'rb') as f:
        vals.frombytes(f.read())
    assert len(vals) == header['ncols'] * header['nrows'], name
    return header, vals


def load_json(name):
    with open(os.path.join(DATA, name), encoding='utf-8') as f:
        return json.load(f)


def median(vals):
    if not vals:
        return None
    vals = sorted(vals)
    return vals[len(vals) // 2]


def in_grid(h, e, n):
    return (h['origin_x'] <= e < h['origin_x'] + h['ncols'] * h['cellsize']
            and h['origin_y'] <= n < h['origin_y'] + h['nrows'] * h['cellsize'])


def sample_opt(grid, e, n):
    """Bilinear sample, None outside the grid (sample() clamps to the edge, which
    would fake elevations for features outside the raster window)."""
    h = grid[0]
    if not in_grid(h, e, n):
        return None
    return sample(grid, e, n)


def renderable(props):
    """Same visibility filter as the viewer (src/osm3d.js): no tunnels except
    building_passage, no private ways, only rail/light_rail/tram railways, no
    service roads, footways only with a footway=* tag."""
    passage = props.get('tunnel') == 'building_passage'
    if props.get('tunnel') and props.get('tunnel') != 'no' and not passage:
        return False
    if props.get('access') == 'private':
        return False
    if props.get('indoor'):
        return False
    if props.get('railway') and props.get('railway') not in RAILWAY_RENDER:
        return False
    if not passage and props.get('highway') == 'service':
        return False
    if not passage and props.get('highway') == 'footway' and not props.get('footway'):
        return False
    return True


def neg_layer(props):
    try:
        return props.get('layer') is not None and float(props.get('layer')) < 0
    except (TypeError, ValueError):
        return False


def build_object_mask(h, objects):
    """OSM lamp/tree exclusion mask only (no DOM-derived crown growth, no learned
    mask): the model regulates the DOM by median statistics, this mask just keeps
    known OSM point objects out of those medians."""
    mask = bytearray(h['ncols'] * h['nrows'])
    for f in objects['features']:
        props = f['properties']
        r = hf.object_radius(props)
        g = f['geometry']
        if g['type'] == 'Point':
            lon, lat = g['coordinates']
            e, n = hf.wgs84_to_utm33(lat, lon)
            hf._mark_circle(mask, h, e, n, r)
        else:
            pts = [hf.wgs84_to_utm33(lat, lon) for lon, lat in g['coordinates']]
            for (e0, n0), (e1, n1) in zip(pts, pts[1:]):
                steps = max(1, int(math.hypot(e1 - e0, n1 - n0)))
                for s in range(steps + 1):
                    hf._mark_circle(mask, h, e0 + (e1 - e0) * s / steps,
                                    n0 + (n1 - n0) * s / steps, r)
    return mask


class BridgeIndex:
    """Bridge polygons with bboxes for cheap distance/in-polygon pre-checks."""

    def __init__(self, polys):
        self.polys = polys
        self.bbox = []
        for p in polys:
            xs = [q[0] for q in p]
            ys = [q[1] for q in p]
            self.bbox.append((min(xs), min(ys), max(xs), max(ys)))

    def dist_outline(self, x, y, radius):
        best = float('inf')
        for poly, (x0, y0, x1, y1) in zip(self.polys, self.bbox):
            if x < x0 - radius or x > x1 + radius or y < y0 - radius or y > y1 + radius:
                continue
            best = min(best, dist_to_poly_edges(x, y, poly))
        return best

    def contains(self, x, y, buffer_m=BRIDGE_BUFFER):
        for poly, (x0, y0, x1, y1) in zip(self.polys, self.bbox):
            if x < x0 - buffer_m or x > x1 + buffer_m or y < y0 - buffer_m or y > y1 + buffer_m:
                continue
            if point_in_poly(x, y, poly) or dist_to_poly_edges(x, y, poly) <= buffer_m:
                return True
        return False

    def frac_inside(self, pts, buffer_m=BRIDGE_BUFFER):
        if not pts:
            return 0.0
        return sum(1 for e, n in pts if self.contains(e, n, buffer_m)) / len(pts)


def deck_at(bindex, decks, e, n):
    """Deck of the containing bridge; if the point is in no footprint, of the
    nearest bridge by outline distance."""
    for i, poly in enumerate(bindex.polys):
        x0, y0, x1, y1 = bindex.bbox[i]
        if x0 <= e <= x1 and y0 <= n <= y1 and point_in_poly(e, n, poly):
            return decks[i]
    best, best_d = None, float('inf')
    for i, poly in enumerate(bindex.polys):
        d = dist_to_poly_edges(e, n, poly)
        if d < best_d:
            best, best_d = decks[i], d
    return best


def smoothstep(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def line_crosses_ring(pts, poly):
    """Number of intersections of the polyline with the closed ring - >= 2 means
    the line passes THROUGH the polygon (e.g. a road under a bridge deck)."""
    def seg_intersect(a, b, c, d):
        def orient(p, q, r):
            v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
            return 0 if abs(v) < 1e-9 else (1 if v > 0 else -1)
        o1, o2 = orient(a, b, c), orient(a, b, d)
        o3, o4 = orient(c, d, a), orient(c, d, b)
        return o1 != o2 and o3 != o4
    closed = list(poly)
    if closed[0] != closed[-1]:
        closed.append(closed[0])
    cnt = 0
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        for (e0, e1) in zip(closed, closed[1:]):
            if seg_intersect((x0, y0), (x1, y1), e0, e1):
                cnt += 1
    return cnt


def line_pts_utm(feature):
    return [hf.wgs84_to_utm33(lat, lon) for lon, lat in feature['geometry']['coordinates']]


def std3_at(dom, e, n):
    """3x3 local standard deviation of the DOM at (e, n)."""
    h, vals = dom
    nc, nr, cs = h['ncols'], h['nrows'], h['cellsize']
    col = int((e - h['origin_x']) / cs - 0.5)
    row = int((n - h['origin_y']) / cs - 0.5)
    vs = []
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            r, c = row + dr, col + dc
            if 0 <= r < nr and 0 <= c < nc:
                vs.append(vals[r * nc + c])
    m = sum(vs) / len(vs)
    return (sum((v - m) ** 2 for v in vs) / len(vs)) ** 0.5


def densify(pts, step=2.0):
    out = [pts[0]]
    for (e0, n0), (e1, n1) in zip(pts, pts[1:]):
        d = math.hypot(e1 - e0, n1 - n0)
        steps = max(1, int(d / step))
        for s in range(1, steps + 1):
            out.append((e0 + (e1 - e0) * s / steps, n0 + (n1 - n0) * s / steps))
    return out


def _densify_seg(a, b, ha, hb, out, ground_sample, tol, min_step):
    """Recursively insert midpoints where the ground deviates from the straight
    interpolation of the end heights - so a road ribbon follows the terrain
    between (often sparse) OSM vertices instead of one flat height per segment."""
    d = math.hypot(b[0] - a[0], b[1] - a[1])
    if d <= min_step:
        return
    mx, my = (a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0
    mh = ground_sample(mx, my)
    if abs(mh - (ha + hb) / 2.0) > tol and d / 2.0 >= min_step:
        _densify_seg(a, (mx, my), ha, mh, out, ground_sample, tol, min_step)
        out.append((mx, my, mh))
        _densify_seg((mx, my), b, mh, hb, out, ground_sample, tol, min_step)


def densify_ramp_line(pts, heights, bridge_end, deck, ground, step=4.0):
    """Densify a ramp line along its smoothstep ground->deck profile, so the
    ribbon is a smooth slope instead of one flat height per (long) segment.
    Original OSM vertices keep their fitted (vcache) heights."""
    if len(pts) < 2:
        return pts, heights
    total = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))
    def prof(t):
        t = smoothstep(t)
        return ground + (deck - ground) * (1.0 - t) if bridge_end == 0 else ground + (deck - ground) * t
    out = [(pts[0][0], pts[0][1], heights[0])]
    s = 0.0
    for i in range(1, len(pts)):
        a = pts[i - 1]
        e, n = pts[i]
        d = math.hypot(e - a[0], n - a[1])
        nseg = max(1, math.ceil(d / step))
        for k in range(1, nseg + 1):
            t = k / nseg
            if k == nseg:
                out.append((e, n, heights[i]))
            else:
                ee = a[0] + (e - a[0]) * t
                nn = a[1] + (n - a[1]) * t
                out.append((ee, nn, prof((s + d * t) / total if total else 0.0)))
        s += d
    return [(p[0], p[1]) for p in out], [p[2] for p in out]


def densify_ground_line(pts, heights, ground_sample, tol=0.12, min_step=3.0):
    """Densify a DGM-draped line; the original OSM vertices keep their heights
    (shared-node continuity via vcache is preserved), only intermediate
    samples are added."""
    if len(pts) < 2:
        return pts, heights
    out = [(pts[0][0], pts[0][1], heights[0])]
    for i in range(len(pts) - 1):
        _densify_seg(pts[i], pts[i + 1], heights[i], heights[i + 1], out, ground_sample, tol, min_step)
        out.append((pts[i + 1][0], pts[i + 1][1], heights[i + 1]))
    return [(p[0], p[1]) for p in out], [p[2] for p in out]


def fit_line(pts, props, dgm, dom, canyon, bindex, decks, obj_mask, vcache=None):
    """Classify one OSM line and fit its height profile. Elevated kinds
    (bridge/ramp/viaduct) go through vcache keyed by the true vertex position,
    so ways sharing an OSM node get identical heights there - connected roads
    stay continuous (no jumps for cars driving the model).
    Returns (kind, heights, info) or None if the line is not renderable."""
    res = _fit_line(pts, props, dgm, dom, canyon, bindex, decks, obj_mask)
    if res is None or vcache is None:
        return res
    kind, heights, info = res
    if kind not in ('bridge', 'ramp', 'viaduct'):
        return res
    out = []
    for (e, n), h in zip(pts, heights):
        key = (round(e, 3), round(n, 3))
        if key in vcache:
            out.append(vcache[key])
        else:
            vcache[key] = h
            out.append(h)
    return kind, out, info


def _fit_line(pts, props, dgm, dom, canyon, bindex, decks, obj_mask):
    def ground_sample(e, n):
        # inside a bridge footprint the raw DGM is not robust - canyon-filled
        return sample(canyon, e, n) if bindex.contains(e, n, 0.0) else sample(dgm, e, n)

    """Classify one OSM line and fit its height profile.
    Returns (kind, heights, info) or None if the line is not renderable."""
    if not renderable(props):
        return None
    if len(pts) < 2:
        return None
    cls = props.get('highway') or props.get('railway') or ''
    vehicular = cls in VEHICULAR
    # tagged bridge line: constant deck-like level from the masked window median
    if props.get('bridge') == 'yes' or props.get('man_made') == 'bridge':
        h = dom_window_median(dom, pts[0][0], pts[0][1], mask=obj_mask)
        return 'bridge', [h] * len(pts), {'deck': h}
    if str(props.get('layer')) == '1' and bindex.frac_inside(pts) > 0:
        d = None
        for e, n in pts:
            if bindex.contains(e, n):
                d = deck_at(bindex, decks, e, n)
                if d is not None:
                    break
        if d is None:
            d = max(x for x in decks if x is not None)
        return 'bridge', [d] * len(pts), {'deck': d}
    if neg_layer(props):
        return 'ground', [ground_sample(e, n) for e, n in pts], {}
    # passes UNDER a bridge deck: the line crosses the footprint boundary at
    # least twice AND runs deep inside it (a mid-line vertex more than
    # UNDER_CLEARANCE_M from the deck edge) - i.e. it traverses the cutting
    # under the deck. The DOM there is the deck, so elevation tests would
    # wrongly lift it - it stays on the canyon-filled ground, hollow under the
    # deck. A ramp only enters at the abutment (shallow crossing, ends on the
    # deck), so it stays a ramp candidate and continues over the deck.
    if str(props.get('layer')) != '1':
        under = False
        for poly in bindex.polys:
            if line_crosses_ring(pts, poly) < 2:
                continue
            if any(point_in_poly(e, n, poly) and dist_to_poly_edges(e, n, poly) > UNDER_CLEARANCE_M
                   for e, n in pts):
                under = True
                break
        if under:
            return 'under', [ground_sample(e, n) for e, n in pts], {}
    # ramp: vehicular line that touches a bridge and is elevated in the masked DOM
    if vehicular and min(bindex.dist_outline(e, n, RAMP_RADIUS) for e, n in pts) <= TOUCH_RADIUS:
        elevated = any(
            bindex.dist_outline(e, n, RAMP_RADIUS) <= RAMP_RADIUS
            and in_grid(dom[0], e, n)
            and dom_window_median(dom, e, n, mask=obj_mask) - sample(dgm, e, n) >= STRUCT_DIFF
            for e, n in pts)
        if elevated:
            d0 = bindex.dist_outline(pts[0][0], pts[0][1], RAMP_RADIUS)
            d1 = bindex.dist_outline(pts[-1][0], pts[-1][1], RAMP_RADIUS)
            bridge_end = 0 if d0 <= d1 else 1
            deck = deck_at(bindex, decks, *pts[bridge_end]) or max(x for x in decks if x is not None)
            other = pts[-1] if bridge_end == 0 else pts[0]
            ground = sample(dgm, *other)
            total = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))
            heights = []
            s = 0.0
            for i, (e, n) in enumerate(pts):
                if i > 0:
                    s += math.hypot(e - pts[i - 1][0], n - pts[i - 1][1])
                t = smoothstep(s / total if total else 0.0)
                if bridge_end == 0:
                    heights.append(ground + (deck - ground) * (1.0 - t))
                else:
                    heights.append(ground + (deck - ground) * t)
            mid = [p for p in densify(pts)[len(pts) // 3: 2 * len(pts) // 3 + 1]
                   if in_grid(dom[0], p[0], p[1])] or pts
            mid_diff = median([dom_window_median(dom, e, n, mask=obj_mask) - sample(dgm, e, n)
                               for e, n in mid])
            # the model tracks the DOM-DGM level difference along the ramp: if the
            # middle of the line is NOT elevated, the line merely passes near a
            # bridge (one vertex saw a spike) - it stays on the ground level
            if mid_diff is not None and mid_diff >= 1.0:
                return 'ramp', heights, {'deck_end': deck, 'ground_end': ground, 'mid_dom_diff': mid_diff}
            return 'ground', [ground_sample(e, n) for e, n in pts], {'rejected_ramp_mid_diff': mid_diff}
    # viaduct: not tagged as a bridge, but the masked DOM along the line is a
    # sustained plateau above the DGM (S-Bahn viaducts, untagged elevated roads)
    samples = [p for p in densify(pts, 2.0) if in_grid(dom[0], p[0], p[1])]
    diffs = []
    tops = []
    stds = []
    for e, n in samples[::5] or samples:
        top = dom_window_median(dom, e, n, mask=obj_mask)
        tops.append(top)
        diffs.append(top - sample(dgm, e, n))
        stds.append(std3_at(dom, e, n))
    med = median(diffs)
    med_std = median(stds)
    if (len(diffs) >= 10 and med is not None and med >= VIADUCT_DIFF_M
            and med_std is not None and med_std < VIADUCT_STD_M
            and sum(1 for d in diffs if d >= VIADUCT_DIFF_M) / len(diffs) >= VIADUCT_FRAC):
        plateau = median(tops)
        return 'viaduct', [plateau] * len(pts), {'plateau': plateau, 'plateau_diff': med,
                                                 'plateau_std': med_std}
    # ground: the DGM itself is the base layer - per-vertex DGM profile
    return 'ground', [ground_sample(e, n) for e, n in pts], {}


def lane_surface_props(props):
    """Surface + lane attributes carried into the scene for rendering (the same
    tags the main branch's 2D viewer uses for surface colors and lane markings).
    """
    out = {}
    s = props.get('surface')
    if s:
        out['surface'] = s
    sc = props.get('surface:colour') or props.get('colour')
    if sc:
        out['surface_colour'] = sc
    try:
        ln = props.get('lanes')
        if ln is not None and float(ln) >= 2:
            out['lanes'] = int(float(ln))
    except (TypeError, ValueError):
        pass
    try:
        lf = props.get('lanes:forward')
        if lf is not None and float(lf) >= 0:
            out['lanes_fwd'] = int(float(lf))
    except (TypeError, ValueError):
        pass
    if props.get('oneway') in ('yes', 'true', '1'):
        out['oneway'] = True
    return out


def road_width(props):
    w = props.get('width')
    try:
        if w is not None:
            return max(1.0, float(str(w).replace(' m', '')))
    except (TypeError, ValueError):
        pass
    lanes = props.get('lanes')
    try:
        if lanes is not None and float(lanes) > 0:
            return max(2.0, float(lanes) * 3.5)
    except (TypeError, ValueError):
        pass
    cls = props.get('highway') or ''
    base = ROAD_WIDTH_M.get(cls, 6.0)
    if cls.endswith('_link'):
        base = max(4.0, base - 2.0)
    return base


def poly_cells_median(grid, poly, inset, mask=None):
    """Median of a grid over the cells inside poly at least inset meters from the
    boundary (optionally excluding masked cells)."""
    h, vals = grid
    nc = h['ncols']
    cs = h['cellsize']
    col0, col1, row0, row1 = hf._cell_range(h, poly)
    out = []
    for row in range(row0, row1 + 1):
        n = h['origin_y'] + (row + 0.5) * cs
        for col in range(col0, col1 + 1):
            e = h['origin_x'] + (col + 0.5) * cs
            if point_in_poly(e, n, poly) and dist_to_poly_edges(e, n, poly) >= inset:
                v = vals[row * nc + col]
                if v != h['nodata'] and (mask is None or not mask[row * nc + col]):
                    out.append(v)
    return median(out), len(out)


def fit_area(rings, props, dgm, dom, canyon, bindex, decks, obj_mask, vcache=None):
    """Classify one area:highway polygon and fit its height. Ground-level kinds
    get per-vertex heights sampled from the DGM/canyon along the ring (multiple
    samples per road, draped on the base layer); bridge kind gets the containing
    bridge's deck per vertex. Returns (kind, height, info, heights_per_ring)."""
    poly = rings[0]
    pts = poly
    cls = props.get('area:highway') or props.get('highway') or ''
    vehicular = cls in VEHICULAR or bool(props.get('railway'))
    junction = props.get('junction') is not None or cls == 'junction'
    inside = bindex.frac_inside(pts)

    def cached(e, n, h):
        if vcache is None:
            return h
        key = (round(e, 3), round(n, 3))
        if key in vcache:
            return vcache[key]
        vcache[key] = h
        return h

    def drape(rings_utm, grid, inside_bridge=False):
        out = []
        for ring in rings_utm:
            hh = []
            for e, n in ring:
                if inside_bridge and bindex.contains(e, n, 0.0):
                    hh.append(cached(e, n, sample(canyon, e, n)))
                else:
                    hh.append(cached(e, n, sample(grid, e, n)))
            out.append(hh)
        return out

    if str(props.get('layer')) == '1' and inside > 0.5:
        hh = [[cached(e, n, deck_at(bindex, decks, e, n) or 0.0) for e, n in ring]
              for ring in rings]
        d = median([h for ring in hh for h in ring])
        return 'bridge', d, {'deck': d}, hh
    if inside > 0.5 and not neg_layer(props):
        # under a bridge deck: the DOM there is the deck - stay on the canyon DGM
        hh = drape(rings, canyon, inside_bridge=True)
        h = median([x for ring in hh for x in ring])
        return 'under', h, {}, hh
    if neg_layer(props):
        hh = drape(rings, canyon, inside_bridge=True)
        h = median([x for ring in hh for x in ring])
        return 'ground', h, {}, hh
    if vehicular and min(bindex.dist_outline(e, n, RAMP_RADIUS) for e, n in pts) <= TOUCH_RADIUS:
        pts_d = [p for p in densify(pts, 5.0) if in_grid(dom[0], p[0], p[1])]
        if any(bindex.dist_outline(e, n, RAMP_RADIUS) <= RAMP_RADIUS
               and dom_window_median(dom, e, n, mask=obj_mask) - sample(dgm, e, n) >= STRUCT_DIFF
               for e, n in pts_d):
            h = area_inset_dom_median(dom, poly, BRIDGE_BUFFER, mask=obj_mask)
            g, _ = poly_cells_median(dgm, poly, BRIDGE_BUFFER)
            # validate against the tracked DOM-DGM level difference: a ramp area
            # must actually be elevated, not merely touch a bridge
            if h is not None and g is not None and h - g >= 0.8:
                # drape the ramp area per ring vertex on the masked DOM (the
                # DOM-DGM difference tracks the ramp surface); vertices at the
                # bridge abutment take the deck height so the ramp connects
                hh = []
                for ring in rings:
                    rh = []
                    for e, n in ring:
                        if bindex.contains(e, n, 0.0) or bindex.dist_outline(e, n, RAMP_RADIUS) <= TOUCH_RADIUS:
                            v = deck_at(bindex, decks, e, n) or h
                        elif in_grid(dom[0], e, n):
                            dv = dom_window_median(dom, e, n, mask=obj_mask)
                            gv = sample(dgm, e, n)
                            v = dv if (dv is not None and dv - gv >= 0.5) else gv
                        else:
                            v = sample(dgm, e, n)
                        rh.append(cached(e, n, v))
                    hh.append(rh)
                hmed = median([x for ring in hh for x in ring])
                return 'ramp', hmed, {'dom_median': h}, hh
    if vehicular:
        # viaduct / embankment: flat elevated plateau in the masked DOM
        h_hdr = dom[0]
        cs = h_hdr['cellsize']
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        std = local_std3(dom[1], h_hdr['ncols'], h_hdr['nrows'],
                         max(0, int((min(ys) - h_hdr['origin_y']) / cs - 0.5) - 1),
                         min(h_hdr['nrows'], int((max(ys) - h_hdr['origin_y']) / cs - 0.5) + 3),
                         max(0, int((min(xs) - h_hdr['origin_x']) / cs - 0.5) - 1),
                         min(h_hdr['ncols'], int((max(xs) - h_hdr['origin_x']) / cs - 0.5) + 3))
        if area_elevated(dom, dgm, poly, obj_mask, std=std):
            h = area_inset_dom_median(dom, poly, BRIDGE_BUFFER, mask=obj_mask)
            return 'viaduct', h, {'dom_median': h}, None
    hh = drape(rings, dgm, inside_bridge=True)
    h = median([x for ring in hh for x in ring])
    return 'junction' if junction else 'ground', h, {}, hh


def fallback_building_height(props):
    lv = props.get('building:levels') or props.get('levels')
    try:
        if lv is not None:
            return max(3.0, float(lv) * 3.0)
    except (TypeError, ValueError):
        pass
    h = props.get('height') or props.get('building:height')
    try:
        if h is not None:
            return max(3.0, float(str(h).replace(' m', '')))
    except (TypeError, ValueError):
        pass
    btype = props.get('building') or ''
    if btype in LOW_TYPE_HEIGHT_M:
        return LOW_TYPE_HEIGHT_M[btype]
    return 9.0  # ~3 levels


def fit_building(ring_wgs84, props, dgm, dom, obj_mask):
    poly = project_ring(ring_wgs84)
    base, n_base = poly_cells_median(dgm, poly, 1.0)
    if base is None:
        cx = sum(p[0] for p in poly) / len(poly)
        cy = sum(p[1] for p in poly) / len(poly)
        base = sample(dgm, cx, cy)
    roof, n_roof = poly_cells_median(dom, poly, 1.0, mask=obj_mask)
    fallback = roof is None or roof - base < MIN_ROOF_M
    if fallback:
        height = fallback_building_height(props)
        roof = base + height
    else:
        height = roof - base
    shape = ROOF_SHAPE_MAP.get(props.get('roof:shape') or 'flat', 'flat')
    roof_h = 0.0
    if shape != 'flat':
        try:
            roof_h = float(str(props.get('roof:height')).replace(' m', ''))
        except (TypeError, ValueError):
            xs = [p[0] for p in poly]
            ys = [p[1] for p in poly]
            min_dim = min(max(xs) - min(xs), max(ys) - min(ys))
            roof_h = max(ROOF_HEIGHT_MIN_M, min(ROOF_HEIGHT_MAX_M,
                                               ROOF_PITCH_FACTOR * min_dim))
    # the DOM median over a pitched roof is the mid-slope height: eave = roof -
    # roof_h/2, ridge/apex = roof + roof_h/2 (kept consistent by the viewer)
    return {'base': base, 'roof': roof, 'height': height, 'fallback': fallback,
            'n_cells': n_roof or 0, 'roof_shape': shape, 'roof_height': roof_h}


def to_local(poly):
    return [[round(e - BRIDGE_E, 2), round(BRIDGE_N - n, 2)] for e, n in poly]


def build_scene(mode='region'):
    if mode == 'window':
        dom = load_grid_arr('dom_friedenauer_bruecke')
        dgm = load_grid_arr('dgm_friedenauer_bruecke')
        canyon = load_grid_arr('dgm_canyon_friedenauer_bruecke')
        grid_names = {'dgm': 'dgm_friedenauer_bruecke', 'dom': 'dom_friedenauer_bruecke',
                      'dgm_canyon': 'dgm_canyon_friedenauer_bruecke'}
    else:
        dom = load_grid_arr('dom_osm_region')
        dgm = load_grid_arr('dgm_osm_region')
        canyon = load_grid_arr('dgm_canyon_osm_region')
        grid_names = {'dgm': 'dgm_osm_region', 'dom': 'dom_osm_region',
                      'dgm_canyon': 'dgm_canyon_osm_region'}
    osm = hf.load_osm()
    objects = hf.load_objects()
    buildings = load_json('osm_buildings_friedenauer_bruecke.geojson')
    obj_mask = build_object_mask(dom[0], objects)
    # surface mask for DOM medians: OSM lamp/tree objects PLUS building footprints
    # (a window median over a building roof must not lift a nearby street)
    bld_mask = hf.building_mask(dom[0])
    surf_mask = bytearray(a | b for a, b in zip(obj_mask, bld_mask))

    bridge_polys = hf.bridge_polygons(osm)
    bindex = BridgeIndex(bridge_polys)
    decks = hf.deck_medians(dom, bridge_polys, mask=surf_mask)

    primitives = []
    metrics = {'mode': mode, 'counts': {}, 'bridges': [], 'ramps': [],
               'viaducts': [], 'buildings': {}, 'under_bridge': {}}

    def count(kind):
        metrics['counts'][kind] = metrics['counts'].get(kind, 0) + 1

    # bridges: extruded deck (hollow underneath) + piers down to the DGM
    for poly, deck in zip(bridge_polys, decks):
        if deck is None:
            continue
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        span_m = min(max(xs) - min(xs), max(ys) - min(ys))
        thickness = max(DECK_MIN_M, min(DECK_MAX_M, span_m / DECK_SPAN_RATIO))
        deck_bottom = deck - thickness
        piers = []
        acc = 0.0
        closed = poly + [poly[0]]
        for (e0, n0), (e1, n1) in zip(closed, closed[1:]):
            seg = math.hypot(e1 - e0, n1 - n0)
            steps = max(1, int(seg / PIER_SPACING_M))
            for s in range(steps + 1):
                acc += seg / steps
                if acc >= PIER_SPACING_M:
                    acc = 0.0
                    pe, pn = e0 + (e1 - e0) * s / steps, n0 + (n1 - n0) * s / steps
                    piers.append([round(pe - BRIDGE_E, 2), round(BRIDGE_N - pn, 2),
                                  round(sample(dgm, pe, pn), 3)])
        prim = {'type': 'bridge', 'ring': to_local(poly), 'deck': round(deck, 3),
                'deck_thickness': round(thickness, 3), 'deck_bottom': round(deck_bottom, 3),
                'piers': piers}
        primitives.append(prim)
        count('bridge')
        h = dom[0]
        vals, n = poly_cells_median(dom, poly, BRIDGE_BUFFER, mask=obj_mask)
        devs = []
        nc, cs = h['ncols'], h['cellsize']
        col0, col1, row0, row1 = hf._cell_range(h, poly)
        for row in range(row0, row1 + 1):
            nn = h['origin_y'] + (row + 0.5) * cs
            for col in range(col0, col1 + 1):
                ee = h['origin_x'] + (col + 0.5) * cs
                if point_in_poly(ee, nn, poly) and dist_to_poly_edges(ee, nn, poly) >= BRIDGE_BUFFER:
                    v = dom[1][row * nc + col]
                    if v != h['nodata'] and not obj_mask[row * nc + col]:
                        devs.append(abs(v - deck))
        metrics['bridges'].append({'deck': round(deck, 3), 'deck_thickness': round(thickness, 3),
                                   'deck_bottom': round(deck_bottom, 3), 'n_cells': n,
                                   'mad': round(median(devs), 3) if devs else None,
                                   'clearance_m': round(deck_bottom - min(p[2] for p in piers), 3) if piers else None})

    # area polygons by class+layer, for centerline suppression (same rule as the
    # 2D viewer on main: a centerline covered by a same-type, same-layer
    # area:highway polygon is not drawn separately - the area IS the road)
    area_infos = []
    for f in dedupe_areas(osm)['features']:
        p = f['properties']
        if 'area:highway' not in p:
            continue
        rings = [project_ring(r) for r in geojson_rings(f)]
        if not rings:
            continue
        xs = [q[0] for q in rings[0]]
        ys = [q[1] for q in rings[0]]
        area_infos.append((p.get('area:highway'), int(float(p.get('layer') or 0)),
                           rings[0], (min(xs), min(ys), max(xs), max(ys))))

    def covered_by_area(cls, layer, e, n):
        for acls, alayer, poly, (x0, y0, x1, y1) in area_infos:
            if acls != cls or alayer != layer:
                continue
            if e < x0 or e > x1 or n < y0 or n > y1:
                continue
            if point_in_poly(e, n, poly):
                return True
        return False

    # lines: streets + railways with fitted height profiles
    vcache = {}  # shared-vertex height cache for elevated kinds (continuity)
    for f in osm['features']:
        g = f['geometry']
        if g['type'] != 'LineString':
            continue
        props = f['properties']
        if not (props.get('highway') or props.get('railway')):
            continue
        pts = line_pts_utm(f)
        res = fit_line(pts, props, dgm, dom, canyon, bindex, decks, surf_mask, vcache)
        if res is None:
            continue
        kind, heights, info = res
        if kind in ('ground', 'under'):
            # multiple height samples per road: drape along the DGM between the
            # (sparse) OSM vertices, not one flat height per segment
            gs = lambda e, n: sample(canyon, e, n) if bindex.contains(e, n, 0.0) else sample(dgm, e, n)
            pts, heights = densify_ground_line(pts, heights, gs)
        elif kind == 'ramp' and info.get('deck_end') is not None and info.get('ground_end') is not None:
            # ramp links to the bridge must slope, not render flat: densify the
            # smoothstep profile between the ground end and the deck end
            d0 = bindex.dist_outline(pts[0][0], pts[0][1], RAMP_RADIUS)
            d1 = bindex.dist_outline(pts[-1][0], pts[-1][1], RAMP_RADIUS)
            bridge_end = 0 if d0 <= d1 else 1
            pts, heights = densify_ramp_line(pts, heights, bridge_end,
                                             info['deck_end'], info['ground_end'])
        is_rail = bool(props.get('railway'))
        cls = props.get('highway') or props.get('railway')
        width = RAILWAY_WIDTH_M.get(cls, 3.0) if is_rail else road_width(props)
        lsp = lane_surface_props(props)
        if props.get('highway'):
            mid = pts[len(pts) // 2]
            if covered_by_area(props.get('highway'), int(float(props.get('layer') or 0)),
                               mid[0], mid[1]):
                count('suppressed_line')
                # the centerline is hidden by its area (same as main), but a
                # lane-bearing centerline still carries the lane markings
                if lsp.get('lanes'):
                    primitives.append({'type': 'marking',
                                       'line': to_local(pts),
                                       'heights': [round(h, 3) for h in heights],
                                       'width': round(width, 2),
                                       'layer': int(float(props.get('layer') or 0)),
                                       'cls': cls, 'kind': kind,
                                       'osm_id': props.get('osm_id'), **lsp})
                    count('marking')
                continue
        prim = {'type': 'railway' if is_rail else 'street',
                'line': to_local(pts),
                'heights': [round(h, 3) for h in heights],
                'width': round(width, 2),
                'layer': int(float(props.get('layer') or 0)),
                'cls': cls, 'kind': kind, 'osm_id': props.get('osm_id'), **lsp}
        if info:
            prim['fit'] = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in info.items()}
        primitives.append(prim)
        count('railway' if is_rail else 'street')
        count('kind:' + kind)
        if kind == 'ramp':
            metrics['ramps'].append({'osm_id': props.get('osm_id'), 'cls': cls,
                                     'deck_end': info.get('deck_end'),
                                     'ground_end': info.get('ground_end'),
                                     'mid_dom_diff': info.get('mid_dom_diff'),
                                     'n_vertices': len(pts)})
        elif kind == 'viaduct':
            metrics['viaducts'].append({'osm_id': props.get('osm_id'), 'cls': cls,
                                        'plateau': info.get('plateau'),
                                        'plateau_diff': info.get('plateau_diff')})
        elif kind == 'ground' and bindex.frac_inside(pts) > 0.05 and vehicular_height_clearance(pts, heights, bindex, decks, dgm):
            metrics['under_bridge'].setdefault('checked', 0)
            metrics['under_bridge']['checked'] += 1

    # areas: area:highway polygons (junctions, road areas, ramps, viaducts)
    for f in dedupe_areas(osm)['features']:
        props = f['properties']
        if 'area:highway' not in props:
            continue
        rings = [project_ring(r) for r in geojson_rings(f)]
        if not rings:
            continue
        kind, height, info, heights = fit_area(rings, props, dgm, dom, canyon, bindex, decks,
                                               surf_mask, vcache)
        is_junction = props.get('junction') is not None or props.get('area:highway') == 'junction'
        prim = {'type': 'junction' if is_junction else 'area',
                'rings': [to_local(r) for r in rings],
                'height': round(height, 3) if height is not None else None,
                'cls': props.get('area:highway'), 'kind': kind,
                'layer': int(float(props.get('layer') or 0)),
                'osm_id': props.get('osm_id'), **lane_surface_props(props)}
        if heights is not None:
            prim['heights'] = [[round(h, 3) for h in ring] for ring in heights]
        if info:
            prim['fit'] = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in info.items()}
        primitives.append(prim)
        count('junction' if is_junction else 'area')
        count('kind:' + kind)

    # buildings: base from DGM, roof from DOM (median over footprint)
    n_fb = 0
    n_tot = 0
    roof_devs = []
    for f in buildings['features']:
        props = f['properties']
        ring = f['geometry']['coordinates'][0]
        fit = fit_building(ring, props, dgm, dom, obj_mask)
        # (building roofs legitimately ARE the DOM there; only lamp/tree cells excluded)
        n_tot += 1
        if fit['fallback']:
            n_fb += 1
        else:
            poly = project_ring(ring)
            h = dom[0]
            nc, cs = h['ncols'], h['cellsize']
            col0, col1, row0, row1 = hf._cell_range(h, poly)
            for row in range(row0, row1 + 1):
                nn = h['origin_y'] + (row + 0.5) * cs
                for col in range(col0, col1 + 1):
                    ee = h['origin_x'] + (col + 0.5) * cs
                    if point_in_poly(ee, nn, poly) and dist_to_poly_edges(ee, nn, poly) >= 1.0:
                        v = dom[1][row * nc + col]
                        if v != h['nodata'] and not obj_mask[row * nc + col]:
                            roof_devs.append(abs(v - fit['roof']))
        prim = {'type': 'building', 'ring': to_local(project_ring(ring)),
                'base': round(fit['base'], 3), 'roof': round(fit['roof'], 3),
                'height': round(fit['height'], 3), 'fallback': fit['fallback'],
                'roof_shape': fit['roof_shape'], 'roof_height': round(fit['roof_height'], 3),
                'osm_id': props.get('osm_id')}
        if props.get('building_part'):
            prim['part'] = True
            prim['parent'] = props.get('parent')
        primitives.append(prim)
        count('building')
    metrics['buildings'] = {'total': n_tot, 'fallback': n_fb,
                            'fallback_frac': round(n_fb / n_tot, 4) if n_tot else None,
                            'roof_mad': round(median(roof_devs), 3) if roof_devs else None}

    scene = {'format': 'vibe-parametric-scene/1',
             'origin_utm33': [round(BRIDGE_E, 3), round(BRIDGE_N, 3)],
             'axes': 'x=east, z=-north, y=up (heights in m DHHN2016)',
             'mode': mode, 'grids': grid_names,
             'counts': metrics['counts'],
             'primitives': primitives}
    return scene, metrics


def vehicular_height_clearance(pts, heights, bindex, decks, dgm):
    """True if a ground line passes under a bridge but stays well below the deck
    (clearance check for the under-bridge motorway)."""
    for (e, n), h in zip(pts, heights):
        if bindex.contains(e, n):
            d = deck_at(bindex, decks, e, n)
            if d is not None and d - h > 2.0:
                return True
    return False


def write_outputs(scene, metrics, mode):
    suffix = '' if mode == 'region' else '_window'
    scene_path = os.path.join(DATA, f'parametric_scene{suffix}.json')
    metrics_path = os.path.join(DATA, f'parametric_metrics{suffix}.json')
    with open(scene_path, 'w', encoding='utf-8') as f:
        json.dump(scene, f, separators=(',', ':'))
    with open(metrics_path, 'w', encoding='utf-8') as f:
        json.dump(metrics, f, indent=1)
    return scene_path, metrics_path


def main(argv):
    mode = 'region'
    for a in argv[1:]:
        if a in ('region', 'window'):
            mode = a
    scene, metrics = build_scene(mode)
    scene_path, metrics_path = write_outputs(scene, metrics, mode)
    print(f'[{mode}] {len(scene["primitives"])} primitives, counts={metrics["counts"]}')
    print(f'  bridges={len(metrics["bridges"])} ramps={len(metrics["ramps"])} '
          f'viaducts={len(metrics["viaducts"])} buildings={metrics["buildings"]}')
    print(f'  wrote {scene_path} ({os.path.getsize(scene_path) / 1e6:.1f} MB) and {metrics_path}')


if __name__ == '__main__':
    main(sys.argv)
