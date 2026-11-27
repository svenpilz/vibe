import json
import math
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from utm import wgs84_to_utm33

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')

BRIDGE_LAT, BRIDGE_LON = 52.467178, 13.337387
BRIDGE_E, BRIDGE_N = wgs84_to_utm33(BRIDGE_LAT, BRIDGE_LON)
BRIDGE_BUFFER = 2.0
DECK_CLAMP = 3.0
STRUCT_DIFF = 2.0
RAMP_RADIUS = 120.0
TOUCH_RADIUS = 20.0
POLY_SAMPLE_MARGIN = 2.0
VEHICULAR = {'motorway', 'motorway_link', 'trunk', 'trunk_link', 'primary', 'primary_link',
             'secondary', 'secondary_link', 'tertiary', 'tertiary_link', 'residential',
             'living_street', 'unclassified', 'road'}


def load_grid(name):
    with open(os.path.join(DATA, f'{name}.json'), encoding='utf-8') as f:
        header = json.load(f)
    with open(os.path.join(DATA, f'{name}.bin'), 'rb') as f:
        raw = f.read()
    n = header['ncols'] * header['nrows']
    assert len(raw) == n * 4
    return header, list(struct.unpack(f'<{n}f', raw))


def load_osm():
    with open(os.path.join(DATA, 'osm_friedenauer_bruecke.geojson'), encoding='utf-8') as f:
        return json.load(f)


def load_objects():
    with open(os.path.join(DATA, 'osm_objects_friedenauer_bruecke.geojson'), encoding='utf-8') as f:
        return json.load(f)


def load_learned_mask():
    """Learned object mask (tools/learn_dom_mask.py): uint8 grid, 1 = predicted object bump."""
    with open(os.path.join(DATA, 'dom_object_mask.json'), encoding='utf-8') as f:
        header = json.load(f)
    with open(os.path.join(DATA, 'dom_object_mask.bin'), 'rb') as f:
        raw = f.read()
    n = header['ncols'] * header['nrows']
    assert len(raw) == n
    return header, bytearray(struct.unpack(f'<{n}B', raw))


def building_polys():
    """Building footprints from the raw bbox OSM XML (UTM33 polygons)."""
    import xml.etree.ElementTree as ET
    root = ET.parse(os.path.join(DATA, 'raw', 'osm_friedenauer_bruecke_bbox.osm')).getroot()
    nodes = {n.get('id'): n for n in root.findall('node')}
    polys = []
    for w in root.findall('way'):
        tags = {t.get('k'): t.get('v') for t in w.findall('tag')}
        if 'building' not in tags:
            continue
        coords = []
        for nd in w.findall('nd'):
            nn = nodes.get(nd.get('ref'))
            if nn is not None:
                coords.append(wgs84_to_utm33(float(nn.get('lat')), float(nn.get('lon'))))
        if len(coords) >= 3:
            polys.append(coords)
    return polys


def load_tophat_mask():
    """Multi-scale morphological top-hat object mask (tools/learn_tophat_mask.py)."""
    with open(os.path.join(DATA, 'dom_tophat_mask.json'), encoding='utf-8') as f:
        header = json.load(f)
    with open(os.path.join(DATA, 'dom_tophat_mask.bin'), 'rb') as f:
        raw = f.read()
    n = header['ncols'] * header['nrows']
    assert len(raw) == n
    return header, bytearray(struct.unpack(f'<{n}B', raw))


def combined_dom_mask(dom_grid, objects):
    """Geometric lamp/tree mask OR learned object mask OR top-hat object mask."""
    geom = build_dom_mask(dom_grid, objects)
    _, learned = load_learned_mask()
    _, tophat = load_tophat_mask()
    return bytearray(a | b | c for a, b, c in zip(geom, learned, tophat))


def object_radius(props):
    if props.get('highway') == 'street_lamp':
        return 2.0
    if props.get('natural') == 'tree':
        d = props.get('diameter') or props.get('width') or props.get('crown_diameter')
        try:
            return min(max(float(d) / 2.0, 2.0), 8.0)
        except (TypeError, ValueError):
            return 3.0
    return 3.0


