"""Learn a classifier that separates DOM elevation bumps caused by point objects
(street lamps, trees: radially symmetric / chaotic) from kept surfaces (ground,
buildings, and - by generalization - bridges/ramps/embankments: flat plateaus
with edges).

Training labels come from RESIDENTIAL AREAS, where the DGM is the ground truth:
cells on residential roads (area:highway=residential polygons + highway=residential
lines buffered 3 m) with DOM-DGM >= 2 m are positive "object spike" (trees, lamps,
cars overhanging the road), cells with DOM-DGM < 1 m are negative "kept ground".
Building footprints are added as negatives (kept flat-topped plateaus with sharp
feature edges, like embankments). Protected surfaces (bridges, layer=1, elevated
road areas, ramp lines) are excluded from training on purpose - the model is
expected to keep them by generalization, and they are never masked anyway.

Candidate models, chosen by 5-fold CV AUC: logistic regression and random forest
on 7x7 m handcrafted window features (DOM-DGM, Laplacian, window std/range, radial
height correlation, structure-tensor anisotropy, max gradient), plus a small
numpy-only CNN (two conv layers + MLP) on raw 9x9 m patches of (DOM-DGM, local
std). The winner predicts an object mask for all cells with DOM-DGM >= 1 m, stored
as data/dom_object_mask.bin (+ .json). The viewer ORs it with the geometric mask;
protected surfaces are never masked.

Requires numpy + scikit-learn (offline tool; the test suite stays stdlib-only).
"""
import json
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import heightfield as hf

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')

R = 3            # feature window radius for the tabular models (7x7 m)
RC = 4           # patch radius for the CNN (9x9 m)
DIFF_MIN = 1.0   # only elevated cells are classified
THRESH = 0.5
SPIKE_DIFF = 2.0   # on residential roads, DOM-DGM >= this is an object spike (label)
GROUND_DIFF = 1.0  # ...and < this is flat ground (label)


def load_grid_np(name):
    h, vals = hf.load_grid(name)
    arr = np.array(vals, dtype=np.float64).reshape(h['nrows'], h['ncols'])
    return h, arr


def features(dom, dgm, nodata):
    nr, nc = dom.shape
    win = np.lib.stride_tricks.sliding_window_view(dom, (2 * R + 1, 2 * R + 1))
    c = win.shape[2] // 2
    mean = win.mean(axis=(2, 3))
    std = win.std(axis=(2, 3))
    rng = win.max(axis=(2, 3)) - win.min(axis=(2, 3))
    yy, xx = np.mgrid[-c:2 * R + 1 - c, -c:2 * R + 1 - c]
    rad = np.hypot(yy, xx).astype(np.float64)
    rmean = rad.mean()
    rstd = rad.std()
    cov = ((rad - rmean) * (win - mean[:, :, None, None])).mean(axis=(2, 3))
    radcorr = np.where(std > 1e-9, cov / (rstd * std + 1e-9), 0.0)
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
    lap_full = np.zeros_like(dom)
    lap_full[1:-1, 1:-1] = (4 * dom[1:-1, 1:-1]
                             - dom[2:, 1:-1] - dom[:-2, 1:-1] - dom[1:-1, 2:] - dom[1:-1, :-2])
    diff = dom - dgm
    s = slice(R, -R)
    F = np.stack([diff[s, s], lap_full[s, s], std, radcorr, aniso, maxgrad, rng], axis=-1)
    F[dom[s, s] == nodata] = 0.0
    return F, diff


def patches(diff, std3):
    """9x9x2 patches of (DOM-DGM, local std) centered on each inner cell."""
    w1 = np.lib.stride_tricks.sliding_window_view(diff, (2 * RC + 1, 2 * RC + 1))
    w2 = np.lib.stride_tricks.sliding_window_view(std3, (2 * RC + 1, 2 * RC + 1))
    return np.stack([w1, w2], axis=-1)  # (nr-2RC, nc-2RC, 9, 9, 2)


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


