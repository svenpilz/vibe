"""DOM -> CNN -> filtered elevations.

Trains the small numpy CNN (TinyCNN in learn_dom_mask.py) as a REGRESSOR on 9x9 m
patches of (DOM-DGM, local std) and outputs a cleaned elevation per cell:
the target is the strict filtered DOM (DOM on protected surfaces - bridges,
layer=1, elevated road areas, buildings, ramp lines - and the DGM everywhere
else), expressed as height-above-DGM so the regression target is well scaled.

Ships data/dom_cnn_height.bin (float32 LE, full grid) + .json metrics. The viewer
uses this grid as the "DOM filtered" terrain and as the default elevation source
for OSM features.

Requires numpy (offline tool; the test suite stays stdlib-only).
"""
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import heightfield as hf
from learn_dom_mask import TinyCNN, load_grid_np, patches, RC

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')

EPOCHS_CV = 8
EPOCHS_FINAL = 14
LR = 0.02
BATCH = 256
MAX_TRAIN = 80000


def main():
    h_dom, dom = load_grid_np('dom_friedenauer_bruecke')
    h_dgm, dgm = load_grid_np('dgm_friedenauer_bruecke')
    nodata = h_dom['nodata']
    nr, nc = dom.shape
    osm = hf.dedupe_areas(hf.load_osm())
    objects = hf.load_objects()

    geom = hf.build_dom_mask((h_dom, dom.reshape(-1)), objects, dgm_grid=(h_dgm, dgm.reshape(-1)), osm=osm)
    protected = np.frombuffer(bytes(hf.protected_surface_mask(
        (h_dom, dom.reshape(-1)), (h_dgm, dgm.reshape(-1)), osm, geom)),
        dtype=bool).reshape(nr, nc)
    # target: strict filtered elevation as height-above-DGM (DOM on protected
    # surfaces, 0 elsewhere)
    target = np.where(protected, dom - dgm, 0.0)
    valid = (dom != nodata) & (dgm != nodata)
    building = np.zeros((nr, nc), dtype=bool)
    for poly in hf.building_polys():
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        cs = h_dom['cellsize']
        for row in range(max(0, int((min(ys) - h_dom['origin_y']) / cs - 0.5)),
                         min(nr, int((max(ys) - h_dom['origin_y']) / cs - 0.5) + 2)):
            n = h_dom['origin_y'] + (row + 0.5) * cs
            for col in range(max(0, int((min(xs) - h_dom['origin_x']) / cs - 0.5)),
                             min(nc, int((max(xs) - h_dom['origin_x']) / cs - 0.5) + 2)):
                e = h_dom['origin_x'] + (col + 0.5) * cs
                if hf.point_in_poly(e, n, poly):
                    building[row, col] = True
    res = np.frombuffer(bytes(hf.residential_road_mask(osm, h_dom, 3.0)), dtype=bool).reshape(nr, nc)

    std3 = np.array(hf.local_std3(dom.reshape(-1), nc, nr), dtype=np.float64).reshape(nr, nc)
    diff = dom - dgm
    P = patches(diff, std3)  # aligned to [RC:-RC] inner grid
    slc = slice(RC, -RC)
    P_s = P
    tgt_s = target[slc, slc]
    valid_s = valid[slc, slc]
    prot_s = protected[slc, slc]
    geom_s = np.frombuffer(bytes(geom), dtype=bool).reshape(nr, nc)[slc, slc]

    # train ONLY on residential areas (DGM = ground truth) + building footprints
    # (target = roof height there); ramps/bridges are held out on purpose - the
    # CNN must keep them by generalization
    bld_s = building[slc, slc]
    res_s_full = res[slc, slc]
    train_mask = valid_s & ((res_s_full & ~prot_s) | bld_s)
    idx_res = np.argwhere(train_mask & ~bld_s)
    idx_bld = np.argwhere(train_mask & bld_s)
    rng = np.random.default_rng(7)
    n_bld = min(len(idx_bld), 30000)
    idx = np.concatenate([idx_res, idx_bld[rng.choice(len(idx_bld), n_bld, replace=False)]])
    if len(idx) > MAX_TRAIN:
        idx = idx[rng.choice(len(idx), MAX_TRAIN, replace=False)]
    X = P_s[idx[:, 0], idx[:, 1]]
    y = tgt_s[idx[:, 0], idx[:, 1]].astype(np.float64)
    # standardize the regression target for stable Adam training
    y_mean, y_std = float(y.mean()), float(y.std()) or 1.0
    y_n = (y - y_mean) / y_std
    print(f'CNN regression training cells: {len(y)} '
          f'(residential {len(idx_res)}, buildings {n_bld}); target mean {y_mean:.2f} m std {y_std:.2f} m')

    # 3-fold CV RMSE
    from sklearn.model_selection import KFold
    kf = KFold(n_splits=3, shuffle=True, random_state=42)
    rmses = []
    for tr, te in kf.split(X):
        m = TinyCNN(X.shape[-1], regress=True).fit(X[tr], y_n[tr], epochs=EPOCHS_CV, lr=LR, batch=BATCH)
        pred = np.empty(len(te))
        for s in range(0, len(te), 4096):
            pred[s:s + 4096] = m.predict_proba(X[te][s:s + 4096])
        rmses.append(float(np.sqrt((((pred * y_std + y_mean) - y[te]) ** 2).mean())))
    print(f'cnn regression CV RMSE (height above DGM): {np.mean(rmses):.4f} +/- {np.std(rmses):.4f} m')

    model = TinyCNN(X.shape[-1], regress=True).fit(X, y_n, epochs=EPOCHS_FINAL, lr=LR, batch=BATCH)

    # predict the whole inner grid in batches, add DGM back -> absolute
    # elevations; on protected surfaces (bridges/ramps - unseen in training)
    # keep the DOM by rule
    flat_idx = np.argwhere(valid_s)
    pred_flat = np.empty(len(flat_idx))
    for s in range(0, len(flat_idx), 4096):
        chunk = flat_idx[s:s + 4096]
        pred_flat[s:s + 4096] = model.predict_proba(P_s[chunk[:, 0], chunk[:, 1]]) * y_std + y_mean
    pred_s = np.zeros(valid_s.shape)
    pred_s[flat_idx[:, 0], flat_idx[:, 1]] = pred_flat
    heights = dgm.copy()
    heights[~valid] = nodata
    heights[slc, slc][valid_s] = dgm[slc, slc][valid_s] + pred_s[valid_s]
    heights[protected & valid] = dom[protected & valid]

    # metrics vs the strict reference: residential ground, buildings (trained),
    # and held-out ramps/bridges (generalization check on the raw CNN output)
    ground_res = res & ~protected & valid
    err_ground = heights[ground_res] - dgm[ground_res]
    bld = building & valid
    err_bld = heights[bld] - dom[bld]
    heldout = protected & ~building & valid
    heldout[slc, slc] = heldout[slc, slc] & valid_s
    raw_pred = dgm + np.where(valid, 0.0, np.nan)
    raw_pred[slc, slc][valid_s] = dgm[slc, slc][valid_s] + pred_s[valid_s]
    err_held = raw_pred[heldout] - dom[heldout]
    metrics = {
        'model': 'TinyCNN regression (conv3x3(8)->maxpool2->conv3x3(8)->dense16->dense1) on 9x9x2 patches (DOM-DGM, local std)',
        'target': 'height above DGM: 0 on ground (DGM), DOM-DGM on buildings (roof); ramps/bridges held out of training',
        'cv_rmse_m': round(float(np.mean(rmses)), 4),
        'epochs_final': EPOCHS_FINAL,
        'train_cells': int(len(y)),
        'ground_residential_rmse_m': round(float(np.sqrt((err_ground ** 2).mean())), 4),
        'ground_residential_max_abs_m': round(float(np.abs(err_ground).max()), 4),
        'buildings_rmse_m': round(float(np.sqrt((err_bld ** 2).mean())), 4) if err_bld.size else None,
        'heldout_ramps_bridges_raw_cnn_rmse_m': round(float(np.sqrt(np.nanmean(err_held ** 2))), 4) if err_held.size else None,
        'train_mask': 'residential areas (DGM ground truth) + building footprints (roof height as target); ramps/bridges held out, kept by rule at write time',
        'note': 'absolute elevation grid; viewer uses it as the filtered-DOM terrain and OSM default elevation source',
    }
    metrics.update({k: h_dom[k] for k in ('ncols', 'nrows', 'cellsize', 'origin_x', 'origin_y', 'nodata')})
    with open(os.path.join(DATA, 'dom_cnn_height.bin'), 'wb') as f:
        f.write(heights.astype('<f4').tobytes())
    with open(os.path.join(DATA, 'dom_cnn_height.json'), 'w', encoding='utf-8') as f:
        json.dump(metrics, f, indent=2)
    print('ground residential RMSE vs DGM: %.4f m, max abs %.4f m' % (metrics['ground_residential_rmse_m'], metrics['ground_residential_max_abs_m']))
    print('buildings RMSE vs DOM: %.4f m' % metrics['buildings_rmse_m'])
    print('held-out ramps/bridges raw CNN RMSE vs DOM: %.4f m' % metrics['heldout_ramps_bridges_raw_cnn_rmse_m'])
    print('target standardization: mean %.2f std %.2f' % (y_mean, y_std))
    print('wrote data/dom_cnn_height.bin + .json')


if __name__ == '__main__':
    main()