def _mark_circle(mask, h, e, n, r):
    nc, nr, cs = h['ncols'], h['nrows'], h['cellsize']
    col0 = max(0, int((e - r - h['origin_x']) / cs - 0.5))
    col1 = min(nc - 1, int((e + r - h['origin_x']) / cs - 0.5) + 1)
    row0 = max(0, int((n - r - h['origin_y']) / cs - 0.5))
    row1 = min(nr - 1, int((n + r - h['origin_y']) / cs - 0.5) + 1)
    for row in range(row0, row1 + 1):
        nn = h['origin_y'] + (row + 0.5) * cs
        for col in range(col0, col1 + 1):
            ee = h['origin_x'] + (col + 0.5) * cs
            if math.hypot(ee - e, nn - n) <= r:
                mask[row * nc + col] = 1


def build_dom_mask(dom_grid, objects):
    h, vals = dom_grid
    mask = bytearray(h['ncols'] * h['nrows'])
    for f in objects['features']:
        props = f['properties']
        r = object_radius(props)
        g = f['geometry']
        if g['type'] == 'Point':
            lon, lat = g['coordinates']
            e, n = wgs84_to_utm33(lat, lon)
            _mark_circle(mask, h, e, n, r)
        else:
            pts = [wgs84_to_utm33(lat, lon) for lon, lat in g['coordinates']]
            for (e0, n0), (e1, n1) in zip(pts, pts[1:]):
                steps = max(1, int(math.hypot(e1 - e0, n1 - n0)))
                for s in range(steps + 1):
                    _mark_circle(mask, h, e0 + (e1 - e0) * s / steps, n0 + (n1 - n0) * s / steps, r)
    return mask


