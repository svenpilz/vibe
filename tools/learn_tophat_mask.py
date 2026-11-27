"""State-of-the-art raster object detection on the DOM: multi-scale
morphological top-hat (opening) on the DOM grid.

For each structuring-element scale s (square windows of increasing size),
opening_s(DOM) estimates the bare-earth/large-structure surface; the residual
DOM - opening_s(DOM) is large exactly where an object narrower than the window
sits on top (lamps, masts, small tree crowns, cars) and ~0 on wide flat
surfaces (roads, bridge decks, embankments, big roofs). The object mask is the
union over scales of (residual >= threshold). This is the classical
morphological top-hat / differential morphological profile approach
(cf. Geiss et al. 2015, IEEE TGRS, on top-hat by reconstruction for nDSM;
Pingel et al. SMRF for progressive window growth).

Outputs data/dom_tophat_mask.bin (+ .json metrics). Requires numpy only.
"""
import json
import math
import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import heightfield as hf

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')

SCALES = [2, 4, 6, 8, 10, 12]  # window half-widths in m; road polys and line buffers are cleared afterwards
ITERATIONS = 3            # peel repeatedly on the filtered field
                          # pass peels another layer of a big tree crown
THRESH = 2.0              # residual height in m that counts as an object
DIFF_MIN = 1.0            # only consider elevated cells (DOM - DGM)
LINE_BUFFER = 7.0         # clear this many m around ramp lines (narrow ramp ribbons)
EDGE_BAND = 3.0           # inside elevated non-bridge road areas, only this band
                          # around the polygon edge is protected (feature edges);
                          # interior object bumps are still detected


def opening_by_reconstruction(a, w):
    """Gray-scale opening by reconstruction: erode with a (2w+1) square SE, then
    geodesic dilation of the eroded marker under the original surface as mask.
    Unlike plain opening this preserves edges of wide flat structures (roads,
    decks), so only objects narrower than the SE show a top-hat residual
    (cf. Geiss et al. 2015, IEEE TGRS)."""
    from skimage.morphology import reconstruction, square
    from scipy.ndimage import grey_erosion
    se = square(2 * w + 1)
    eroded = grey_erosion(a, footprint=se, mode='nearest')
    return reconstruction(eroded, a, method='dilation')


