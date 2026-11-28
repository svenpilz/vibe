"""Fill the region under bridges in the DGM along the cut/canyon centerline.

The DGM under bridges is not robust (artifacts/dunes; the DOM is occluded by the
deck). Neither a Laplace (harmonic) fill nor the bridge polygon's own axis is
ideal: harmonic fills create dunes, and the bridge direction is only an
approximation of the cut it spans. Instead, for each bridge polygon, work in
bridge-axis coordinates (t tangential, d cross-normal - only to define the
coordinate system), find the cut centerline from the DGM itself: per 1 m bin
along t, the minimum of the 3x3-smoothed DGM over the non-occluded cells of that
bin. Every bridge-occluded cell is then filled with that cut-bottom profile
linearly interpolated along t (np.interp). Result: smooth, follows the canyon
under the bridge, continuous with the cut on both approaches, no dunes.

Usage: python3 tools/harmonize_ground.py [in_base] [out_base]
(defaults: dgm_friedenauer_bruecke -> dgm_canyon_friedenauer_bruecke)
"""
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import heightfield as hf

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')


def fill_poly(g, h, poly):
    """Fill the cells inside one bridge polygon from the cut-centerline profile.

    Returns (occ, filled)."""
    nr, nc, cs = h['nrows'], h['ncols'], h['cellsize']
    nodata = h['nodata']
    pts = np.array(poly)
    c = pts.mean(axis=0)
    cov = np.cov((pts - c).T)
    evals, evecs = np.linalg.eigh(cov)
    a = evecs[:, int(np.argmax(evals))]      # bridge tangential axis (coordinate system only)
    xs = pts[:, 0]
    ys = pts[:, 1]
    occ = np.zeros((nr, nc), dtype=bool)
    for row in range(max(0, int((ys.min() - h['origin_y']) / cs - 0.5)),
                     min(nr, int((ys.max() - h['origin_y']) / cs - 0.5) + 2)):
        n = h['origin_y'] + (row + 0.5) * cs
        for col in range(max(0, int((xs.min() - h['origin_x']) / cs - 0.5)),
                         min(nc, int((xs.max() - h['origin_x']) / cs - 0.5) + 2)):
            e = h['origin_x'] + (col + 0.5) * cs
            if hf.point_in_poly(e, n, poly):
                occ[row, col] = True
    if not occ.any():
        return occ, g.copy()
    rr, cc = np.meshgrid(np.arange(nr), np.arange(nc), indexing='ij')
    ee = h['origin_x'] + (cc + 0.5) * cs
    nn = h['origin_y'] + (rr + 0.5) * cs
    t = (ee - c[0]) * a[0] + (nn - c[1]) * a[1]
    valid = g != nodata
    bank = valid & ~occ
    # cut-bottom profile: per 1 m tangential bin, min of the 3x3-smoothed DGM over
    # the non-occluded cells of the bin (the canyon centerline height)
    from scipy.ndimage import uniform_filter
    gs = uniform_filter(np.where(valid, g, np.inf), size=3)
    tbin = np.round(t).astype(np.int64)
    bb = tbin[bank]
    vv = gs[bank]
    order = np.argsort(bb, kind='stable')
    bb = bb[order]
    vv = vv[order]
    uniq, first = np.unique(bb, return_index=True)
    prof_h = np.minimum.reduceat(vv, first)
    prof_t = uniq.astype(np.float64)
    # fill occluded cells with the profile interpolated along t
    filled = g.copy()
    filled[occ] = np.interp(t[occ], prof_t, prof_h)
    return occ, filled


def main():
    base_in = sys.argv[1] if len(sys.argv) > 1 else 'dgm_friedenauer_bruecke'
    base_out = sys.argv[2] if len(sys.argv) > 2 else 'dgm_canyon_friedenauer_bruecke'
    h, dgm = hf.load_grid(base_in)
    nr, nc = h['nrows'], h['ncols']
    nodata = h['nodata']
    g = np.array(dgm, dtype=np.float64).reshape(nr, nc)
    osm = hf.dedupe_areas(hf.load_osm())
    bridges = hf.bridge_polygons(osm)

    u = g.copy()
    occ_all = np.zeros((nr, nc), dtype=bool)
    for poly in bridges:
        occ, filled = fill_poly(g, h, poly)
        occ_all |= occ
        u[occ] = filled[occ]

    hole = occ_all & (g != nodata)
    # metrics: smoothness inside the hole + boundary continuity
    jumps = []
    for r, c in np.argwhere(hole):
        for dr, dc in ((1, 0), (0, 1)):
            rr, cc = r + dr, c + dc
            if 0 <= rr < nr and 0 <= cc < nc and hole[rr, cc]:
                jumps.append(abs(u[r, c] - u[rr, cc]))
    jumps.sort()
    bjump = 0.0
    for r, c in np.argwhere(hole):
        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            rr, cc = r + dr, c + dc
            if 0 <= rr < nr and 0 <= cc < nc and not hole[rr, cc] and g[rr, cc] != nodata:
                bjump = max(bjump, abs(u[r, c] - g[rr, cc]))
    diff = u[hole] - g[hole]
    metrics = {
        'method': 'canyon-centerline fill: per 1 m bin along the bridge tangential axis, min of the 3x3-smoothed DGM over non-occluded cells (the cut centerline), linearly interpolated along t under the bridge',
        'hole_cells': int(hole.sum()),
        'max_adjacent_jump_inside_hole_m': round(jumps[-1], 4) if jumps else 0.0,
        'p99_adjacent_jump_inside_hole_m': round(jumps[int(0.99 * (len(jumps) - 1))], 4) if jumps else 0.0,
        'max_boundary_jump_m': round(bjump, 4),
        'hole_fill_vs_raw_dgm_min_m': round(float(diff.min()), 3),
        'hole_fill_vs_raw_dgm_max_m': round(float(diff.max()), 3),
        'hole_fill_vs_raw_dgm_mean_abs_m': round(float(np.abs(diff).mean()), 3),
    }
    print(json.dumps(metrics, indent=2))

    base = os.path.join(DATA, base_out)
    with open(base + '.bin', 'wb') as f:
        f.write(u.astype('<f4').tobytes())
    header = {k: h[k] for k in ('label', 'crs', 'origin_x', 'origin_y', 'cellsize', 'ncols', 'nrows', 'nodata', 'value_convention', 'source_tiles', 'source_feed', 'license') if k in h}
    header['label'] = header.get('label', '') + ' - canyon-centerline filled under bridges'
    header.update(metrics)
    with open(base + '.json', 'w', encoding='utf-8') as f:
        json.dump(header, f, ensure_ascii=False, indent=2)
    print(f'wrote {base}.bin/.json')


if __name__ == '__main__':
    main()