def residential_road_mask(osm, h, line_buffer_m=3.0):
    """Cells on residential roads: inside area:highway=residential polygons or
    within line_buffer_m of highway=residential lines."""
    mask = bytearray(h['ncols'] * h['nrows'])
    for f in dedupe_areas(osm)['features']:
        p = f['properties']
        if p.get('area:highway') == 'residential':
            for ring in geojson_rings(f):
                poly = project_ring(ring)
                xs = [q[0] for q in poly]
                ys = [q[1] for q in poly]
                cs = h['cellsize']
                for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                                 min(h['nrows'], int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
                    n = h['origin_y'] + (row + 0.5) * cs
                    for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                                     min(h['ncols'], int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                        e = h['origin_x'] + (col + 0.5) * cs
                        if point_in_poly(e, n, poly):
                            mask[row * h['ncols'] + col] = 1
        elif p.get('highway') == 'residential' and f['geometry']['type'] == 'LineString':
            pts = [wgs84_to_utm33(lat, lon) for lon, lat in f['geometry']['coordinates']]
            for (e0, n0), (e1, n1) in zip(pts, pts[1:]):
                steps = max(1, int(math.hypot(e1 - e0, n1 - n0)))
                for s in range(steps + 1):
                    _mark_circle(mask, h, e0 + (e1 - e0) * s / steps, n0 + (n1 - n0) * s / steps, line_buffer_m)
    return mask


PROTECTED_AREA_DIFF_M = 1.5  # area:highway polygon with median masked DOM-DGM >= this is elevated


def protected_surface_mask(dom_grid, dgm_grid, osm, obj_mask=None):
    """Cells on protected, annotated surfaces: man_made=bridge polygons, layer=1
    area:highway polygons, elevated area:highway polygons (median masked DOM-DGM
    >= PROTECTED_AREA_DIFF_M), and building footprints. The DOM is kept there by
    design (bridges/ramps/embankments annotate the DGM); everywhere else the
    filtered DOM should reproduce the DGM."""
    h, domv = dom_grid
    _, dgmv = dgm_grid
    nc, nr, cs = h['ncols'], h['nrows'], h['cellsize']
    mask = bytearray(nc * nr)

    def mark_poly(poly):
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                         min(nr, int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                             min(nc, int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                e = h['origin_x'] + (col + 0.5) * cs
                if point_in_poly(e, n, poly):
                    mask[row * nc + col] = 1

    def area_diff_median(poly, inset=2.0):
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        vals = []
        for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                         min(nr, int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                             min(nc, int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                e = h['origin_x'] + (col + 0.5) * cs
                idx = row * nc + col
                if point_in_poly(e, n, poly) and dist_to_poly_edges(e, n, poly) >= inset \
                        and (obj_mask is None or not obj_mask[idx]):
                    vals.append(domv[idx] - dgmv[idx])
        if not vals:
            return None
        vals.sort()
        return vals[len(vals) // 2]

    for poly in bridge_polygons(osm):
        mark_poly(poly)
    for f in dedupe_areas(osm)['features']:
        p = f['properties']
        if 'area:highway' not in p:
            continue
        is_l1 = str(p.get('layer')) == '1'
        for ring in geojson_rings(f):
            poly = project_ring(ring)
            med = area_diff_median(poly)
            if is_l1 or (med is not None and med >= PROTECTED_AREA_DIFF_M):
                mark_poly(poly)
    for poly in building_polys():
        mark_poly(poly)
    return mask


def mask_at(mask, h, e, n):
    cs = h['cellsize']
    col = min(max(int((e - h['origin_x']) / cs - 0.5), 0), h['ncols'] - 1)
    row = min(max(int((n - h['origin_y']) / cs - 0.5), 0), h['nrows'] - 1)
    return mask[row * h['ncols'] + col] == 1


def sample(grid, e, n):
    h, vals = grid
    nc, nr = h['ncols'], h['nrows']
    nodata = h['nodata']
    cs = h['cellsize']
    col = (e - h['origin_x']) / cs - 0.5
    row = (n - h['origin_y']) / cs - 0.5
    col = min(max(col, 0.0), nc - 1.0 - 1e-9)
    row = min(max(row, 0.0), nr - 1.0 - 1e-9)
    c0 = int(math.floor(col))
    r0 = int(math.floor(row))
    c1 = min(c0 + 1, nc - 1)
    r1 = min(r0 + 1, nr - 1)
    fx = col - c0
    fy = row - r0
    corners = [(c0, r0), (c1, r0), (c0, r1), (c1, r1)]
    wts = [(1 - fx) * (1 - fy), fx * (1 - fy), (1 - fx) * fy, fx * fy]
    cells = [vals[r * nc + c] for c, r in corners]
    valid = [i for i, v in enumerate(cells) if v != nodata]
    if not valid:
        v = nearest_valid(grid, e, n)
        return v if v is not None else min(x for x in vals if x != nodata)
    if len(valid) < 4:
        return cells[valid[0]]
    return sum(cells[i] * wts[i] for i in range(4))


def nearest_valid(grid, e, n, max_radius=100):
    h, vals = grid
    nc, nr = h['ncols'], h['nrows']
    nodata = h['nodata']
    cs = h['cellsize']
    col = int((e - h['origin_x']) / cs - 0.5)
    row = int((n - h['origin_y']) / cs - 0.5)
    for rad in range(1, max_radius):
        best = None
        for dr in range(-rad, rad + 1):
            for dc in range(-rad, rad + 1):
                if max(abs(dr), abs(dc)) != rad:
                    continue
                c, r = col + dc, row + dr
                if 0 <= c < nc and 0 <= r < nr:
                    v = vals[r * nc + c]
                    if v != nodata:
                        d = rad
                        if best is None or d < best[0]:
                            best = (d, v)
        if best:
            return best[1]
    return None


def point_in_poly(x, y, poly):
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def dist_to_poly_edges(x, y, poly):
    best = float('inf')
    j = len(poly) - 1
    for i in range(len(poly)):
        x1, y1 = poly[j]
        x2, y2 = poly[i]
        dx, dy = x2 - x1, y2 - y1
        if dx == 0 and dy == 0:
            d = math.hypot(x - x1, y - y1)
        else:
            t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy)))
            d = math.hypot(x - (x1 + t * dx), y - (y1 + t * dy))
        best = min(best, d)
        j = i
    return best


def geojson_rings(feature):
    g = feature['geometry']
    if g['type'] == 'Polygon':
        return [g['coordinates'][0]]
    if g['type'] == 'GeometryCollection':
        rings = []
        for gg in g['geometries']:
            if gg['type'] == 'Polygon':
                rings.append(gg['coordinates'][0])
        return rings
    return []


def project_ring(ring_wgs84):
    return [wgs84_to_utm33(lat, lon) for lon, lat in ring_wgs84]


def dedupe_areas(osm):
    def is_area(f):
        p = f['properties']
        return 'area:highway' in p or p.get('man_made') == 'bridge'
    infos = []
    for f in osm['features']:
        if not is_area(f):
            continue
        rings = geojson_rings(f)
        s = {f'{lon},{lat}' for lon, lat in rings[0]} if rings else set()
        infos.append((f, s))
    keep = set()
    kept = []
    for f, s in infos:
        if f['properties'].get('man_made') == 'bridge' or len(s) < 8:
            keep.add(id(f))
            kept.append((f, s))
            continue
        dup = False
        for _, ks in kept:
            if len(ks) < 8:
                continue
            inter = len(s & ks)
            if inter >= 0.9 * min(len(s), len(ks)):
                dup = True
                break
        if dup:
            continue
        keep.add(id(f))
        kept.append((f, s))
    return {'type': 'FeatureCollection',
            'features': [f for f in osm['features'] if not is_area(f) or id(f) in keep]}


def bridge_polygons(osm):
    out = []
    for f in osm['features']:
        if f['properties'].get('man_made') == 'bridge':
            for ring in geojson_rings(f):
                out.append(project_ring(ring))
    return out


def in_bridge_mask(x, y, bridge_polys, buffer_m=BRIDGE_BUFFER):
    for poly in bridge_polys:
        if point_in_poly(x, y, poly):
            return True
        if dist_to_poly_edges(x, y, poly) <= buffer_m:
            return True
    return False


def dist_to_bridge_outline(x, y, bridge_polys):
    return min(dist_to_poly_edges(x, y, poly) for poly in bridge_polys)


def dom_window_median(dom_grid, e, n, r=2, mask=None):
    h = dom_grid[0]
    all_vals = []
    vals = []
    for dn in range(-r, r + 1):
        for de in range(-r, r + 1):
            v = sample(dom_grid, e + de, n + dn)
            all_vals.append(v)
            if mask is None or not mask_at(mask, h, e + de, n + dn):
                vals.append(v)
    if len(vals) < 5:
        vals = all_vals
    vals.sort()
    return vals[len(vals) // 2]


def on_structure(e, n, props, dgm, bridge_polys, kind='line', line_ramp=False):
    if props.get('man_made') == 'bridge' or props.get('bridge') == 'yes':
        return True
    if in_bridge_mask(e, n, bridge_polys) and str(props.get('layer')) == '1':
        return True
    if kind != 'line':
        return False
    layer = props.get('layer')
    try:
        if layer is not None and float(layer) < 0:
            return False
    except (TypeError, ValueError):
        pass
    if not line_ramp:
        return False
    cls = props.get('highway') or props.get('area:highway')
    if cls in VEHICULAR and dist_to_bridge_outline(e, n, bridge_polys) <= RAMP_RADIUS:
        return True
    return False


def line_is_ramp(pts, props, dgm_grid, dom_grid, bridge_polys, dom_mask=None):
    cls = props.get('highway') or props.get('area:highway')
    if cls not in VEHICULAR:
        return False
    layer = props.get('layer')
    try:
        if layer is not None and float(layer) < 0:
            return False
    except (TypeError, ValueError):
        pass
    if not pts or min(dist_to_bridge_outline(e, n, bridge_polys) for e, n in pts) > TOUCH_RADIUS:
        return False
    for e, n in pts:
        if dist_to_bridge_outline(e, n, bridge_polys) > RAMP_RADIUS:
            continue
        if dom_window_median(dom_grid, e, n, mask=dom_mask) - sample(dgm_grid, e, n) >= STRUCT_DIFF:
            return True
    return False


def area_inset_dom_median(dom_grid, poly, inset_m=BRIDGE_BUFFER, mask=None):
    h, vals = dom_grid
    nc = h['ncols']
    cs = h['cellsize']
    col0, col1, row0, row1 = _cell_range(h, poly)
    inside = []
    inside_all = []
    for row in range(row0, row1 + 1):
        n = h['origin_y'] + (row + 0.5) * cs
        for col in range(col0, col1 + 1):
            e = h['origin_x'] + (col + 0.5) * cs
            if point_in_poly(e, n, poly) and dist_to_poly_edges(e, n, poly) >= inset_m:
                v = vals[row * nc + col]
                if v != h['nodata']:
                    inside_all.append(v)
                    if mask is None or not mask_at(mask, h, e, n):
                        inside.append(v)
    if not inside:
        inside = inside_all
    if not inside:
        return None
    inside.sort()
    return inside[len(inside) // 2]


def _cell_range(h, poly):
    cs = h['cellsize']
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    col0 = max(0, int((min(xs) - h['origin_x']) / cs - 0.5))
    col1 = min(h['ncols'] - 1, int((max(xs) - h['origin_x']) / cs - 0.5) + 1)
    row0 = max(0, int((min(ys) - h['origin_y']) / cs - 0.5))
    row1 = min(h['nrows'] - 1, int((max(ys) - h['origin_y']) / cs - 0.5) + 1)
    return col0, col1, row0, row1


def deck_medians(dom_grid, bridge_polys, inset_m=BRIDGE_BUFFER, mask=None):
    h = dom_grid[0]
    nc = h['ncols']
    cs = h['cellsize']
    medians = []
    for poly in bridge_polys:
        col0, col1, row0, row1 = _cell_range(h, poly)
        vals = []
        vals_all = []
        for row in range(row0, row1 + 1):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(col0, col1 + 1):
                e = h['origin_x'] + (col + 0.5) * cs
                if point_in_poly(e, n, poly) and dist_to_poly_edges(e, n, poly) >= inset_m:
                    v = dom_grid[1][row * nc + col]
                    if v != h['nodata']:
                        vals_all.append(v)
                        if mask is None or not mask_at(mask, h, e, n):
                            vals.append(v)
        if not vals:
            vals = vals_all
        if vals:
            vals.sort()
            medians.append(vals[len(vals) // 2])
        else:
            medians.append(None)
    return medians


def polygon_centroid(poly):
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return sum(xs) / len(xs), sum(ys) / len(ys)


def inset_sample_point(e, n, poly, margin=POLY_SAMPLE_MARGIN):
    cx, cy = polygon_centroid(poly)
    dx, dy = cx - e, cy - n
    length = math.hypot(dx, dy)
    if length == 0:
        return e, n
    m = margin
    for _ in range(6):
        sx, sy = e + dx / length * m, n + dy / length * m
        if point_in_poly(sx, sy, poly):
            return sx, sy
        m /= 2
    return e, n


def deck_at(e, n, bridge_polys, deck_med):
    for i, poly in enumerate(bridge_polys):
        if point_in_poly(e, n, poly):
            return deck_med[i]
    return None


def _neg_layer(props):
    layer = props.get('layer')
    try:
        return layer is not None and float(layer) < 0
    except (TypeError, ValueError):
        return False


def assign_height(dgm_grid, dom_grid, e, n, props, bridge_polys, deck_med, buffer_m=BRIDGE_BUFFER,
                  poly=None, kind='line', area_dom_med=None, dom_mask=None, line_ramp=False,
                  domf_grid=None):
    se, sn = (e, n)
    if poly is not None:
        se, sn = inset_sample_point(e, n, poly)
    dgm = sample(dgm_grid, se, sn)
    dom = sample(dom_grid, se, sn)
    props = props or {}
    bridge_tag = props.get('man_made') == 'bridge' or props.get('bridge') == 'yes'
    l1 = (not bridge_tag) and in_bridge_mask(e, n, bridge_polys, buffer_m) and str(props.get('layer')) == '1'
    dom_med = None
    if kind == 'line' and not bridge_tag and line_ramp:
        cls = props.get('highway') or props.get('area:highway')
        if cls in VEHICULAR and dist_to_bridge_outline(e, n, bridge_polys) <= RAMP_RADIUS:
            dom_med = dom_window_median(dom_grid, se, sn, mask=dom_mask)
    if not on_structure(e, n, props, dgm, bridge_polys, kind=kind, line_ramp=line_ramp):
        # default elevation: the filtered DOM (objects masked back to DGM); under
        # the bridge footprint and for negative layers the DGM stays authoritative
        if domf_grid is not None and not _neg_layer(props) and not in_bridge_mask(e, n, bridge_polys, buffer_m):
            height = max(sample(domf_grid, se, sn), dgm)
        else:
            height = dgm
        return {'height': height, 'dgm': dgm, 'dom': dom, 'on_bridge': False}
    med = max((m for m in deck_med if m is not None), default=None)
    if dom_med is not None and not bridge_tag and not l1:
        top = dom_med
    elif kind == 'area' and area_dom_med is not None:
        top = area_dom_med
    elif bridge_tag or l1:
        top = deck_at(e, n, bridge_polys, deck_med)
        if top is None:
            top = dom_window_median(dom_grid, se, sn, mask=dom_mask)
    else:
        top = dom_window_median(dom_grid, se, sn, mask=dom_mask)
    if med is not None:
        top = min(max(top, dgm), med + DECK_CLAMP)
    else:
        top = max(top, dgm)
    return {'height': top, 'dgm': dgm, 'dom': dom, 'on_bridge': True}
