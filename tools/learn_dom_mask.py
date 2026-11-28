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
    h, vals = hf.load_grid_np(name)
    arr = vals.astype(np.float64).reshape(h['nrows'], h['ncols'])
    return h, arr


def features(dom, dgm, nodata):
    """7x7 m window features per cell, computed with O(N) scipy filters instead of
    sliding-window temporaries (a full-grid (N,7,7) temporary would be GBs on the
    3443x2080 region grid). All outputs are sliced to the inner [R:-R] grid, exactly
    like the previous sliding-window implementation."""
    from scipy.ndimage import uniform_filter, maximum_filter, minimum_filter, correlate
    win = 2 * R + 1
    c = R
    mean = uniform_filter(dom, size=win, mode='nearest')
    std = np.sqrt(np.maximum(uniform_filter(dom * dom, size=win, mode='nearest') - mean * mean, 0.0))
    rng = maximum_filter(dom, size=win, mode='nearest') - minimum_filter(dom, size=win, mode='nearest')
    yy, xx = np.mgrid[-c:win - c, -c:win - c]
    rad = np.hypot(yy, xx).astype(np.float64)
    rmean = rad.mean()
    rstd = rad.std()
    # mean over the window of rad*dom (rad is symmetric -> correlate == convolve)
    cov = correlate(dom, rad, mode='nearest') / rad.size - rmean * mean
    radcorr = np.where(std > 1e-9, cov / (rstd * std + 1e-9), 0.0)
    gx = np.zeros_like(dom)
    gy = np.zeros_like(dom)
    gx[:, 1:-1] = (dom[:, 2:] - dom[:, :-2]) / 2
    gy[1:-1, :] = (dom[2:, :] - dom[:-2, :]) / 2
    sxx = uniform_filter(gx * gx, size=win, mode='nearest')
    syy = uniform_filter(gy * gy, size=win, mode='nearest')
    sxy = uniform_filter(gx * gy, size=win, mode='nearest')
    tr = sxx + syy
    disc = np.sqrt(np.maximum(tr * tr / 4 - (sxx * syy - sxy * sxy), 0.0))
    aniso = np.where(tr > 1e-12, 2 * disc / (tr + 1e-12), 0.0)
    maxgrad = maximum_filter(np.hypot(gx, gy), size=win, mode='nearest')
    lap_full = np.zeros_like(dom)
    lap_full[1:-1, 1:-1] = (4 * dom[1:-1, 1:-1]
                             - dom[2:, 1:-1] - dom[:-2, 1:-1] - dom[1:-1, 2:] - dom[1:-1, :-2])
    diff = dom - dgm
    s = slice(R, -R)
    F = np.stack([diff[s, s], lap_full[s, s], std[s, s], radcorr[s, s], aniso[s, s], maxgrad[s, s], rng[s, s]], axis=-1)
    F[dom[s, s] == nodata] = 0.0
    return F, diff


def patches(diff, std3, rc=RC):
    """Sliding-window VIEWS (no copy) of (DOM-DGM, local std) patches centered on
    each inner cell: returns (w1, w2), each (nr-2rc, nc-2rc, 2rc+1, 2rc+1).
    Stack the two channels only for the cells you actually need, e.g.
    np.stack([w1[r, c], w2[r, c]], axis=-1) - a full-grid stack would be GBs."""
    w1 = np.lib.stride_tricks.sliding_window_view(diff, (2 * rc + 1, 2 * rc + 1))
    w2 = np.lib.stride_tricks.sliding_window_view(std3, (2 * rc + 1, 2 * rc + 1))
    return w1, w2


