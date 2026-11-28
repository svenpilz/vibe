"""Harmonically fill the region under the bridge in the DGM (boundary value problem).

The DGM under the bridge is not robust (the laser-derived bare-earth model has
artifacts/dunes there, and the DOM is occluded by the deck). So: cut out all
cells occluded by bridge polygons and solve Laplace's equation on the hole with
Dirichlet boundary values from the surrounding valid DGM cells (direct sparse
solve via scipy). Result: data/dgm_harmonic_friedenauer_bruecke.bin/.json - the
DGM with a smooth, artifact-free ground under the bridge. The viewer uses it as
the ground-layer base and for OSM features under the bridge.
"""
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import heightfield as hf

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')


def main():
    h, dgm = hf.load_grid('dgm_friedenauer_bruecke')
    nc, nr, cs = h['ncols'], h['nrows'], h['cellsize']
    nodata = h['nodata']
    osm = hf.dedupe_areas(hf.load_osm())
    bridges = hf.bridge_polygons(osm)

    # occluded cells: cell centers inside a bridge polygon
    occ = np.zeros((nr, nc), dtype=bool)
    for poly in bridges:
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                         min(nr, int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                             min(nc, int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                e = h['origin_x'] + (col + 0.5) * cs
                if hf.point_in_poly(e, n, poly):
                    occ[row, col] = True

    g = np.array(dgm, dtype=np.float64).reshape(nr, nc)
    valid = g != nodata
    hole = occ & valid
    # boundary: valid cells not in the hole but 8-adjacent to the hole
    nb = np.zeros_like(hole)
    for dr, dc in ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)):
        shifted = np.zeros_like(hole)
        shifted[max(0, dr):nr + min(0, dr), max(0, dc):nc + min(0, dc)] = \
            hole[max(0, -dr):nr + min(0, -dr), max(0, -dc):nc + min(0, -dc)]
        nb |= shifted
    boundary = valid & ~hole & nb

    # solve Laplace u_xx + u_yy = 0 on the hole, u = dgm on boundary (and outside)
    import scipy.sparse as sp
    import scipy.sparse.linalg as spla
    idx = np.argwhere(hole)
    index = -np.ones((nr, nc), dtype=np.int64)
    index[hole] = np.arange(len(idx))
    rows, cols, vals = [], [], []
    rhs = np.zeros(len(idx))
    for k, (r, c) in enumerate(idx):
        rows.append(k); cols.append(k); vals.append(4.0)
        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            rr, cc = r + dr, c + dc
            j = index[rr, cc]
            if j >= 0:
                rows.append(k); cols.append(j); vals.append(-1.0)
            elif boundary[rr, cc]:
                rhs[k] += g[rr, cc]
            # cells neither in hole nor boundary (nodata/outside) contribute 0
    A = sp.csr_matrix((vals, (rows, cols)), shape=(len(idx), len(idx)))
    u = g.copy()
    sol = spla.spsolve(A, rhs)
    u[hole] = sol

    # metrics: harmonic residual inside the hole, boundary continuity, artifact removal
    lap = (np.roll(u, 1, 0) + np.roll(u, -1, 0) + np.roll(u, 1, 1) + np.roll(u, -1, 1) - 4 * u)
    resid = float(np.abs(lap[hole]).max())
    bvals = []
    for r, c in np.argwhere(boundary):
        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            rr, cc = r + dr, c + dc
            if 0 <= rr < nr and 0 <= cc < nc and hole[rr, cc]:
                bvals.append(abs(u[rr, cc] - g[r, c]))
    max_bdiff = float(max(bvals)) if bvals else 0.0
    diff = u[hole] - g[hole]
    metrics = {
        'method': 'Laplace BVP on bridge-occluded hole (cells inside man_made=bridge polygons), Dirichlet boundary from adjacent valid DGM cells, direct sparse solve (scipy)',
        'hole_cells': int(hole.sum()),
        'boundary_cells': int(boundary.sum()),
        'max_laplace_residual_in_hole': resid,
        'max_boundary_jump_m': round(max_bdiff, 4),
        'hole_fill_vs_raw_dgm_min_m': round(float(diff.min()), 3),
        'hole_fill_vs_raw_dgm_max_m': round(float(diff.max()), 3),
        'hole_fill_vs_raw_dgm_mean_abs_m': round(float(np.abs(diff).mean()), 3),
    }
    print(json.dumps(metrics, indent=2))

    base = os.path.join(DATA, 'dgm_harmonic_friedenauer_bruecke')
    with open(base + '.bin', 'wb') as f:
        f.write(u.astype('<f4').tobytes())
    header = {k: h[k] for k in ('label', 'crs', 'origin_x', 'origin_y', 'cellsize', 'ncols', 'nrows', 'nodata', 'value_convention', 'source_tiles', 'source_feed', 'license')}
    header['label'] = header.get('label', '') + ' - harmonic fill under bridges'
    header.update(metrics)
    with open(base + '.json', 'w', encoding='utf-8') as f:
        json.dump(header, f, ensure_ascii=False, indent=2)
    print(f'wrote {base}.bin/.json')


if __name__ == '__main__':
    main()
