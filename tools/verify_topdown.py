import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import heightfield as hf
import pngio

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(REPO, 'data', 'raw')

VISIBLE_TOL = 1.0


def feature_points(feature):
    g = feature['geometry']
    if g['type'] == 'LineString':
        return [hf.wgs84_to_utm33(lat, lon) for lon, lat in g['coordinates']], 'line', None
    rings = hf.geojson_rings(feature)
    pts = []
    for ring in rings:
        pts.extend(hf.wgs84_to_utm33(lat, lon) for lon, lat in ring)
    poly = hf.project_ring(rings[0]) if rings else None
    return pts, 'area', poly


def line_ramp(pts, props, bridges, dgm, dom, dom_mask):
    return hf.line_is_ramp(pts, props, dgm, dom, bridges, dom_mask=dom_mask)


def set_px(rgb, w, h, x, y, color):
    if 0 <= x < w and 0 <= y < h:
        d = (y * w + x) * 3
        rgb[d:d + 3] = bytes(color)


def draw_line(rgb, w, h, x0, y0, x1, y1, color, thick=1):
    dx = abs(x1 - x0)
    dy = -abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx + dy
    while True:
        for ox in range(-thick, thick + 1):
            for oy in range(-thick, thick + 1):
                set_px(rgb, w, h, x0 + ox, y0 + oy, color)
        if x0 == x1 and y0 == y1:
            break
        e2 = 2 * err
        if e2 >= dy:
            err += dy
            x0 += sx
        if e2 <= dx:
            err += dx
            y0 += sy


