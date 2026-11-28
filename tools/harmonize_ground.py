"""Fill the region under bridges in the DGM along the cut/canyon centerline.

The DGM under bridges is not robust (artifacts/dunes; the DOM is occluded by the
deck). Neither a Laplace (harmonic) fill nor the bridge polygon's own axis is
ideal: harmonic fills create dunes, and the bridge direction is only an
approximation of the cut it spans. Instead, for each bridge polygon this is a 2D problem: MASK the bridge area
in the elevation field (the raw DGM there carries dune artifacts) and
interpolate the hole ORTHOGONAL to the bridge's average tangent. The tangent is
taken from the bridge's main connections (start/end): road/rail lines that touch
the bridge polygon in 2D (a vertex inside the polygon or within 2 m of its edges)
AND carry the same `layer` tag as the bridge; the tangent is the direction between
their extreme points projected on the polygon. PCA of the polygon is only the
fallback since it can be diagonal for L-shaped/rectangular polygons. Per 1 m bin across the bridge,
occluded cells are linearly interpolated along the orthogonal axis between the
valid non-occluded cells (np.interp uses only the nearest bank cells per side,
so distant low ground like the canal ~1.3 km away cannot cut a trench), then a
diffusion inside the mask only (rim fixed) smooths the fill along the bin axis.
Result: the ground under the bridge is the smooth continuation of the terrain
on both sides, following the cut the road/tracks below run in - not the deck.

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


def bridge_tangent(poly, osm, pca_axis, bridge_layer=None):
    """Main bridge tangent from the bridge's main connections (start/end): the
    road/rail lines that touch the bridge polygon in 2D (a vertex inside the
    polygon or within 2 m of its edges) AND carry the same `layer` tag as the
    bridge itself. The tangent is the direction between their extreme points
    projected on the polygon (the start->end connection direction). Falls back
    to the PCA axis (which can be diagonal for L-shaped/rectangular polygons)."""
    pts = np.array(poly)
    c = pts.mean(axis=0)
    conn = []
    for f in osm['features']:
        p = f['properties']
        if f['geometry']['type'] != 'LineString':
            continue
        if not (p.get('highway') or p.get('railway')):
            continue
        # only lines on the bridge's own layer are its connections; tracks
        # passing under (different layer) run across the bridge, not along it
        if str(p.get('layer')) != str(bridge_layer):
            continue
        coords = [hf.wgs84_to_utm33(lat, lon) for lon, lat in f['geometry']['coordinates']]
        inside = [q for q in coords if hf.point_in_poly(q[0], q[1], poly)]
        if not inside and not any(hf.dist_to_poly_edges(q[0], q[1], poly) <= 2.0 for q in coords):
            continue
        conn.extend(inside or coords)
    if len(conn) >= 2:
        P = np.array(conn)
        proj = (P - c) @ pca_axis
        p0, p1 = P[int(np.argmin(proj))], P[int(np.argmax(proj))]
        v = p1 - p0
        n = np.linalg.norm(v)
        if n > 5.0:
            return v / n
    return pca_axis


def fill_poly(g, h, poly, osm, bridge_layer=None, axis=None):
    """Fill the cells inside one bridge polygon from the surrounding valid DGM.

    2D problem: the bridge area is MASKED in the elevation field (the raw DGM
    there carries dune artifacts) and the hole is interpolated ORTHOGONAL to the
    bridge's average tangent (PCA axis of the polygon): per 1 m bin across,
    linear interpolation along the axis between the valid non-occluded cells
    (np.interp uses only the nearest bank cells on each side, so distant low
    ground like the canal ~1.3 km away cannot cut a trench), then a diffusion
    inside the mask only (rim fixed) smooths the fill along the bin axis too.
    Returns (occ, filled)."""
    nr, nc, cs = h['nrows'], h['ncols'], h['cellsize']
    nodata = h['nodata']
    pts = np.array(poly)
    c = pts.mean(axis=0)
    cov = np.cov((pts - c).T)
    evals, evecs = np.linalg.eigh(cov)
    pca = evecs[:, int(np.argmax(evals))]
    a = bridge_tangent(poly, osm, pca, bridge_layer)  # main connection start->end (PCA fallback)
    if axis is None:
        axis = np.array([-a[1], a[0]])       # orthogonal to the bridge tangent
    axis = np.asarray(axis, dtype=np.float64)
    axis = axis / np.linalg.norm(axis)
    perp = np.array([-axis[1], axis[0]])     # bin axis (across the integration direction)
    xs = pts[:, 0]
    ys = pts[:, 1]
    # local sub-window around the polygon (banks only needed nearby; keeps the
    # region-wide run fast - the fill is a local 2D problem)
    margin = 250.0
    r0 = max(0, int((ys.min() - margin - h['origin_y']) / cs) - 1)
    r1 = min(nr, int((ys.max() + margin - h['origin_y']) / cs) + 2)
    c0 = max(0, int((xs.min() - margin - h['origin_x']) / cs) - 1)
    c1 = min(nc, int((xs.max() + margin - h['origin_x']) / cs) + 2)
    occ = np.zeros((nr, nc), dtype=bool)
    rr, cc = np.meshgrid(np.arange(r0, r1), np.arange(c0, c1), indexing='ij')
    ee = h['origin_x'] + (cc + 0.5) * cs
    nn = h['origin_y'] + (rr + 0.5) * cs
    inside = np.zeros(ee.shape, dtype=bool)
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        with np.errstate(divide='ignore', invalid='ignore'):
            cond = ((yi > nn) != (yj > nn)) & (ee < (xj - xi) * (nn - yi) / (yj - yi) + xi)
        inside ^= cond
        j = i
    occ[r0:r1, c0:c1] = inside
    if not inside.any():
        return occ, g.copy()
    s = (ee - c[0]) * axis[0] + (nn - c[1]) * axis[1]      # integration direction
    w = (ee - c[0]) * perp[0] + (nn - c[1]) * perp[1]      # bin axis (across)
    wbin = np.round(w).astype(np.int64)
    gsub = g[r0:r1, c0:c1]
    valid = gsub != nodata
    bank = valid & ~inside
    from scipy.ndimage import uniform_filter
    # bank values are the RAW rim cells (the rim looks correct), so the
    # interpolated hole edge is continuous with the surrounding DGM at the
    # polygon boundary; the in-hole diffusion below smooths the interior
    bank_by_bin = {}
    for r, c in np.argwhere(bank):
        bank_by_bin.setdefault(int(wbin[r, c]), []).append((float(s[r, c]), float(gsub[r, c])))
    occ_by_bin = {}
    for r, c in np.argwhere(inside):
        occ_by_bin.setdefault(int(wbin[r, c]), []).append((r, c))
    all_bank = np.array(sorted((float(s[r, c]), float(gsub[r, c])) for r, c in np.argwhere(bank))) if bank.any() else None
    TWIN = 2  # +/- bins along the cross axis: bank cells from a 5 m window smooth
              # the fill along the bridge too (no per-bin steps)
    filled = gsub.astype(np.float64).copy()
    for b, cells in occ_by_bin.items():
        pts = []
        for wb in range(b - TWIN, b + TWIN + 1):
            pts.extend(bank_by_bin.get(wb, []))
        pts = sorted(pts)
        if pts:
            dd = np.array([p[0] for p in pts])
            vv2 = np.array([p[1] for p in pts])
        elif all_bank is not None and len(all_bank):
            dd, vv2 = all_bank[:, 0], all_bank[:, 1]  # fallback: nearest bank overall
        else:
            dd = vv2 = None
        for r, c in cells:
            filled[r, c] = np.interp(s[r, c], dd, vv2) if dd is not None else gsub[r, c]
    # smooth the filled hole (diffusion inside the mask only, rim stays fixed at
    # the bank values) so the interpolation is also smooth along the bin axis
    for _ in range(60):
        sm = uniform_filter(filled, size=3, mode='nearest')
        filled = np.where(inside, sm, filled)
    out = g.copy()
    out[r0:r1, c0:c1] = filled
    return occ, out


def main():
    base_in = sys.argv[1] if len(sys.argv) > 1 else 'dgm_friedenauer_bruecke'
    base_out = sys.argv[2] if len(sys.argv) > 2 else 'dgm_canyon_friedenauer_bruecke'
    h, dgm = hf.load_grid(base_in)
    nr, nc = h['nrows'], h['ncols']
    nodata = h['nodata']
    g = np.array(dgm, dtype=np.float64).reshape(nr, nc)
    osm = hf.dedupe_areas(hf.load_osm())
    bridges = []
    for f in osm['features']:
        if f['properties'].get('man_made') == 'bridge':
            layer = f['properties'].get('layer')
            for ring in hf.geojson_rings(f):
                bridges.append((hf.project_ring(ring), layer))

    u = g.copy()
    occ_all = np.zeros((nr, nc), dtype=bool)
    for poly, blayer in bridges:
        # interpolation direction = orthogonal to the bridge's AVERAGE tangent
        # (2D problem: mask the bridge area, interpolate the hole across it)
        occ, filled = fill_poly(g, h, poly, osm, bridge_layer=blayer)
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
        'method': 'mask bridge area + interpolate orthogonal to the bridge average tangent: tangent from the main connections (road/rail lines touching the polygon in 2D with the same layer tag as the bridge, start/end extreme points; PCA fallback); per 1 m cross-bin, occluded cells linearly interpolated along the integration axis between valid non-occluded cells (bank from +/-2 bins), then 60x in-hole 3x3 diffusion with the rim fixed',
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
    header['label'] = header.get('label', '') + ' - bridge areas masked, hole interpolated orthogonal to the bridge tangent'
    header.update(metrics)
    with open(base + '.json', 'w', encoding='utf-8') as f:
        json.dump(header, f, ensure_ascii=False, indent=2)
    print(f'wrote {base}.bin/.json')


if __name__ == '__main__':
    main()