def main():
    h, dom = hf.load_grid('dom_friedenauer_bruecke')
    _, dgm = hf.load_grid('dgm_friedenauer_bruecke')
    dom_a = np.array(dom, dtype=np.float64).reshape(h['nrows'], h['ncols'])
    dgm_a = np.array(dgm, dtype=np.float64).reshape(h['nrows'], h['ncols'])
    nodata = h['nodata']
    valid = (dom_a != nodata) & (dgm_a != nodata)
    diff = dom_a - dgm_a

    # iterative multi-scale top-hat: detect, replace detected cells by the
    # opened (terrain-estimated) surface, repeat -> peels big crowns layer by layer
    mask = np.zeros_like(dom_a, dtype=bool)
    dom_f = dom_a.copy()
    for it in range(ITERATIONS):
        residual = np.zeros_like(dom_a)
        best_op = None
        for w in SCALES:
            op = opening_by_reconstruction(dom_f, w)
            res = dom_f - op
            better = res > residual
            residual = np.where(better, res, residual)
            if best_op is None:
                best_op = op
            else:
                best_op = np.where(better, op, best_op)
        new_mask = (residual >= THRESH) & valid
        mask |= new_mask
        dom_f = np.where(new_mask, best_op, dom_f)
        print(f'  pass {it + 1}: newly masked {int(new_mask.sum())}, total {int(mask.sum())}')
    mask &= (diff >= DIFF_MIN)

    # protect kept surfaces from filtering: bridge decks, elevated road areas
    # (ramps - their feature edges must survive), layer=1 areas, buildings, and
    # a buffer around ramp lines so narrow ramp ribbons survive. Ground-level
    # roads (residential etc.) are NOT cleared: objects on them (trees, cars,
    # lamps) must be caught so the filtered DOM reproduces the DGM there.
    osm = hf.dedupe_areas(hf.load_osm())
    cs = h['cellsize']
    objects = hf.load_objects()
    geom = hf.build_dom_mask((h, dom), objects)
    geom_a = np.array(geom, dtype=bool).reshape(h['nrows'], h['ncols'])
    bridges = hf.bridge_polygons(osm)

    def area_diff_median(poly):
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        vals = []
        for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                         min(h['nrows'], int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                             min(h['ncols'], int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                e = h['origin_x'] + (col + 0.5) * cs
                if hf.point_in_poly(e, n, poly) and hf.dist_to_poly_edges(e, n, poly) >= 2.0 \
                        and not geom_a[row, col]:
                    vals.append(float(diff[row, col]))
        if not vals:
            return None
        vals.sort()
        return vals[len(vals) // 2]

    protected_polys = list(bridges)
    full_clear_ids = {id(p) for p in bridges}  # bridges + layer=1 areas cleared fully
    ramp_line_pts = []
    for f in osm['features']:
        p = f['properties']
        if 'area:highway' in p:
            for ring in hf.geojson_rings(f):
                poly = hf.project_ring(ring)
                med = area_diff_median(poly)
                if str(p.get('layer')) == '1' or (med is not None and med >= 1.5):
                    protected_polys.append(poly)
                    if str(p.get('layer')) == '1':
                        full_clear_ids.add(id(poly))
        elif p.get('highway') and f['geometry']['type'] == 'LineString':
            pts = [hf.wgs84_to_utm33(lat, lon) for lon, lat in f['geometry']['coordinates']]
            if hf.line_is_ramp(pts, p, (h, dgm), (h, dom), bridges, dom_mask=geom):
                ramp_line_pts.append(pts)
    nr, nc = mask.shape
    for pts in ramp_line_pts:
        for e, n in pts:
            col = int((e - h['origin_x']) / cs - 0.5)
            row = int((n - h['origin_y']) / cs - 0.5)
            for dr in range(-int(LINE_BUFFER) - 1, int(LINE_BUFFER) + 2):
                for dc in range(-int(LINE_BUFFER) - 1, int(LINE_BUFFER) + 2):
                    rr, cc = row + dr, col + dc
                    if 0 <= rr < nr and 0 <= cc < nc and math.hypot(dr, dc) <= LINE_BUFFER:
                        mask[rr, cc] = False
    for poly in protected_polys:
        is_bridge = id(poly) in full_clear_ids
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                         min(h['nrows'], int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                             min(h['ncols'], int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                e = h['origin_x'] + (col + 0.5) * cs
                if hf.point_in_poly(e, n, poly):
                    # bridges are cleared fully (deck snap); elevated road areas
                    # only within the edge band, so interior objects are caught
                    if is_bridge or hf.dist_to_poly_edges(e, n, poly) <= EDGE_BAND:
                        mask[row, col] = False
    for poly in hf.building_polys():  # buildings are kept, never masked
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                         min(h['nrows'], int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                             min(h['ncols'], int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                e = h['origin_x'] + (col + 0.5) * cs
                if hf.point_in_poly(e, n, poly):
                    mask[row, col] = False

    # metrics: how well does the top-hat mask cover mapped lamps/trees vs roads?
    road = bytearray(h['ncols'] * h['nrows'])
    road_edge = bytearray(h['ncols'] * h['nrows'])
    for poly in protected_polys:
        is_bridge = id(poly) in full_clear_ids
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                         min(h['nrows'], int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                             min(h['ncols'], int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                e = h['origin_x'] + (col + 0.5) * cs
                if hf.point_in_poly(e, n, poly):
                    road[row * h['ncols'] + col] = 1
                    if not is_bridge and hf.dist_to_poly_edges(e, n, poly) <= EDGE_BAND:
                        road_edge[row * h['ncols'] + col] = 1
    all_road = bytearray(h['ncols'] * h['nrows'])
    for f in osm['features']:
        p = f['properties']
        if p.get('man_made') == 'bridge' or 'area:highway' in p:
            for ring in hf.geojson_rings(f):
                poly = hf.project_ring(ring)
                xs = [q[0] for q in poly]
                ys = [q[1] for q in poly]
                for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                                 min(h['nrows'], int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
                    n = h['origin_y'] + (row + 0.5) * cs
                    for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                                     min(h['ncols'], int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                        e = h['origin_x'] + (col + 0.5) * cs
                        if hf.point_in_poly(e, n, poly):
                            all_road[row * h['ncols'] + col] = 1
    elevated = (diff >= DIFF_MIN) & valid
    lamp_tree_elev = elevated & geom_a
    road_a = np.array(road, dtype=bool).reshape(h['nrows'], h['ncols'])
    road_edge_a = np.array(road_edge, dtype=bool).reshape(h['nrows'], h['ncols'])
    road_elev = elevated & road_a
    edge_elev = elevated & road_edge_a
    interior_elev = road_elev & ~road_edge_a
    ground_road_obj = (np.array(all_road, dtype=bool).reshape(h['nrows'], h['ncols'])) & ~road_a & elevated & ~geom_a
    m = mask
    print(f'elevated cells: {int(elevated.sum())}, tophat-masked: {int(m.sum())}')
    print(f'  of elevated lamp/tree cells: {int((m & lamp_tree_elev).sum())}/{int(lamp_tree_elev.sum())} covered')
    print(f'  of elevated protected-road EDGE cells masked (must be 0): {int((m & edge_elev).sum())}/{int(edge_elev.sum())}')
    print(f'  of elevated protected-road INTERIOR cells masked (objects on ramps, desired): {int((m & interior_elev).sum())}/{int(interior_elev.sum())}')
    print(f'  elevated ground-road cells masked as objects (desired): {int((m & ground_road_obj).sum())}/{int(ground_road_obj.sum())}')

    with open(os.path.join(DATA, 'dom_tophat_mask.bin'), 'wb') as f:
        f.write(m.astype(np.uint8).tobytes())
    meta = {
        'method': 'multi-scale morphological top-hat by opening-by-reconstruction on DOM (skimage/scipy)',
        'scales_halfwidth_m': SCALES,
        'threshold_m': THRESH,
        'diff_min_m': DIFF_MIN,
        'masked_cells': int(m.sum()),
        'elevated_cells': int(elevated.sum()),
        'lamp_tree_covered': [int((m & lamp_tree_elev).sum()), int(lamp_tree_elev.sum())],
        'protected_road_edge_cells_masked': [int((m & edge_elev).sum()), int(edge_elev.sum())],
        'protected_road_interior_cells_masked': [int((m & interior_elev).sum()), int(interior_elev.sum())],
        'ground_road_object_cells_masked': [int((m & ground_road_obj).sum()), int(ground_road_obj.sum())],
        'note': '1 = detected object bump (narrower than the structuring element); bridges, elevated/layer=1 road areas, ramp-line buffers and buildings cleared; ground-level roads stay filterable.',
    }
    meta.update({k: h[k] for k in ('ncols', 'nrows', 'cellsize', 'origin_x', 'origin_y', 'nodata')})
    with open(os.path.join(DATA, 'dom_tophat_mask.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f, indent=2)
    print('wrote data/dom_tophat_mask.bin + .json')


if __name__ == '__main__':
    main()