def main():
    dgm = hf.load_grid('dgm_friedenauer_bruecke')
    dgm_h = hf.load_grid('dgm_canyon_friedenauer_bruecke')
    dom = hf.load_grid('dom_friedenauer_bruecke')
    osm = hf.dedupe_areas(hf.load_osm())
    objects = hf.load_objects()
    dom_mask = hf.combined_dom_mask(dom, objects, dgm, osm)
    domf = hf.domf_grid(dom, dgm, osm, dom_mask)
    bridges = hf.bridge_polygons(osm)
    deck_med = hf.deck_medians(dom, bridges, mask=dom_mask)

    h = dgm[0]
    nc, nr = h['ncols'], h['nrows']

    deck_ref = max((m for m in deck_med if m is not None), default=None)
    total_verts = 0
    on_struct = 0
    violations = []
    unclamped = 0
    vcache = {}  # shared-vertex cache: adjacent objects sharing an OSM node get identical heights
    bmask = hf.building_mask(h)  # buildings occlude from above; exclude from the visibility reference
    for f in osm['features']:
        props = f['properties']
        pts, kind, poly = feature_points(f)
        amed = None
        aramp = False
        if kind == 'area' and poly:
            if props.get('man_made') == 'bridge' or str(props.get('layer')) == '1':
                amed = hf.area_inset_dom_median(dom, poly, mask=dom_mask)
            elif hf.area_is_ramp(poly, props, dgm, dom, bridges, dom_mask=dom_mask) \
                    or hf.area_on_dom(poly, props, dgm, dom, bridges, dom_mask=dom_mask):
                aramp = True
                amed = hf.area_inset_dom_median(dom, poly, mask=dom_mask)
        ramp = line_ramp(pts, props, bridges, dgm, dom, dom_mask) if kind == 'line' else False
        for e, n in pts:
            total_verts += 1
            a = hf.assign_height(dgm, dom, e, n, props, bridges, deck_med,
                                 poly=poly if kind == 'area' else None, kind=kind, area_dom_med=amed,
                                 dom_mask=dom_mask, line_ramp=ramp, domf_grid=domf, area_ramp=aramp,
                                 cache=vcache, dgm_canyon_grid=dgm_h)
            if a['on_bridge']:
                on_struct += 1
                # reference DOM for the visibility check: object-masked cells AND
                # building footprints are excluded (they legitimately occlude from
                # above). If too few unmasked cells remain in the window (e.g. the
                # vertex is under a tree crown), fall back to the DGM there - the
                # vertex IS occluded, which is fine.
                if kind == 'area' and amed is not None:
                    ref_dom = amed
                else:
                    ref_mask = bytearray(a | b for a, b in zip(dom_mask, bmask))
                    vals = []
                    for dn in range(-2, 3):
                        for de in range(-2, 3):
                            if not hf.mask_at(ref_mask, h, e + de, n + dn):
                                vals.append(hf.sample(dom, e + de, n + dn))
                    if len(vals) >= 3:
                        vals.sort()
                        ref_dom = vals[len(vals) // 2]
                    else:
                        ref_dom = hf.sample(dgm, e, n)
                if ref_dom - a['height'] > VISIBLE_TOL:
                    clamped = deck_ref is not None and a['height'] >= deck_ref + hf.DECK_CLAMP - 1e-6
                    deck_snapped = (hf.in_bridge_mask(e, n, bridges)
                                    and (str(props.get('layer')) == '1' or props.get('bridge') == 'yes'
                                         or props.get('man_made') == 'bridge'))
                    if not clamped and not deck_snapped:
                        unclamped += 1
                    violations.append({'osm_id': props.get('osm_id'), 'kind': kind,
                                       'e': round(e, 1), 'n': round(n, 1),
                                       'height': round(a['height'], 2), 'dom_window_med': round(ref_dom, 2),
                                       'dom_raw': round(a['dom'], 2),
                                       'clamped_outlier': clamped, 'deck_snapped': deck_snapped})

    w, hh, base = pngio.read_png(os.path.join(RAW, 'dom_ours_render.png'))
    rgb = bytearray(base)
    white = (255, 255, 255)
    red = (255, 0, 0)
    viol_set = {(v['e'], v['n']) for v in violations}
    for f in osm['features']:
        props = f['properties']
        pts, kind, poly = feature_points(f)
        amed = None
        if kind == 'area' and poly and (props.get('man_made') == 'bridge' or str(props.get('layer')) == '1'):
            amed = hf.area_inset_dom_median(dom, poly, mask=dom_mask)
        ramp = line_ramp(pts, props, bridges, dgm, dom, dom_mask) if kind == 'line' else False
        pix = []
        for e, n in pts:
            col = int(e - h['origin_x'])
            row = nr - 1 - int(n - h['origin_y'])
            pix.append((col, row))
            a = hf.assign_height(dgm, dom, e, n, props, bridges, deck_med,
                                 poly=poly if kind == 'area' else None, kind=kind, area_dom_med=amed,
                                 dom_mask=dom_mask, line_ramp=ramp, domf_grid=domf)
            color = red if (round(e, 1), round(n, 1)) in viol_set else white
            for ox in range(-1, 2):
                for oy in range(-1, 2):
                    set_px(rgb, w, hh, col + ox, row + oy, color)
        for i in range(len(pix) - 1):
            draw_line(rgb, w, hh, pix[i][0], pix[i][1], pix[i + 1][0], pix[i + 1][1], white, 0)
    out_png = os.path.join(RAW, 'topdown_dom_overlay.png')
    pngio.write_png(out_png, w, hh, bytes(rgb))

    metrics = {
        'view': 'top-down, DOM surface, all OSM elements overlaid',
        'dom_masked_cells': int(sum(dom_mask)),
        'elements': len(osm['features']),
        'vertices_total': total_verts,
        'vertices_on_structure': on_struct,
        'visibility_tol_m': VISIBLE_TOL,
        'on_structure_vertices_buried_below_robust_dom': len(violations),
        'on_structure_buried_unclamped': unclamped,
        'note': 'buried includes clamped outliers and deck-snapped (layer=1/bridge inside bridge mask, intentional flat deck); unclamped counts only the rest',
        'violations': violations[:50],
        'overlay': 'topdown_dom_overlay.png',
    }
    with open(os.path.join(RAW, 'topdown_metrics.json'), 'w', encoding='utf-8') as f:
        json.dump(metrics, f, indent=2)
    print(json.dumps({k: v for k, v in metrics.items() if k != 'violations'}, indent=2))
    print('violations:', len(violations))
    for v in violations[:20]:
        print('  ', v)


if __name__ == '__main__':
    main()
