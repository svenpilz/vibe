"""Learn a classifier that separates DOM elevation bumps caused by point objects
(street lamps, trees: radially symmetric / chaotic) from elevated road surfaces
(bridge decks, ramps: flat plateaus, possibly with edges).

Training labels come from OSM: cells within a lamp/tree crown radius are positive
("object"), cells inside man_made=bridge polygons or layer=1 area:highway polygons
are negative ("road surface"). Features are computed from a 7x7 m window of the DOM
grid (and DOM-DGM): height diff, Laplacian at the center, window std, radial
correlation of height vs. distance from the center, structure-tensor anisotropy,
max gradient, window range.

The trained model (logistic regression or random forest, whichever cross-validates
better) is applied to all cells with DOM-DGM >= 1 m and the predicted object mask
is stored as data/dom_object_mask.bin (+ .json metrics/weights). The viewer ORs it
with the geometric lamp/tree mask; bridge-deck cells are never masked.

Requires numpy + scikit-learn (offline tool; the test suite stays stdlib-only).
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

R = 3            # feature window radius (7x7 m)
DIFF_MIN = 1.0   # only elevated cells are classified
THRESH = 0.5


def load_grid_np(name):
    h, vals = hf.load_grid(name)
    arr = np.array(vals, dtype=np.float64).reshape(h['nrows'], h['ncols'])
    return h, arr


def features(dom, dgm, nodata):
    nr, nc = dom.shape
    win = np.lib.stride_tricks.sliding_window_view(dom, (2 * R + 1, 2 * R + 1))
    c = win.shape[2] // 2
    center = win[:, :, c, c]  # aligns with grid cells [R:-R, R:-R]
    mean = win.mean(axis=(2, 3))
    std = win.std(axis=(2, 3))
    rng = win.max(axis=(2, 3)) - win.min(axis=(2, 3))
    # radial correlation of height vs distance from window center
    yy, xx = np.mgrid[-c:2 * R + 1 - c, -c:2 * R + 1 - c]
    rad = np.hypot(yy, xx).astype(np.float64)
    rmean = rad.mean()
    rstd = rad.std()
    hmean = mean[:, :, None, None]
    hstd = std[:, :, None, None]
    cov = ((rad - rmean) * (win - hmean)).mean(axis=(2, 3))
    radcorr = np.where(hstd[:, :, 0, 0] > 1e-9, cov / (rstd * std + 1e-9), 0.0)
    # structure tensor anisotropy from gradients
    gx = np.zeros_like(dom)
    gy = np.zeros_like(dom)
    gx[:, 1:-1] = (dom[:, 2:] - dom[:, :-2]) / 2
    gy[1:-1, :] = (dom[2:, :] - dom[:-2, :]) / 2
    winx = np.lib.stride_tricks.sliding_window_view(gx, (2 * R + 1, 2 * R + 1))
    winy = np.lib.stride_tricks.sliding_window_view(gy, (2 * R + 1, 2 * R + 1))
    sxx = (winx ** 2).mean(axis=(2, 3))
    syy = (winy ** 2).mean(axis=(2, 3))
    sxy = (winx * winy).mean(axis=(2, 3))
    tr = sxx + syy
    disc = np.sqrt(np.maximum(tr * tr / 4 - (sxx * syy - sxy * sxy), 0.0))
    l1 = tr / 2 + disc
    l2 = tr / 2 - disc
    aniso = np.where(tr > 1e-12, (l1 - l2) / (tr + 1e-12), 0.0)
    maxgrad = np.sqrt(winx ** 2 + winy ** 2).max(axis=(2, 3))
    # Laplacian at each grid cell (4-neighbour), aligned to window centers
    lap_full = np.zeros_like(dom)
    lap_full[1:-1, 1:-1] = (4 * dom[1:-1, 1:-1]
                             - dom[2:, 1:-1] - dom[:-2, 1:-1] - dom[1:-1, 2:] - dom[1:-1, :-2])
    diff = dom - dgm
    s = slice(R, -R)
    F = np.stack([diff[s, s], lap_full[s, s], std, radcorr, aniso, maxgrad, rng], axis=-1)
    F[dom[s, s] == nodata] = 0.0
    return F, diff


def building_polys(raw_osm_path):
    import xml.etree.ElementTree as ET
    root = ET.parse(raw_osm_path).getroot()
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
                coords.append(hf.wgs84_to_utm33(float(nn.get('lat')), float(nn.get('lon'))))
        if len(coords) >= 3:
            polys.append(coords)
    return polys


def mark_polys(mask, h, polys):
    nr, nc = mask.shape
    cs = h['cellsize']
    for poly in polys:
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        col0 = max(0, int((min(xs) - h['origin_x']) / cs - 0.5))
        col1 = min(nc - 1, int((max(xs) - h['origin_x']) / cs - 0.5) + 1)
        row0 = max(0, int((min(ys) - h['origin_y']) / cs - 0.5))
        row1 = min(nr - 1, int((max(ys) - h['origin_y']) / cs - 0.5) + 1)
        for row in range(row0, row1 + 1):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(col0, col1 + 1):
                e = h['origin_x'] + (col + 0.5) * cs
                if hf.point_in_poly(e, n, poly):
                    mask[row, col] = True


def label_masks(h, dom, objects, osm, raw_osm_path):
    nr, nc = dom.shape
    cs = h['cellsize']
    obj = np.zeros((nr, nc), dtype=bool)
    for f in objects['features']:
        p = f['properties']
        r = hf.object_radius(p)
        g = f['geometry']
        pts = ([hf.wgs84_to_utm33(g['coordinates'][1], g['coordinates'][0])] if g['type'] == 'Point'
               else [hf.wgs84_to_utm33(lat, lon) for lon, lat in g['coordinates']])
        for e, n in pts:
            col = int((e - h['origin_x']) / cs - 0.5)
            row = int((n - h['origin_y']) / cs - 0.5)
            for dr in range(-int(r) - 1, int(r) + 2):
                for dc in range(-int(r) - 1, int(r) + 2):
                    rr, cc = row + dr, col + dc
                    if 0 <= rr < nr and 0 <= cc < nc and math.hypot(dr, dc) <= r + 1:
                        obj[rr, cc] = True
    # buildings are elevated non-road plateaus with sharp feature edges (similar
    # to embankments) - training them as "object" teaches the classifier edge
    # shapes so road/ramp feature edges are not mistaken for objects
    mark_polys(obj, h, building_polys(raw_osm_path))
    road = np.zeros((nr, nc), dtype=bool)
    bridges = hf.bridge_polygons(osm)
    for f in osm['features']:
        p = f['properties']
        # every area:highway polygon is a road surface (elevated ones pass the
        # diff >= 1 m filter; this teaches the classifier that ramp plateaus and
        # their feature edges are road, not objects)
        if p.get('man_made') == 'bridge' or 'area:highway' in p:
            for ring in hf.geojson_rings(f):
                poly = hf.project_ring(ring)
                xs = [q[0] for q in poly]
                ys = [q[1] for q in poly]
                col0 = max(0, int((min(xs) - h['origin_x']) / cs - 0.5))
                col1 = min(nc - 1, int((max(xs) - h['origin_x']) / cs - 0.5) + 1)
                row0 = max(0, int((min(ys) - h['origin_y']) / cs - 0.5))
                row1 = min(nr - 1, int((max(ys) - h['origin_y']) / cs - 0.5) + 1)
                for row in range(row0, row1 + 1):
                    n = h['origin_y'] + (row + 0.5) * cs
                    for col in range(col0, col1 + 1):
                        e = h['origin_x'] + (col + 0.5) * cs
                        if hf.point_in_poly(e, n, poly):
                            road[row, col] = True
    bridge_only = np.zeros((nr, nc), dtype=bool)
    for poly in bridges:
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        col0 = max(0, int((min(xs) - h['origin_x']) / cs - 0.5))
        col1 = min(nc - 1, int((max(xs) - h['origin_x']) / cs - 0.5) + 1)
        row0 = max(0, int((min(ys) - h['origin_y']) / cs - 0.5))
        row1 = min(nr - 1, int((max(ys) - h['origin_y']) / cs - 0.5) + 1)
        for row in range(row0, row1 + 1):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(col0, col1 + 1):
                e = h['origin_x'] + (col + 0.5) * cs
                if hf.point_in_poly(e, n, poly):
                    bridge_only[row, col] = True
    return obj, road, bridge_only


def main():
    from sklearn.linear_model import LogisticRegression
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.model_selection import StratifiedKFold, cross_val_score

    h_dom, dom = load_grid_np('dom_friedenauer_bruecke')
    h_dgm, dgm = load_grid_np('dgm_friedenauer_bruecke')
    nodata = h_dom['nodata']
    objects = hf.load_objects()
    osm = hf.dedupe_areas(hf.load_osm())

    F, diff = features(dom, dgm, nodata)
    raw_osm = os.path.join(REPO, 'data', 'raw', 'osm_friedenauer_bruecke_bbox.osm')
    obj_gt, road_gt, bridge_only = label_masks(h_dom, dom, objects, osm, raw_osm)
    sl = slice(R, -R)
    obj_gt, road_gt, bridge_only = obj_gt[sl, sl], road_gt[sl, sl], bridge_only[sl, sl]
    diff_s = diff[sl, sl]
    dom_s = dom[sl, sl]
    dgm_s = dgm[sl, sl]

    eligible = (diff_s >= DIFF_MIN) & (dom_s != nodata) & (dgm_s != nodata)
    train = eligible & (obj_gt | road_gt) & ~(obj_gt & road_gt)
    X = F[train]
    y = obj_gt[train].astype(int)
    print(f'training cells: {len(y)} (object {int(y.sum())}, road {int((1 - y).sum())})')

    models = {
        'logreg': LogisticRegression(max_iter=2000, class_weight='balanced'),
        'rf': RandomForestClassifier(n_estimators=200, max_depth=12, class_weight='balanced', random_state=42),
    }
    cv = StratifiedKFold(n_splits=5, shuffle=True, random_state=42)
    best_name, best_score, best_model = None, -1.0, None
    for name, m in models.items():
        scores = cross_val_score(m, X, y, cv=cv, scoring='roc_auc')
        print(f'{name}: CV AUC {scores.mean():.4f} +/- {scores.std():.4f}')
        if scores.mean() > best_score:
            best_name, best_score, best_model = name, scores.mean(), m
    best_model.fit(X, y)
    print('chosen:', best_name, 'CV AUC', round(best_score, 4))

    proba = best_model.predict_proba(F[eligible])[:, 1]
    learned = np.zeros(dom.shape, dtype=bool)
    learned[sl, sl][eligible] = proba >= THRESH
    # protect flat bridge-deck cells (trained as "road") from any false positive:
    # inside bridge polygons, only keep detections that are clear local peaks
    deck_flat = F[..., 2] < 1.0
    learned[sl, sl] &= ~(bridge_only & deck_flat)

    # sanity metrics on labeled cells
    y_true = obj_gt[train].astype(int)
    pred = learned[sl, sl][train].astype(int)
    tp = int(((pred == 1) & (y_true == 1)).sum())
    tn = int(((pred == 0) & (y_true == 0)).sum())
    fp = int(((pred == 1) & (y_true == 0)).sum())
    fn = int(((pred == 0) & (y_true == 1)).sum())
    acc = (tp + tn) / max(1, len(y_true))
    print(f'train-set confusion: tp={tp} tn={tn} fp={fp} fn={fn} acc={acc:.4f}')
    print(f'learned mask cells: {int(learned.sum())} of elevated {int(eligible.sum())}')

    mask_u8 = learned.astype(np.uint8)
    with open(os.path.join(DATA, 'dom_object_mask.bin'), 'wb') as f:
        f.write(mask_u8.tobytes())
    meta = {
        'model': best_name,
        'cv_auc': round(float(best_score), 4),
        'threshold': THRESH,
        'window_radius_m': R,
        'diff_min_m': DIFF_MIN,
        'features': ['dom_minus_dgm', 'laplacian', 'window_std', 'radial_corr', 'anisotropy', 'max_gradient', 'window_range'],
        'train_cells': int(len(y_true)),
        'confusion': {'tp': tp, 'tn': tn, 'fp': fp, 'fn': fn, 'accuracy': round(acc, 4)},
        'masked_cells': int(learned.sum()),
        'elevated_cells': int(eligible.sum()),
        'note': '1 = predicted object bump (lamp/tree-like); 0 = road/ground-like. OR with the geometric lamp/tree mask; bridge-deck cells cleared.',
    }
    if best_name == 'logreg':
        meta['coef'] = [round(float(c), 6) for c in best_model.coef_[0]]
        meta['intercept'] = round(float(best_model.intercept_[0]), 6)
    else:
        meta['feature_importances'] = [round(float(c), 6) for c in best_model.feature_importances_]
    meta.update({k: h_dom[k] for k in ('ncols', 'nrows', 'cellsize', 'origin_x', 'origin_y', 'nodata')})
    with open(os.path.join(DATA, 'dom_object_mask.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f, indent=2)
    print('wrote data/dom_object_mask.bin + .json')


if __name__ == '__main__':
    main()
