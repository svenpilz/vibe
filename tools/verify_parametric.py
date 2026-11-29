"""Optical verification of the parametric scene (see docs/parametric-model.md):
"does it look like OSM from above, with correct heights?"

Rasterizes the raw OSM extract and the fitted parametric scene into the same 1 m
masks (per class: building / road_area / junction / bridge / road_line / railway),
computes precision / recall / IoU, checks vertical visibility of every elevated
primitive against the robust DOM (visible from above: top >= robust DOM - 1 m)
and ground features against the DGM, and writes overlay + height-colored top-down
and oblique PNGs plus a metrics JSON into data/raw/.

Usage: python3 tools/verify_parametric.py [window|region]   (window = default, fast)
Stdlib only.
"""
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import heightfield as hf
import pngio
import parametric_model as pm

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')
RAW = os.path.join(DATA, 'raw')

CLASSES = ['building', 'road_area', 'junction', 'bridge', 'road_line', 'railway']
VISIBLE_TOL_M = 1.0
GROUND_TOL_M = 0.5


def load_json(name, base=DATA):
    with open(os.path.join(base, name), encoding='utf-8') as f:
        return json.load(f)


def grids_for(mode):
    if mode == 'window':
        return (pm.load_grid_arr('dgm_friedenauer_bruecke'),
                pm.load_grid_arr('dom_friedenauer_bruecke'),
                'parametric_scene_window.json')
    return (pm.load_grid_arr('dgm_osm_region'),
            pm.load_grid_arr('dom_osm_region'),
            'parametric_scene.json')


def cls_of_osm_feature(f, buildings_feats):
    p = f['properties']
    if f['geometry']['type'] == 'LineString':
        if p.get('railway') in pm.RAILWAY_RENDER:
            return 'railway'
        if p.get('highway') and pm.renderable(p):
            return 'road_line'
        return None
    if p.get('man_made') == 'bridge':
        return 'bridge'
    if 'area:highway' in p:
        if p.get('junction') is not None or p['area:highway'] == 'junction':
            return 'junction'
        return 'road_area'
    return None


def cls_of_prim(p):
    return {'building': 'building', 'bridge': 'bridge', 'junction': 'junction',
            'area': 'road_area', 'railway': 'railway', 'street': 'road_line',
            'marking': 'road_line'}[p['type']]  # markings are visual only, not stamped below


def to_utm_line(line):
    return [(x + hf.BRIDGE_E, hf.BRIDGE_N - z) for x, z in line]


def to_utm_ring(ring):
    return [(x + hf.BRIDGE_E, hf.BRIDGE_N - z) for x, z in ring]