class TinyCNN:
    """Small CNN on (N,9,9,C) patches: conv3x3(8)+relu -> maxpool2 -> conv3x3(8)+relu
    -> dense(16)+relu -> dense(1)+sigmoid. Adam, binary cross-entropy. Numpy only."""

    def __init__(self, cin, seed=42, regress=False, nf1=8, nf2=8, nd=16, win=9):
        self.regress = regress
        self.nf1, self.nf2, self.nd = nf1, nf2, nd
        fsize = (((win - 2) // 2) - 2) ** 2 * nf2  # flattened conv output size
        rng = np.random.default_rng(seed)
        self.p = {
            'W1': rng.standard_normal((3, 3, cin, nf1)) * (3.0 / (9 * cin)) ** 0.5, 'b1': np.zeros(nf1),
            'W2': rng.standard_normal((3, 3, nf1, nf2)) * (3.0 / (9 * nf1)) ** 0.5, 'b2': np.zeros(nf2),
            'W3': rng.standard_normal((fsize, nd)) * (fsize ** 0.5) ** -1, 'b3': np.zeros(nd),
            'W4': rng.standard_normal((nd, 1)) * (nd ** 0.5) ** -1, 'b4': np.zeros(1),
        }
        self.m = {k: np.zeros_like(v) for k, v in self.p.items()}
        self.v = {k: np.zeros_like(v) for k, v in self.p.items()}
        self.t = 0

    @staticmethod
    def _conv_fwd(x, W, b):
        cols = np.lib.stride_tricks.sliding_window_view(x, (3, 3), axis=(1, 2))  # (N,oh,ow,Cin,3,3)
        return np.einsum('nhwcij,ijck->nhwk', cols, W) + b, cols

    @staticmethod
    def _conv_bwd(dout, cols, Wt, xshape):
        dW = np.einsum('nhwcij,nhwk->ijck', cols, dout)
        db = dout.sum(axis=(0, 1, 2))
        N, H, Wd, Cin = xshape
        dx = np.zeros((N, H + 2, Wd + 2, Cin))
        for i in range(3):
            for j in range(3):
                dx[:, i:i + dout.shape[1], j:j + dout.shape[2], :] += \
                    np.einsum('nhwk,ck->nhwc', dout, Wt[i, j])
        return dx[:, 1:-1, 1:-1, :], dW, db

    @staticmethod
    def _pool_fwd(x):
        # x (N,H,W,C) -> (N,H//2,W//2,C), max over 2x2 blocks, argmax cached
        N, H, W, C = x.shape
        oh, ow = H // 2, W // 2
        xr = x[:, :oh * 2, :ow * 2, :].reshape(N, oh, 2, ow, 2, C)
        flat = xr.transpose(0, 1, 3, 2, 4, 5).reshape(N, oh, ow, 4, C)
        arg = flat.argmax(axis=3)
        out = np.take_along_axis(flat, arg[:, :, :, None, :], axis=3)[:, :, :, 0, :]
        return out, (arg, H, W)

    @staticmethod
    def _pool_bwd(dout, cache):
        arg, H, W = cache
        N, oh, ow, C = dout.shape
        flat = np.zeros((N, oh, ow, 4, C))
        np.put_along_axis(flat, arg[:, :, :, None, :], dout[:, :, :, None, :], axis=3)
        region = flat.reshape(N, oh, ow, 2, 2, C).transpose(0, 1, 3, 2, 4, 5).reshape(N, oh * 2, ow * 2, C)
        dx = np.zeros((N, H, W, C))
        dx[:, :oh * 2, :ow * 2, :] = region
        return dx

    def _forward(self, X):
        z1, cols1 = self._conv_fwd(X, self.p['W1'], self.p['b1'])
        a1 = np.maximum(z1, 0)
        p2, pool_cache = self._pool_fwd(a1)
        z2, cols2 = self._conv_fwd(p2, self.p['W2'], self.p['b2'])
        a2 = np.maximum(z2, 0)
        f = a2.reshape(a2.shape[0], -1)
        z3 = f @ self.p['W3'] + self.p['b3']
        a3 = np.maximum(z3, 0)
        z4 = a3 @ self.p['W4'] + self.p['b4']
        prob = z4 if self.regress else 1.0 / (1.0 + np.exp(-z4))
        return prob, (X, cols1, a1, pool_cache, cols2, a2, f, z3, a3)

    def fit(self, X, y, epochs=8, lr=0.01, batch=256):
        y = y.astype(np.float64).reshape(-1, 1)
        N = X.shape[0]
        rng = np.random.default_rng(0)
        for ep in range(epochs):
            perm = rng.permutation(N)
            for s in range(0, N, batch):
                idx = perm[s:s + batch]
                xb, yb = X[idx], y[idx]
                prob, cache = self._forward(xb)
                Xc, cols1, a1, pool_cache, cols2, a2, f, z3, a3 = cache
                n = len(idx)
                if self.regress:
                    dlogit = 2.0 * (prob - yb) / n  # d MSE / d z4
                else:
                    dlogit = (prob - yb) / n
                dW4 = a3.T @ dlogit
                db4 = dlogit.sum(axis=0)
                da3 = dlogit @ self.p['W4'].T
                dz3 = da3 * (z3 > 0)
                dW3 = f.T @ dz3
                db3 = dz3.sum(axis=0)
                df = dz3 @ self.p['W3'].T
                da2 = df.reshape(a2.shape)
                dz2 = da2 * (a2 > 0)
                p2shape = (a1.shape[0], a1.shape[1] // 2, a1.shape[2] // 2, a1.shape[3])
                dp2_full, dW2, db2 = self._conv_bwd(dz2, cols2, self.p['W2'], p2shape)
                dp2 = self._pool_bwd(dp2_full, pool_cache)
                dz1 = dp2 * (a1 > 0)
                _, dW1, db1 = self._conv_bwd(dz1, cols1, self.p['W1'], Xc.shape)
                grads = {'W1': dW1, 'b1': db1, 'W2': dW2, 'b2': db2, 'W3': dW3, 'b3': db3, 'W4': dW4, 'b4': db4}
                self.t += 1
                for k, g in grads.items():
                    self.m[k] = 0.9 * self.m[k] + 0.1 * g
                    self.v[k] = 0.999 * self.v[k] + 0.001 * g * g
                    mh = self.m[k] / (1 - 0.9 ** self.t)
                    vh = self.v[k] / (1 - 0.999 ** self.t)
                    self.p[k] -= lr * mh / (np.sqrt(vh) + 1e-8)
        return self

    def predict_proba(self, X):
        prob, _ = self._forward(X)
        if self.regress:
            return prob.reshape(-1)
        return np.concatenate([1 - prob, prob], axis=1)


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
    std3 = np.array(hf.local_std3(dom.reshape(-1), h_dom['ncols'], h_dom['nrows']),
                    dtype=np.float64).reshape(h_dom['nrows'], h_dom['ncols'])
    P = patches(diff, std3)

    building = np.zeros(dom.shape, dtype=bool)
    mark_polys(building, h_dom, hf.building_polys())
    geom = hf.build_dom_mask((h_dom, dom.reshape(-1)), objects, dgm_grid=(h_dgm, dgm.reshape(-1)), osm=osm)
    protected = np.frombuffer(bytes(hf.protected_surface_mask(
        (h_dom, dom.reshape(-1)), (h_dgm, dgm.reshape(-1)), osm, geom)),
        dtype=bool).reshape(h_dom['nrows'], h_dom['ncols'])
    res = np.frombuffer(bytes(hf.residential_road_mask(osm, h_dom, 3.0)),
                        dtype=bool).reshape(h_dom['nrows'], h_dom['ncols'])

    sl = slice(R, -R)
    slc = slice(RC, -RC)
    valid = (dom != nodata) & (dgm != nodata)
    diff_s = diff[sl, sl]
    eligible = (diff_s >= DIFF_MIN) & valid[sl, sl]

    # labels from residential areas (DGM = ground truth there) + buildings (kept)
    pos_full = res & (diff >= SPIKE_DIFF) & valid
    neg_full = ((res & (diff < GROUND_DIFF)) | building) & valid
    train_full = (pos_full | neg_full) & ~protected
    train = train_full[sl, sl]
    X = F[train]
    y = pos_full[sl, sl][train].astype(int)
    # CNN patches: P is already aligned to the [RC:-RC] inner grid
    P_s = P
    train_c = train_full[slc, slc]
    Pc = P_s[train_c]
    yc = pos_full[slc, slc][train_c].astype(int)
    print(f'training cells: {len(y)} (object {int(y.sum())}, kept {int((1 - y).sum())}); cnn patches {len(yc)}')
    if len(y) > 25000:
        rng = np.random.default_rng(1)
        keep = rng.choice(len(y), 25000, replace=False)
        X, y = X[keep], y[keep]
        keepc = rng.choice(len(yc), min(25000, len(yc)), replace=False)
        Pc, yc = Pc[keepc], yc[keepc]

    cv = StratifiedKFold(n_splits=5, shuffle=True, random_state=42)
    candidates = {
        'logreg': lambda: LogisticRegression(max_iter=2000, class_weight='balanced'),
        'rf': lambda: RandomForestClassifier(n_estimators=200, max_depth=12, class_weight='balanced', random_state=42),
    }
    results = {}
    for name, make in candidates.items():
        scores = cross_val_score(make(), X, y, cv=cv, scoring='roc_auc')
        results[name] = scores.mean()
        print(f'{name}: CV AUC {scores.mean():.4f} +/- {scores.std():.4f}')
    # small CNN: 3-fold CV (slower to train)
    cvc = StratifiedKFold(n_splits=3, shuffle=True, random_state=42)
    cnn_scores = []
    for tr, te in cvc.split(Pc, yc):
        m = TinyCNN(Pc.shape[-1]).fit(Pc[tr], yc[tr], epochs=8, lr=0.01)
        from sklearn.metrics import roc_auc_score
        cnn_scores.append(roc_auc_score(yc[te], m.predict_proba(Pc[te])[:, 1]))
    results['cnn'] = float(np.mean(cnn_scores))
    print(f'cnn: CV AUC {np.mean(cnn_scores):.4f} +/- {np.std(cnn_scores):.4f}')

    best_name = max(results, key=results.get)
    print('chosen:', best_name, 'CV AUC', round(results[best_name], 4))
    learned = np.zeros(dom.shape, dtype=bool)
    if best_name == 'cnn':
        best_model = TinyCNN(Pc.shape[-1]).fit(Pc, yc, epochs=10, lr=0.01)
        elig_c = (diff[slc, slc] >= DIFF_MIN) & valid[slc, slc]
        proba_c = np.zeros(elig_c.shape)
        proba_c[elig_c] = best_model.predict_proba(P_s[elig_c])[:, 1]
        learned[slc, slc][elig_c] = proba_c[elig_c] >= THRESH
        learned[slc, slc] &= ~protected[slc, slc]
        y_true = yc
        pred = (best_model.predict_proba(Pc)[:, 1] >= THRESH).astype(int)
        eligible_n = int(elig_c.sum())
    else:
        best_model = candidates[best_name]()
        best_model.fit(X, y)
        proba = best_model.predict_proba(F[eligible])[:, 1]
        learned[sl, sl][eligible] = proba >= THRESH
        learned[sl, sl] &= ~protected[sl, sl]
        y_true = y
        pred = (best_model.predict_proba(X)[:, 1] >= THRESH).astype(int)
        eligible_n = int(eligible.sum())
    tp = int(((pred == 1) & (y_true == 1)).sum())
    tn = int(((pred == 0) & (y_true == 0)).sum())
    fp = int(((pred == 1) & (y_true == 0)).sum())
    fn = int(((pred == 0) & (y_true == 1)).sum())
    acc = (tp + tn) / max(1, len(y_true))
    print(f'train-set confusion: tp={tp} tn={tn} fp={fp} fn={fn} acc={acc:.4f}')
    print(f'learned mask cells: {int(learned.sum())} of elevated {eligible_n}')

    with open(os.path.join(DATA, 'dom_object_mask.bin'), 'wb') as f:
        f.write(learned.astype(np.uint8).tobytes())
    meta = {
        'model': best_name,
        'cv_auc': round(float(results[best_name]), 4),
        'cv_auc_all': {k: round(float(v), 4) for k, v in results.items()},
        'threshold': THRESH,
        'window_radius_m': R,
        'diff_min_m': DIFF_MIN,
        'labels': 'residential roads (DGM ground truth): DOM-DGM >= 2 m = object spike, < 1 m = kept ground; building footprints = kept; protected surfaces excluded from training',
        'features': ['dom_minus_dgm', 'laplacian', 'window_std', 'radial_corr', 'anisotropy', 'max_gradient', 'window_range'],
        'cnn': 'conv3x3(8)+relu -> maxpool2 -> conv3x3(8)+relu -> dense16+relu -> dense1 on 9x9x2 (dom-dgm, local std) patches, Adam/BCE, numpy',
        'train_cells': int(len(y_true)),
        'confusion': {'tp': tp, 'tn': tn, 'fp': fp, 'fn': fn, 'accuracy': round(acc, 4)},
        'masked_cells': int(learned.sum()),
        'elevated_cells': eligible_n,
        'note': '1 = predicted object bump; 0 = kept. OR with the geometric mask; protected surfaces (bridges/layer=1/elevated areas/buildings/ramp lines) never masked.',
    }
    meta.update({k: h_dom[k] for k in ('ncols', 'nrows', 'cellsize', 'origin_x', 'origin_y', 'nodata')})
    with open(os.path.join(DATA, 'dom_object_mask.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f, indent=2)
    print('wrote data/dom_object_mask.bin + .json')


if __name__ == '__main__':
    main()
