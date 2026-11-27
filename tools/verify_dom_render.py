import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import geotiff
import heightfield as hf
import pngio

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(REPO, 'data', 'raw')


def learn_height_to_index(our_vals, wms_idx, nr, nc, nodata):
    pairs = {}
    for j in range(nr):
        row = nr - 1 - j
        base = row * nc
        for i in range(nc):
            h = our_vals[base + i]
            idx = wms_idx[j * nc + i]
            if h == nodata:
                continue
            pairs.setdefault(round(h, 2), []).append(idx)
    xs = sorted(pairs)
    ys = []
    for x in xs:
        v = sorted(pairs[x])
        ys.append(v[len(v) // 2])
    return xs, ys


def interp(x, xs, ys):
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    lo, hi = 0, len(xs) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if xs[mid] <= x:
            lo = mid
        else:
            hi = mid
    t = (x - xs[lo]) / (xs[hi] - xs[lo])
    return ys[lo] * (1 - t) + ys[hi] * t


def render_ours(name, xs, ys, palette, out_png):
    h, vals = hf.load_grid(name)
    nc, nr = h['ncols'], h['nrows']
    nodata = h['nodata']
    rgb = bytearray(nc * nr * 3)
    for j in range(nr):
        row = nr - 1 - j
        base = row * nc
        for i in range(nc):
            v = vals[base + i]
            if v == nodata:
                r, g, b = 0, 0, 0
            else:
                idx = int(round(interp(v, xs, ys)))
                idx = min(max(idx, 0), len(palette) - 1)
                r, g, b = palette[idx]
            d = (j * nc + i) * 3
            rgb[d] = r
            rgb[d + 1] = g
            rgb[d + 2] = b
    pngio.write_png(out_png, nc, nr, bytes(rgb))
    return nc, nr


def compare(name):
    h, vals = hf.load_grid(f'{name}_friedenauer_bruecke')
    nc, nr = h['ncols'], h['nrows']
    with open(os.path.join(RAW, f'{name}_wms_palette.json'), encoding='utf-8') as f:
        meta = json.load(f)
    palette = [tuple(c) for c in meta['palette']]
    tif = geotiff.read_raster(os.path.join(RAW, f'{name}_wms_palette.tif'))
    wms_idx = tif['values']
    rw, rh, wms_rgb = pngio.read_png(os.path.join(RAW, f'{name}_wms_reference.png'))
    assert (rw, rh) == (nc, nr), (rw, rh, nc, nr)
    xs, ys = learn_height_to_index(vals, wms_idx, nr, nc, h['nodata'])
    lut = []
    hmin, hmax = min(x for x in vals if x != h['nodata']), max(vals)
    steps = 1024
    for k in range(steps + 1):
        hv = hmin + (hmax - hmin) * k / steps
        idx = min(max(int(round(interp(hv, xs, ys))), 0), len(palette) - 1)
        lut.append([round(hv, 3), list(palette[idx])])
    with open(os.path.join(RAW, f'{name}_height_lut.json'), 'w', encoding='utf-8') as f:
        json.dump({'height_min': hmin, 'height_max': hmax, 'lut': lut}, f)
    ours_png = os.path.join(RAW, f'{name}_ours_render.png')
    render_ours(f'{name}_friedenauer_bruecke', xs, ys, palette, ours_png)
    _, _, ours_rgb = pngio.read_png(ours_png)

    exact = 0
    tol8 = tol16 = tol32 = 0
    total = nc * nr
    chan_dists = []
    height_diffs = []
    for j in range(nr):
        row = nr - 1 - j
        base = row * nc
        for i in range(nc):
            p = (j * nc + i) * 3
            o = ours_rgb[p:p + 3]
            w = wms_rgb[p:p + 3]
            d = max(abs(o[k] - w[k]) for k in range(3))
            chan_dists.append(d)
            if d == 0:
                exact += 1
            if d <= 8:
                tol8 += 1
            if d <= 16:
                tol16 += 1
            if d <= 32:
                tol32 += 1
            hv = vals[base + i]
            if hv != h['nodata']:
                wi = wms_idx[j * nc + i]
                wh = interp(wi, ys, xs)
                height_diffs.append(abs(hv - wh))
    height_diffs.sort()
    n = len(height_diffs)
    metrics = {
        'dataset': name,
        'window': {'ncols': nc, 'nrows': nr, 'origin_x': h['origin_x'], 'origin_y': h['origin_y'],
                   'crs': 'EPSG:25833'},
        'pixels_total': total,
        'pixels_height_compared': n,
        'exact_color_match': exact / total,
        'color_within_8': tol8 / total,
        'color_within_16': tol16 / total,
        'color_within_32': tol32 / total,
        'mean_max_channel_dist': sum(chan_dists) / total,
        'max_channel_dist': max(chan_dists),
        'height_diff_mean_m': sum(height_diffs) / n,
        'height_diff_p95_m': height_diffs[int(0.95 * n)],
        'height_diff_max_m': height_diffs[-1],
        'height_within_0.5m': sum(1 for d in height_diffs if d <= 0.5) / n,
        'height_within_1m': sum(1 for d in height_diffs if d <= 1.0) / n,
        'ours_render': os.path.basename(ours_png),
        'reference': f'{name}_wms_reference.png',
    }
    with open(os.path.join(RAW, f'{name}_match_metrics.json'), 'w', encoding='utf-8') as f:
        json.dump(metrics, f, indent=2)
    print(json.dumps(metrics, indent=2))
    return metrics


if __name__ == '__main__':
    names = sys.argv[1:] or ['dom', 'dgm']
    for name in names:
        compare(name)