def mark_poly(mask, h, poly):
    nc, cs = h['ncols'], h['cellsize']
    xs = [q[0] for q in poly]
    ys = [q[1] for q in poly]
    for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                     min(h['nrows'], int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
        n = h['origin_y'] + (row + 0.5) * cs
        for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                         min(nc, int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
            e = h['origin_x'] + (col + 0.5) * cs
            if hf.point_in_poly(e, n, poly):
                mask[row * nc + col] = 1


def mark_line(mask, h, pts, width_m):
    nc, cs = h['ncols'], h['cellsize']
    r = width_m / 2.0
    for (e0, n0), (e1, n1) in zip(pts, pts[1:]):
        steps = max(1, int(math.hypot(e1 - e0, n1 - n0) / max(0.5, r / 2)))
        for s in range(steps + 1):
            e, n = e0 + (e1 - e0) * s / steps, n0 + (n1 - n0) * s / steps
            for row in range(max(0, int((n - r - h['origin_y']) / cs - 0.5)),
                             min(h['nrows'], int((n + r - h['origin_y']) / cs - 0.5) + 2)):
                nn = h['origin_y'] + (row + 0.5) * cs
                for col in range(max(0, int((e - r - h['origin_x']) / cs - 0.5)),
                                 min(nc, int((e + r - h['origin_x']) / cs - 0.5) + 2)):
                    ee = h['origin_x'] + (col + 0.5) * cs
                    if math.hypot(ee - e, nn - n) <= r:
                        mask[row * nc + col] = 1


def build_masks(mode, stride=1):
    """(header, {cls: ref_mask}, {cls: model_mask}) rasterized over the grid."""
    dgm, dom, scene_name = grids_for(mode)
    h = dgm[0]
    nc, nr = h['ncols'], h['nrows']
    if stride > 1:
        # downsampled raster grid: cell centers on a coarser lattice
        h = dict(h)
        h['cellsize'] = h['cellsize'] * stride
        h['ncols'] = nc // stride
        h['nrows'] = nr // stride
        nc, nr = h['ncols'], h['nrows']
    osm = hf.load_osm()
    buildings = load_json('osm_buildings_friedenauer_bruecke.geojson')
    scene = load_json(scene_name)

    ref = {c: bytearray(nc * nr) for c in CLASSES}
    model = {c: bytearray(nc * nr) for c in CLASSES}

    def rasterize(mask_dict, e0, n0, e1, n1):
        # map UTM to raster coords with the (possibly strided) header
        return ((e0 - h['origin_x']) / h['cellsize'] - 0.5,
                (n0 - h['origin_y']) / h['cellsize'] - 0.5)

    def mark_poly_h(mask, poly):
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        cs = h['cellsize']
        for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                         min(nr, int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                             min(nc, int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                e = h['origin_x'] + (col + 0.5) * cs
                if hf.point_in_poly(e, n, poly):
                    mask[row * nc + col] = 1

    def mark_line_h(mask, pts, width_m):
        cs = h['cellsize']
        r = width_m / 2.0
        for (e0, n0), (e1, n1) in zip(pts, pts[1:]):
            steps = max(1, int(math.hypot(e1 - e0, n1 - n0) / max(0.5, r / 2)))
            for s in range(steps + 1):
                e, n = e0 + (e1 - e0) * s / steps, n0 + (n1 - n0) * s / steps
                for row in range(max(0, int((n - r - h['origin_y']) / cs - 0.5)),
                                 min(nr, int((n + r - h['origin_y']) / cs - 0.5) + 2)):
                    nn = h['origin_y'] + (row + 0.5) * cs
                    for col in range(max(0, int((e - r - h['origin_x']) / cs - 0.5)),
                                     min(nc, int((e + r - h['origin_x']) / cs - 0.5) + 2)):
                        ee = h['origin_x'] + (col + 0.5) * cs
                        if math.hypot(ee - e, nn - n) <= r:
                            mask[row * nc + col] = 1

    # area:highway polygons by class+layer - used to suppress covered centerlines
    # in the reference exactly like the model does (main branch centerline rule)
    area_infos = []
    for f in hf.dedupe_areas(osm)['features']:
        p = f['properties']
        if 'area:highway' not in p:
            continue
        rings = hf.geojson_rings(f)
        if not rings:
            continue
        poly = hf.project_ring(rings[0])
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        area_infos.append((p.get('area:highway'), int(float(p.get('layer') or 0)),
                           poly, (min(xs), min(ys), max(xs), max(ys))))

    def covered(cls, layer, e, n):
        for acls, alayer, poly, (x0, y0, x1, y1) in area_infos:
            if acls != cls or alayer != layer:
                continue
            if e < x0 or e > x1 or n < y0 or n > y1:
                continue
            if hf.point_in_poly(e, n, poly):
                return True
        return False

    for f in osm['features']:
        c = cls_of_osm_feature(f, buildings)
        if c is None:
            continue
        p = f['properties']
        g = f['geometry']
        if g['type'] == 'LineString':
            pts = [hf.wgs84_to_utm33(lat, lon) for lon, lat in g['coordinates']]
            if c == 'road_line':
                mid = pts[len(pts) // 2]
                if covered(p.get('highway'), int(float(p.get('layer') or 0)), mid[0], mid[1]):
                    continue  # suppressed: the area polygon represents this road
            w = pm.RAILWAY_WIDTH_M.get(p.get('railway'), 3.0) if c == 'railway' else pm.road_width(p)
            mark_line_h(ref[c], pts, w)
        else:
            for ring in hf.geojson_rings(f):
                mark_poly_h(ref[c], hf.project_ring(ring))
    for f in buildings['features']:
        mark_poly_h(ref['building'], hf.project_ring(f['geometry']['coordinates'][0]))

    for prim in scene['primitives']:
        if prim['type'] == 'marking':
            continue  # lane markings sit on the covering area - not a separate mask class
        c = cls_of_prim(prim)
        if prim['type'] in ('street', 'railway'):
            mark_line_h(model[c], to_utm_line(prim['line']), prim['width'])
        else:
            rings = prim['rings'] if 'rings' in prim else [prim['ring']]
            for ring in rings:
                mark_poly_h(model[c], to_utm_ring(ring))
    return h, ref, model


def iou_metrics(ref, model):
    out = {}
    for c in CLASSES:
        r, m = ref[c], model[c]
        inter = sum(1 for a, b in zip(r, m) if a and b)
        union = sum(1 for a, b in zip(r, m) if a or b)
        rp = sum(r)
        mp = sum(m)
        out[c] = {'ref_px': rp, 'model_px': mp, 'intersection': inter, 'union': union,
                  'precision': round(inter / mp, 4) if mp else None,
                  'recall': round(inter / rp, 4) if rp else None,
                  'iou': round(inter / union, 4) if union else None}
    r_any = bytearray(len(ref[CLASSES[0]]))
    m_any = bytearray(len(ref[CLASSES[0]]))
    for c in CLASSES:
        r_any = bytearray(a | b for a, b in zip(r_any, ref[c]))
        m_any = bytearray(a | b for a, b in zip(m_any, model[c]))
    inter = sum(1 for a, b in zip(r_any, m_any) if a and b)
    union = sum(1 for a, b in zip(r_any, m_any) if a or b)
    out['overall'] = {'intersection': inter, 'union': union,
                      'iou': round(inter / union, 4) if union else None}
    return out


def vertical_checks(scene, dgm, dom, obj_mask):
    """Elevated primitives must be visible from above (top >= robust DOM - 1 m);
    ground features must sit on the DGM."""
    metrics = {'elevated': {}, 'ground_lines': {}}
    elevated = {'bridge': [], 'viaduct': [], 'ramp': []}
    for prim in scene['primitives']:
        kind = prim.get('kind')
        if prim['type'] == 'bridge':
            ring = to_utm_ring(prim['ring'])
            robust = hf.area_inset_dom_median(dom, ring, mask=obj_mask)
            elevated['bridge'].append(None if robust is None else prim['deck'] - (robust - VISIBLE_TOL_M))
        elif kind in ('viaduct', 'ramp') and prim['type'] in ('street', 'railway'):
            pts = to_utm_line(prim['line'])
            tops = prim['heights']
            diffs = []
            for (e, n), t in zip(pts, tops):
                if pm.in_grid(dom[0], e, n):
                    robust = hf.dom_window_median(dom, e, n, mask=obj_mask)
                    diffs.append(t - (robust - VISIBLE_TOL_M))
            if diffs:
                diffs.sort()
                elevated[kind].append(diffs[len(diffs) // 2])
    for kind, vals in elevated.items():
        vals = [v for v in vals if v is not None]
        metrics['elevated'][kind] = {
            'n': len(vals),
            'visible_frac': round(sum(1 for v in vals if v >= 0) / len(vals), 4) if vals else None,
            'median_margin_m': round(sorted(vals)[len(vals) // 2], 3) if vals else None}
    g_diffs = []
    for prim in scene['primitives']:
        if prim.get('kind') == 'ground' and prim['type'] in ('street', 'railway'):
            pts = to_utm_line(prim['line'])
            ds = [t - hf.sample(dgm, e, n) for (e, n), t in zip(pts, prim['heights'])
                  if pm.in_grid(dgm[0], e, n)]
            if ds:
                g_diffs.append(pm.median([abs(d) for d in ds]))
    if g_diffs:
        g_diffs.sort()
        metrics['ground_lines'] = {'n': len(g_diffs),
                                   'median_abs_diff_m': round(g_diffs[len(g_diffs) // 2], 3)}
    return metrics


def lut_color(lut, v):
    c = lut(v)
    return (c[0], c[1], c[2])


def render_topdown_pngs(h, ref, model, scene, dgm, lut, out_prefix):
    nc, nr = h['ncols'], h['nrows']
    # overlay: green both, red model-only, blue ref-only
    rgb = bytearray(nc * nr * 3)
    r_any = bytearray(nc * nr)
    m_any = bytearray(nc * nr)
    for c in CLASSES:
        r_any = bytearray(a | b for a, b in zip(r_any, ref[c]))
        m_any = bytearray(a | b for a, b in zip(m_any, model[c]))
    for i in range(nc * nr):
        if r_any[i] and m_any[i]:
            rgb[i * 3:i * 3 + 3] = bytes((60, 180, 75))
        elif m_any[i]:
            rgb[i * 3:i * 3 + 3] = bytes((230, 60, 60))
        elif r_any[i]:
            rgb[i * 3:i * 3 + 3] = bytes((60, 100, 230))
        else:
            rgb[i * 3:i * 3 + 3] = bytes((245, 245, 245))
    pngio.write_png(f'{out_prefix}_overlay.png', nc, nr, rgb)

    # height-colored top-down: DGM background, primitives at their fitted top
    h_dgm = dgm[0]
    rgb2 = bytearray(nc * nr * 3)
    # sample the real DGM (finer grid) per raster cell center
    for row in range(nr):
        for col in range(nc):
            e = h['origin_x'] + (col + 0.5) * h['cellsize']
            n = h['origin_y'] + (row + 0.5) * h['cellsize']
            v = hf.sample(dgm, e, n) if pm.in_grid(h_dgm, e, n) else 0
            rgb2[(row * nc + col) * 3:(row * nc + col) * 3 + 3] = bytes(lut_color(lut, v))

    def paint_poly(ring, height):
        poly = to_utm_ring(ring)
        cs = h['cellsize']
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        col = lut_color(lut, height)
        for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                         min(nr, int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
            n = h['origin_y'] + (row + 0.5) * cs
            for col_i in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                               min(nc, int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                e = h['origin_x'] + (col_i + 0.5) * cs
                if hf.point_in_poly(e, n, poly):
                    rgb2[(row * nc + col_i) * 3:(row * nc + col_i) * 3 + 3] = bytes(col)

    def paint_line(pts, heights, width_m):
        cs = h['cellsize']
        r = width_m / 2.0
        for (e0, n0), (e1, n1), t in zip(pts, pts[1:], heights):
            col = lut_color(lut, t)
            steps = max(1, int(math.hypot(e1 - e0, n1 - n0) / max(0.5, r / 2)))
            for s in range(steps + 1):
                e, n = e0 + (e1 - e0) * s / steps, n0 + (n1 - n0) * s / steps
                for row in range(max(0, int((n - r - h['origin_y']) / cs - 0.5)),
                                 min(nr, int((n + r - h['origin_y']) / cs - 0.5) + 2)):
                    nn = h['origin_y'] + (row + 0.5) * cs
                    for col_i in range(max(0, int((e - r - h['origin_x']) / cs - 0.5)),
                                       min(nc, int((e + r - h['origin_x']) / cs - 0.5) + 2)):
                        ee = h['origin_x'] + (col_i + 0.5) * cs
                        if math.hypot(ee - e, nn - n) <= r:
                            rgb2[(row * nc + col_i) * 3:(row * nc + col_i) * 3 + 3] = bytes(col)

    for prim in scene['primitives']:
        if prim['type'] == 'building':
            paint_poly(prim['ring'], prim['roof'])
        elif prim['type'] == 'bridge':
            paint_poly(prim['ring'], prim['deck'])
        elif prim['type'] in ('area', 'junction'):
            for ring in prim['rings']:
                paint_poly(ring, prim['height'])
        else:
            paint_line(to_utm_line(prim['line']), prim['heights'], prim['width'])
    pngio.write_png(f'{out_prefix}_topdown_heights.png', nc, nr, rgb2)


def render_oblique_png(scene, dgm, out_path, W=900, H=640):
    """Simple painter's-algorithm oblique render: terrain top-down-projected is
    skipped; draws building walls + roofs, slabs, bridge decks, road ribbons."""
    px, py, pz = -150, 95, -215
    tx, ty, tz = 0, 48, 0
    f = [tx - px, ty - py, tz - pz]
    fl = math.sqrt(sum(v * v for v in f))
    f = [v / fl for v in f]
    r = [-f[2], 0, f[0]]
    rl = math.sqrt(sum(v * v for v in r)) or 1
    r = [v / rl for v in r]
    u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]]
    t = math.tan(math.radians(55 / 2))

    def project(p):
        d = [p[0] - px, p[1] - py, p[2] - pz]
        z = sum(d[i] * f[i] for i in range(3))
        if z <= 0.1:
            return None
        return (sum(d[i] * r[i] for i in range(3)) / (z * t) * (H / 2) + W / 2,
                -(sum(d[i] * u[i] for i in range(3)) / (z * t) * (H / 2)) + H / 2, z)

    img = [[(223, 228, 234) for _ in range(W)] for _ in range(H)]

    def fill_tri(a, b, c, col):
        xs = [a[0], b[0], c[0]]
        ys = [a[1], b[1], c[1]]
        x0, x1 = max(0, int(min(xs))), min(W - 1, int(max(xs)))
        y0, y1 = max(0, int(min(ys))), min(H - 1, int(max(ys)))
        if x1 < x0 or y1 < y0:
            return
        d = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(d) < 1e-9:
            return
        for y in range(y0, y1 + 1):
            row = img[y]
            for x in range(x0, x1 + 1):
                w1 = ((b[1] - c[1]) * (x - c[0]) + (c[0] - b[0]) * (y - c[1])) / d
                w2 = ((c[1] - a[1]) * (x - c[0]) + (a[0] - c[0]) * (y - c[1])) / d
                if w1 >= -1e-6 and w2 >= -1e-6 and w1 + w2 <= 1 + 1e-6:
                    row[x] = col

    quads = []  # (depth, a, b, c, col) triangles
    for prim in scene['primitives']:
        if prim['type'] == 'building':
            ring = prim['ring']
            n = len(ring) - 1 if ring[0] == ring[-1] else len(ring)
            top = [(x, prim['roof'], z) for x, z in ring[:n]]
            bot = [(x, prim['base'], z) for x, z in ring[:n]]
            pr_t = [project(q) for q in top]
            pr_b = [project(q) for q in bot]
            if all(pr_t):
                for i in range(1, n - 1):
                    a, b, c = pr_t[0], pr_t[i], pr_t[i + 1]
                    quads.append(((a[2] + b[2] + c[2]) / 3, a, b, c, (196, 188, 172)))
            if all(pr_t) and all(pr_b):
                for i in range(n):
                    j = (i + 1) % n
                    quads.append(((pr_t[i][2] + pr_b[j][2]) / 2, pr_t[i], pr_b[i], pr_b[j], (150, 140, 125)))
                    quads.append(((pr_t[i][2] + pr_b[j][2]) / 2, pr_t[i], pr_b[j], pr_t[j], (150, 140, 125)))
        elif prim['type'] in ('area', 'junction', 'bridge'):
            rings = prim['rings'] if 'rings' in prim else [prim['ring']]
            hgt = prim['deck'] if prim['type'] == 'bridge' else prim['height']
            col = (138, 143, 152) if prim['type'] == 'bridge' else (176, 170, 160)
            for ring in rings:
                n = len(ring) - 1 if ring[0] == ring[-1] else len(ring)
                pts = [(x, hgt, z) for x, z in ring[:n]]
                pr = [project(q) for q in pts]
                if all(pr):
                    for i in range(1, n - 1):
                        a, b, c = pr[0], pr[i], pr[i + 1]
                        quads.append(((a[2] + b[2] + c[2]) / 3, a, b, c, col))
    quads.sort(key=lambda q: -q[0])
    for _, a, b, c, col in quads:
        fill_tri(a, b, c, col)
    # roads/rails on top as lines
    for prim in scene['primitives']:
        if prim['type'] in ('street', 'railway'):
            pts = [(x, t, z) for (x, z), t in zip(prim['line'], prim['heights'])]
            pr = [project(q) for q in pts]
            col = (58, 61, 68) if prim['type'] == 'railway' else (110, 110, 110)
            for a, b in zip(pr, pr[1:]):
                if a and b:
                    steps = max(1, int(max(abs(b[0] - a[0]), abs(b[1] - a[1]))))
                    for i in range(steps + 1):
                        x, y = int(a[0] + (b[0] - a[0]) * i / steps), int(a[1] + (b[1] - a[1]) * i / steps)
                        if 0 <= x < W and 0 <= y < H:
                            img[y][x] = col
    rgb = bytearray(W * H * 3)
    for y in range(H):
        for x in range(W):
            rgb[(y * W + x) * 3:(y * W + x) * 3 + 3] = bytes(img[y][x])
    pngio.write_png(out_path, W, H, rgb)


def verify(mode='window', stride=1):
    dgm, dom, scene_name = grids_for(mode)
    scene = load_json(scene_name)
    h, ref, model = build_masks(mode, stride)
    iou = iou_metrics(ref, model)
    objects = hf.load_objects()
    obj_mask = pm.build_object_mask(dom[0], objects)
    vert = vertical_checks(scene, dgm, dom, obj_mask)
    prefix = os.path.join(RAW, 'parametric_window' if mode == 'window' else 'parametric_region')
    lut = load_json('dgm_height_lut.json', RAW)['lut']

    def lut_fn(v):
        hs = [e[0] for e in lut]
        cols = [e[1] for e in lut]
        if v <= hs[0]:
            return cols[0]
        if v >= hs[-1]:
            return cols[-1]
        lo = 0
        while lo + 1 < len(hs) and hs[lo + 1] < v:
            lo += 1
        t = (v - hs[lo]) / (hs[lo + 1] - hs[lo])
        a, b = cols[lo], cols[lo + 1]
        return [round(a[i] + (b[i] - a[i]) * t) for i in range(3)]

    render_topdown_pngs(h, ref, model, scene, dgm, lut_fn, prefix)
    render_oblique_png(scene, dgm, prefix + '_oblique.png')
    metrics = {'mode': mode, 'stride': stride, 'iou': iou, 'vertical': vert}
    with open(prefix + '_verify_metrics.json', 'w', encoding='utf-8') as f:
        json.dump(metrics, f, indent=1)
    return metrics


def main(argv):
    mode = 'window'
    for a in argv[1:]:
        if a in ('window', 'region'):
            mode = a
    stride = 2 if mode == 'region' else 1
    m = verify(mode, stride)
    print(f'[{mode}] IoU:', json.dumps(m['iou'], indent=1))
    print(f'[{mode}] vertical:', json.dumps(m['vertical'], indent=1))


if __name__ == '__main__':
    main(sys.argv)
