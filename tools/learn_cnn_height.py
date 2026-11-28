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
from learn_dom_mask import TinyCNN, load_grid_np, patches, patch_stack

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')

RC = 5           # patch radius -> 11x11x2 patches for the deep CNN (deep
                 # architecture won the CV comparison on residential data)
EPOCHS_CV = 16
EPOCHS_FINAL = 28
LR = 0.01        # hyperparameter search: lr 0.01 + 28 epochs won (CV RMSE
                 # 1.98 m; lr 0.02/0.05, batch 128, wider nets, k1=5 larger first
                 # conv, 48k samples all worse)
BATCH = 256
MAX_TRAIN = 24000
N_BLD_MAX = 12000
OFFPROT_CLAMP_M = 1.0  # off protected surfaces the CNN prediction is clamped to
                       # +/- this around the DGM (target there is exactly 0);
                       # kills structure bleed at protected-area edges


def deep_cnn(cin):
    """Deep 11x11 CNN regressor: conv8 -> conv8 -> maxpool2 -> conv8 ->
    dense16 -> dense8 -> dense1 (winner of the 3-fold CV architecture
    comparison on residential areas + buildings)."""
    return TinyCNN(cin, regress=True, win=2 * RC + 1, nf1=8, nf2=8, nd=16, nf3=8, nd2=8)