def patch_stack(Pw, rows, cols):
    """(N, 2rc+1, 2rc+1, 2) patch tensor for the given inner-grid cells."""
    w1, w2 = Pw
    return np.stack([w1[rows, cols], w2[rows, cols]], axis=-1)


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
    """Small CNN on (N,win,win,C) patches. Shallow (default): convK(nf1)+relu ->
    maxpool2 -> conv3x3(nf2)+relu -> dense(nd)+relu -> dense(1). Deep (nf3>0,
    nd2>0): convK(nf1)+relu -> conv3x3(nf2)+relu -> maxpool2 -> conv3x3(nf3)+relu
    -> dense(nd)+relu -> dense(nd2)+relu -> dense(1). K = k1 (default 3; larger
    first kernel sees larger features, needs win >= k1+7 deep / k1+5 shallow).
    Adam; BCE (class) or MSE (regress). Numpy only."""

    def __init__(self, cin, seed=42, regress=False, nf1=8, nf2=8, nd=16, win=9, nf3=0, nd2=0, k1=3):
        self.regress = regress
        self.deep = nf3 > 0 and nd2 > 0
        self.nf1, self.nf2, self.nd = nf1, nf2, nd
        self.k1 = k1
        rng = np.random.default_rng(seed)
        sc = lambda fan_in: (3.0 / fan_in) ** 0.5
        self.p = {
            'W1': rng.standard_normal((k1, k1, cin, nf1)) * sc(k1 * k1 * cin), 'b1': np.zeros(nf1),
            'W2': rng.standard_normal((3, 3, nf1, nf2)) * sc(9 * nf1), 'b2': np.zeros(nf2),
        }
        if self.deep:
            self.p['W3'] = rng.standard_normal((3, 3, nf2, nf3)) * sc(9 * nf2)
            self.p['b3'] = np.zeros(nf3)
            s = win - k1 + 1      # after conv1
            s = s - 2             # conv2
            s = s // 2            # maxpool2
            s = s - 2             # conv3
            fsize = s * s * nf3   # e.g. win=11,k1=3 -> 9->7->3->1 => 1x1*nf3
            self.p['W4'] = rng.standard_normal((fsize, nd)) * (fsize ** -0.5)
            self.p['b4'] = np.zeros(nd)
            self.p['W5'] = rng.standard_normal((nd, nd2)) * (nd ** -0.5)
            self.p['b5'] = np.zeros(nd2)
            self.p['W6'] = rng.standard_normal((nd2, 1)) * (nd2 ** -0.5)
            self.p['b6'] = np.zeros(1)
        else:
            s = ((win - k1 + 1) // 2) - 2  # conv1 -> pool -> conv2
            fsize = s * s * nf2
            self.p['W3'] = rng.standard_normal((fsize, nd)) * (fsize ** -0.5)
            self.p['b3'] = np.zeros(nd)
            self.p['W4'] = rng.standard_normal((nd, 1)) * (nd ** -0.5)
            self.p['b4'] = np.zeros(1)
        self.m = {k: np.zeros_like(v) for k, v in self.p.items()}
        self.v = {k: np.zeros_like(v) for k, v in self.p.items()}
        self.t = 0

    @staticmethod
    def _conv_fwd(x, W, b):
        k = W.shape[0]
        cols = np.lib.stride_tricks.sliding_window_view(x, (k, k), axis=(1, 2))  # (N,oh,ow,Cin,k,k)
        return np.einsum('nhwcij,ijck->nhwk', cols, W) + b, cols

    @staticmethod
    def _conv_bwd(dout, cols, Wt, xshape):
        k = Wt.shape[0]
        dW = np.einsum('nhwcij,nhwk->ijck', cols, dout)
        db = dout.sum(axis=(0, 1, 2))
        N, H, Wd, Cin = xshape
        dx = np.zeros((N, H + k - 1, Wd + k - 1, Cin))
        for i in range(k):
            for j in range(k):
                dx[:, i:i + dout.shape[1], j:j + dout.shape[2], :] += \
                    np.einsum('nhwk,ck->nhwc', dout, Wt[i, j])
        return dx[:, (k - 1) // 2:dx.shape[1] - (k - 1) // 2, (k - 1) // 2:dx.shape[2] - (k - 1) // 2, :], dW, db

    @staticmethod
    def _pool_fwd(x):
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
        z1, c1 = self._conv_fwd(X, self.p['W1'], self.p['b1'])
        a1 = np.maximum(z1, 0)
        if self.deep:
            z2, c2 = self._conv_fwd(a1, self.p['W2'], self.p['b2'])
            a2 = np.maximum(z2, 0)
            p3, pcache = self._pool_fwd(a2)
            z3, c3 = self._conv_fwd(p3, self.p['W3'], self.p['b3'])
            a3 = np.maximum(z3, 0)
            f = a3.reshape(a3.shape[0], -1)
            z4 = f @ self.p['W4'] + self.p['b4']
            a4 = np.maximum(z4, 0)
            z5 = a4 @ self.p['W5'] + self.p['b5']
            a5 = np.maximum(z5, 0)
            z6 = a5 @ self.p['W6'] + self.p['b6']
            out = z6 if self.regress else 1.0 / (1.0 + np.exp(-z6))
            return out, (X, c1, a1, c2, a2, pcache, c3, a3, f, z4, a4, z5, a5)
        p2, pcache = self._pool_fwd(a1)
        z2, c2 = self._conv_fwd(p2, self.p['W2'], self.p['b2'])
        a2 = np.maximum(z2, 0)
        f = a2.reshape(a2.shape[0], -1)
        z3 = f @ self.p['W3'] + self.p['b3']
        a3 = np.maximum(z3, 0)
        z4 = a3 @ self.p['W4'] + self.p['b4']
        out = z4 if self.regress else 1.0 / (1.0 + np.exp(-z4))
        return out, (X, c1, a1, pcache, c2, a2, f, z3, a3)

    def _backward(self, cache, yb, prob):
        if self.deep:
            X, c1, a1, c2, a2, pcache, c3, a3, f, z4, a4, z5, a5 = cache
            n = len(yb)
            dz6 = (2.0 * (prob - yb) / n) if self.regress else ((prob - yb) / n)
            dW6 = a5.T @ dz6
            db6 = dz6.sum(axis=0)
            da5 = dz6 @ self.p['W6'].T
            dz5 = da5 * (z5 > 0)
            dW5 = a4.T @ dz5
            db5 = dz5.sum(axis=0)
            da4 = dz5 @ self.p['W5'].T
            dz4 = da4 * (z4 > 0)
            dW4 = f.T @ dz4
            db4 = dz4.sum(axis=0)
            df = dz4 @ self.p['W4'].T
            da3 = df.reshape(a3.shape)
            dz3 = da3 * (a3 > 0)
            dp3, dW3, db3 = self._conv_bwd(dz3, c3, self.p['W3'], (a2.shape[0], a2.shape[1] // 2, a2.shape[2] // 2, a2.shape[3]))
            da2 = self._pool_bwd(dp3, pcache)
            dz2 = da2 * (a2 > 0)
            da1_, dW2, db2 = self._conv_bwd(dz2, c2, self.p['W2'], a1.shape)
            dz1 = da1_ * (a1 > 0)
            _, dW1, db1 = self._conv_bwd(dz1, c1, self.p['W1'], X.shape)
            return {'W1': dW1, 'b1': db1, 'W2': dW2, 'b2': db2, 'W3': dW3, 'b3': db3,
                    'W4': dW4, 'b4': db4, 'W5': dW5, 'b5': db5, 'W6': dW6, 'b6': db6}
        X, c1, a1, pcache, c2, a2, f, z3, a3 = cache
        n = len(yb)
        dlogit = (2.0 * (prob - yb) / n) if self.regress else ((prob - yb) / n)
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
        dp2_full, dW2, db2 = self._conv_bwd(dz2, c2, self.p['W2'], p2shape)
        dp2 = self._pool_bwd(dp2_full, pcache)
        dz1 = dp2 * (a1 > 0)
        _, dW1, db1 = self._conv_bwd(dz1, c1, self.p['W1'], X.shape)
        return {'W1': dW1, 'b1': db1, 'W2': dW2, 'b2': db2, 'W3': dW3, 'b3': db3, 'W4': dW4, 'b4': db4}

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
                grads = self._backward(cache, yb, prob)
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
    import sys
    from sklearn.linear_model import LogisticRegression
    from sklearn.ensemble import RandomForestClassifier
    from sklearn.model_selection import StratifiedKFold, cross_val_score

    dom_base, dgm_base, sfx = hf.io_names(sys.argv[1] if len(sys.argv) > 1 else None)
    h_dom, dom = load_grid_np(dom_base)
    h_dgm, dgm = load_grid_np(dgm_base)
    nodata = h_dom['nodata']
    objects = hf.load_objects()
    osm = hf.dedupe_areas(hf.load_osm())

    F, diff = features(dom, dgm, nodata)
    std3 = np.array(hf.local_std3(dom.reshape(-1), h_dom['ncols'], h_dom['nrows']),
                    dtype=np.float64).reshape(h_dom['nrows'], h_dom['ncols'])
    Pw = patches(diff, std3)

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
    # CNN patches: the sliding-window views are aligned to the [RC:-RC] inner grid;
    # subsample the training cells BEFORE materializing patches (region grids have
    # millions of candidate cells - stacking all of them would be GBs)
    train_c = train_full[slc, slc]
    tc = np.argwhere(train_c)
    yc = pos_full[slc, slc][train_c].astype(int)
    print(f'training cells: {len(y)} (object {int(y.sum())}, kept {int((1 - y).sum())}); cnn patch candidates {len(yc)}')
    if len(y) > 25000:
        rng = np.random.default_rng(1)
        keep = rng.choice(len(y), 25000, replace=False)
        X, y = X[keep], y[keep]
        keepc = rng.choice(len(yc), min(25000, len(yc)), replace=False)
        tc, yc = tc[keepc], yc[keepc]
    Pc = patch_stack(Pw, tc[:, 0], tc[:, 1])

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
        ec = np.argwhere(elig_c)
        proba_c = np.zeros(elig_c.shape)
        for s in range(0, len(ec), 16384):
            ch = ec[s:s + 16384]
            proba_c[ch[:, 0], ch[:, 1]] = best_model.predict_proba(patch_stack(Pw, ch[:, 0], ch[:, 1]))[:, 1]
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

    with open(os.path.join(DATA, f'dom_object_mask{sfx}.bin'), 'wb') as f:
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
    with open(os.path.join(DATA, f'dom_object_mask{sfx}.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f, indent=2)
    print(f'wrote data/dom_object_mask{sfx}.bin + .json')


if __name__ == '__main__':
    main()