def main():
    import sys
    dom_base, dgm_base, sfx = hf.io_names(sys.argv[1] if len(sys.argv) > 1 else None)
    h_dom, dom = load_grid_np(dom_base)
    h_dgm, dgm = load_grid_np(dgm_base)
    nodata = h_dom['nodata']
    nr, nc = dom.shape
    osm = hf.dedupe_areas(hf.load_osm())
    objects = hf.load_objects()

    geom = hf.build_dom_mask((h_dom, dom.reshape(-1)), objects, dgm_grid=(h_dgm, dgm.reshape(-1)), osm=osm)
    protected = np.frombuffer(bytes(hf.protected_surface_mask(
        (h_dom, dom.reshape(-1)), (h_dgm, dgm.reshape(-1)), osm, geom)),
        dtype=bool).reshape(nr, nc)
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
    # on protected non-building surfaces, flatten object spikes (lamps/trees on
    # decks/embankments) to the local surface median: the target is the surface,
    # not the objects standing on it
    _, cleaned_flat = hf.protected_surface_spikes(
        (h_dom, dom.reshape(-1)), bytes(protected.reshape(-1)), bytes(building.reshape(-1)))
    cleaned = np.array(cleaned_flat, dtype=np.float64).reshape(nr, nc)
    # target: strict filtered elevation as height-above-DGM (spike-cleaned DOM
    # on protected surfaces, 0 elsewhere)
    target = np.where(protected, cleaned - dgm, 0.0)
    res = np.frombuffer(bytes(hf.residential_road_mask(osm, h_dom, 3.0)), dtype=bool).reshape(nr, nc)

    std3 = np.array(hf.local_std3(dom.reshape(-1), nc, nr), dtype=np.float64).reshape(nr, nc)
    diff = dom - dgm
    Pw = patches(diff, std3, rc=RC)  # sliding-window views aligned to [RC:-RC] inner grid
    slc = slice(RC, -RC)
    tgt_s = target[slc, slc]
    valid_s = valid[slc, slc]
    prot_s = protected[slc, slc]
    geom_s = np.frombuffer(bytes(geom), dtype=bool).reshape(nr, nc)[slc, slc]

    # train ONLY on residential areas (DGM = ground truth) + building footprints
    # (target = roof height there); ramps/bridges are held out on purpose - the
    # CNN must keep them by generalization. On the region grid, training is
    # restricted to the original 600x600 bridge window (the labeled detail area);
    # the trained model is then applied to the whole region tile-wise below.
    bld_s = building[slc, slc]
    res_s_full = res[slc, slc]
    train_mask = valid_s & ((res_s_full & ~prot_s) | bld_s)
    if sfx:
        import json as _json
        with open(os.path.join(hf.DATA, 'dom_friedenauer_bruecke.json'), encoding='utf-8') as f:
            wh = _json.load(f)
        wr0 = int(round((wh['origin_y'] - h_dom['origin_y']) / h_dom['cellsize']))
        wc0 = int(round((wh['origin_x'] - h_dom['origin_x']) / h_dom['cellsize']))
        in_win = np.zeros((nr, nc), dtype=bool)
        in_win[wr0:wr0 + wh['nrows'], wc0:wc0 + wh['ncols']] = True
        train_mask &= in_win[slc, slc]
        print(f'training restricted to the 600x600 window rows {wr0}..{wr0 + wh["nrows"]}, cols {wc0}..{wc0 + wh["ncols"]} of the region grid')
    idx_res = np.argwhere(train_mask & ~bld_s)
    idx_bld = np.argwhere(train_mask & bld_s)
    rng = np.random.default_rng(7)
    n_bld = min(len(idx_bld), N_BLD_MAX)
    idx = np.concatenate([idx_res, idx_bld[rng.choice(len(idx_bld), n_bld, replace=False)]])
    if len(idx) > MAX_TRAIN:
        idx = idx[rng.choice(len(idx), MAX_TRAIN, replace=False)]
    X = patch_stack(Pw, idx[:, 0], idx[:, 1])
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
        m = deep_cnn(X.shape[-1]).fit(X[tr], y_n[tr], epochs=EPOCHS_CV, lr=LR, batch=BATCH)
        pred = np.empty(len(te))
        for s in range(0, len(te), 4096):
            pred[s:s + 4096] = m.predict_proba(X[te][s:s + 4096])
        rmses.append(float(np.sqrt((((pred * y_std + y_mean) - y[te]) ** 2).mean())))
    print(f'cnn regression CV RMSE (height above DGM): {np.mean(rmses):.4f} +/- {np.std(rmses):.4f} m')

    model = deep_cnn(X.shape[-1]).fit(X, y_n, epochs=EPOCHS_FINAL, lr=LR, batch=BATCH)

    # predict the whole inner grid TILE-WISE with overlapping tiles: each tile's
    # patches are gathered from the sliding-window views with an RC-cell halo, so
    # adjacent tiles overlap by 2*RC and edge cells see their full context (no
    # quality trade; memory stays at one tile batch). Add DGM back -> absolute
    # elevations; on protected surfaces (bridges/ramps - unseen in training)
    # keep the DOM by rule.
    TS = 256   # tile side in cells
    pred_s = np.zeros(valid_s.shape)
    nr_s, nc_s = valid_s.shape
    n_pred = 0
    for r0 in range(0, nr_s, TS):
        for c0 in range(0, nc_s, TS):
            r1 = min(r0 + TS, nr_s)
            c1 = min(c0 + TS, nc_s)
            idx = np.argwhere(valid_s[r0:r1, c0:c1])
            if len(idx) == 0:
                continue
            rr = idx[:, 0] + r0
            cc = idx[:, 1] + c0
            for s in range(0, len(rr), 16384):
                ch_r = rr[s:s + 16384]
                ch_c = cc[s:s + 16384]
                pred_s[ch_r, ch_c] = model.predict_proba(patch_stack(Pw, ch_r, ch_c)) * y_std + y_mean
            n_pred += len(rr)
    print(f'predicted {n_pred} cells in {((nr_s + TS - 1) // TS) * ((nc_s + TS - 1) // TS)} overlapping {TS}x{TS} tiles (halo {RC} cells)')
    heights = dgm.copy()
    heights[~valid] = nodata
    heights[slc, slc][valid_s] = dgm[slc, slc][valid_s] + np.clip(
        pred_s[valid_s], -OFFPROT_CLAMP_M, OFFPROT_CLAMP_M)
    heights[protected & valid] = cleaned[protected & valid]
    # off protected surfaces, cells the combined object mask flags (geom +
    # learned + top-hat + catch-all spike >= 2 m above DGM) fall back to the
    # DGM - the CNN only fills ground-level elevation where nothing is masked
    comb = np.frombuffer(bytes(hf.combined_dom_mask(
        (h_dom, dom.reshape(-1)), objects, (h_dgm, dgm.reshape(-1)), osm,
        learned_name=f'dom_object_mask{sfx}', tophat_name=f'dom_tophat_mask{sfx}')),
        dtype=bool).reshape(nr, nc)
    offprot = valid & ~protected
    heights[offprot] = np.where(comb[offprot], dgm[offprot], heights[offprot])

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
    err_held = raw_pred[heldout] - cleaned[heldout]  # vs spike-cleaned surface on protected
    metrics = {
        'model': 'deep TinyCNN regression (conv3x3(8)->conv3x3(8)->maxpool2->conv3x3(8)->dense16->dense8->dense1) on 11x11x2 patches (DOM-DGM, local std); winner of hyperparameter search (lr 0.01, 28 epochs, batch 256, 24k cells; CV RMSE 1.98 m). Off protected surfaces the prediction is clamped to +/-1 m around the DGM',
        'target': 'height above DGM: 0 on ground (DGM), spike-cleaned DOM-DGM on protected surfaces (buildings keep roof height); ramps/bridges held out of training',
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
    with open(os.path.join(DATA, f'dom_cnn_height{sfx}.bin'), 'wb') as f:
        f.write(heights.astype('<f4').tobytes())
    with open(os.path.join(DATA, f'dom_cnn_height{sfx}.json'), 'w', encoding='utf-8') as f:
        json.dump(metrics, f, indent=2)
    # training target as absolute elevations (DGM on ground, DOM on protected
    # surfaces/building roofs) for the viewer's "training target" radio
    train_target = dgm.copy()
    train_target[~valid] = nodata
    train_target[protected & valid] = cleaned[protected & valid]
    with open(os.path.join(DATA, f'dom_train_target{sfx}.bin'), 'wb') as f:
        f.write(train_target.astype('<f4').tobytes())
    with open(os.path.join(DATA, f'dom_train_target{sfx}.json'), 'w', encoding='utf-8') as f:
        json.dump({k: h_dom[k] for k in ('ncols', 'nrows', 'cellsize', 'origin_x', 'origin_y', 'nodata')}, f, indent=2)
    print('ground residential RMSE vs DGM: %.4f m, max abs %.4f m' % (metrics['ground_residential_rmse_m'], metrics['ground_residential_max_abs_m']))
    print('buildings RMSE vs DOM: %.4f m' % metrics['buildings_rmse_m'])
    print('held-out ramps/bridges raw CNN RMSE vs DOM: %.4f m' % metrics['heldout_ramps_bridges_raw_cnn_rmse_m'])
    print('target standardization: mean %.2f std %.2f' % (y_mean, y_std))
    print(f'wrote data/dom_cnn_height{sfx}.bin + .json and data/dom_train_target{sfx}.bin + .json')


if __name__ == '__main__':
    main()
