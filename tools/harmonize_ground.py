"""Fill the region under bridges in the DGM along the cut/canyon centerline.

The DGM under bridges is not robust (artifacts/dunes; the DOM is occluded by the
deck). Neither a Laplace (harmonic) fill nor the bridge polygon's own axis is
ideal: harmonic fills create dunes, and the bridge direction is only an
approximation of the cut it spans. Instead, for each bridge polygon this is a 2D problem: MASK the bridge area
in the elevation field (the raw DGM there carries dune artifacts) and
interpolate the hole ALONG the motorway/cut direction (the covered-features tangent or
its perpendicular, whichever has the lower banks at the hole ends = the cut floor, not
the deck): the stencil is 1D, in that direction. The bridge
polygon ONLY defines the mask that needs to be filled; the orientation comes from
ALL rails/highways COVERED by the bridge (line points inside the polygon, any layer)
- the features in the cut define the cut direction, not the bridge. The tangent is
the length-weighted mean of the per-line covered directions (fallback: extreme
covered points on the polygon's PCA axis, then the PCA axis, which can be diagonal
for L-shaped/rectangular polygons). The masked area is the
bridge polygon + BRIDGE_BUFFER (2 m, the same mask the viewer uses for under-bridge features).
Two boundary cases: where the bridge continues into ramps, the bridge outline itself is a
valid boundary value; for the remaining (non-connected) rim, the bank value is the GROUND
(minimum) within an EPS = 6 m advance window beyond the hole edge ALONG the integration
direction, so cells aligned with the bridge edge (dune artifacts) are skipped without
overshooting sloped rims (which would recreate a dune under the bridge). Per 1 m bin
along the cut tangent, occluded cells are linearly interpolated along the tangent axis between
the valid non-occluded cells (np.interp uses only the nearest bank cells per side,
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


def bridge_tangent(poly, osm, pca_axis):
    """Representative tangent of ALL rails/highways COVERED by the bridge polygon
    (line points inside the polygon, any layer) - the features in the cut define
    the cut direction, not the bridge polygon itself. Length-weighted mean of the
    per-line covered directions (180-degree aligned); if the covered lines are not
    directionally coherent (e.g. crossing lines), falls back to the direction
    between the extreme covered points projected on the PCA axis, then to the PCA
    axis (which can be diagonal for L-shaped/rectangular polygons)."""
    acc = np.zeros(2)
    total = 0.0
    pts_all = []
    ref = None
    for f in osm['features']:
        p = f['properties']
        if f['geometry']['type'] != 'LineString':
            continue
        if not (p.get('highway') or p.get('railway')):
            continue
        coords = [hf.wgs84_to_utm33(lat, lon) for lon, lat in f['geometry']['coordinates']]
        inside = [q for q in coords if hf.point_in_poly(q[0], q[1], poly)]
        if len(inside) < 2:
            continue
        pts_all.extend(inside)
        P = np.array(inside)
        v = P[-1] - P[0]
        n = np.linalg.norm(v)
        if n < 1.0:
            continue
        u = v / n
        if ref is None:
            ref = u
        if u @ ref < 0:
            u = -u
        acc += n * u
        total += n
    if total > 1.0 and np.linalg.norm(acc) > 0.2 * total:
        return acc / np.linalg.norm(acc)
    if len(pts_all) >= 2:
        P = np.array(pts_all)
        c = P.mean(axis=0)
        proj = (P - c) @ pca_axis
        v = P[int(np.argmax(proj))] - P[int(np.argmin(proj))]
        n = np.linalg.norm(v)
        if n > 5.0:
            return v / n
    return pca_axis


def _point_in_poly_grid(ee, nn, poly):
    inside = np.zeros(ee.shape, dtype=bool)
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        with np.errstate(divide='ignore', invalid='ignore'):
            cond = ((yi > nn) != (yj > nn)) & (ee < (xj - xi) * (nn - yi) / (yj - yi) + xi)
        inside ^= cond
        j = i
    return inside


def _dist_to_edges_grid(ee, nn, poly):
    dedge = np.full(ee.shape, np.inf)
    j = len(poly) - 1
    for i in range(len(poly)):
        x1, y1 = poly[j]
        x2, y2 = poly[i]
        dx, dy = x2 - x1, y2 - y1
        L2 = dx * dx + dy * dy
        if L2 == 0:
            d = np.hypot(ee - x1, nn - y1)
        else:
            t = np.clip(((ee - x1) * dx + (nn - y1) * dy) / L2, 0.0, 1.0)
            d = np.hypot(ee - (x1 + t * dx), nn - (y1 + t * dy))
        dedge = np.minimum(dedge, d)
        j = i
    return dedge


def fill_poly(g, h, poly, osm, axis=None, ramp_polys=None):
    """Fill the cells inside one bridge polygon from the surrounding valid DGM.

    2D problem: the bridge area is MASKED in the elevation field (the raw DGM
    there carries dune artifacts) and the hole is interpolated ALONG the
    representative tangent of the covered cut features (the motorway/tracks under
    the bridge): the stencil is mostly 1D, in the tangent direction - per 1 m
    bin across the motorway, linear interpolation along the tangent between the
    valid non-occluded cells of the same bin (np.interp uses only the nearest
    bank cells on each side, so distant low ground like the canal ~1.3 km away
    cannot cut a trench), then a diffusion inside the mask only (rim fixed)
    smooths the fill across the bins too.
    Returns (occ, filled)."""
    nr, nc, cs = h['nrows'], h['ncols'], h['cellsize']
    nodata = h['nodata']
    pts = np.array(poly)
    c = pts.mean(axis=0)
    cov = np.cov((pts - c).T)
    evals, evecs = np.linalg.eigh(cov)
    pca = evecs[:, int(np.argmax(evals))]
    a = bridge_tangent(poly, osm, pca)  # representative tangent of the covered features
    # (if axis is None, it is chosen below as the motorway/cut direction: the
    # covered tangent or its perpendicular with the lower banks next to the hole)
    xs = pts[:, 0]
    ys = pts[:, 1]
    # local sub-window around the polygon (banks only needed nearby; keeps the
    # region-wide run fast - the fill is a local 2D problem)
    margin = 400.0
    r0 = max(0, int((ys.min() - margin - h['origin_y']) / cs) - 1)
    r1 = min(nr, int((ys.max() + margin - h['origin_y']) / cs) + 2)
    c0 = max(0, int((xs.min() - margin - h['origin_x']) / cs) - 1)
    c1 = min(nc, int((xs.max() + margin - h['origin_x']) / cs) + 2)
    occ = np.zeros((nr, nc), dtype=bool)
    rr, cc = np.meshgrid(np.arange(r0, r1), np.arange(c0, c1), indexing='ij')
    ee = h['origin_x'] + (cc + 0.5) * cs
    nn = h['origin_y'] + (rr + 0.5) * cs
    # MASK the bridge area = polygon + BRIDGE_BUFFER (same mask the viewer uses
    # for under-bridge features). The bridge outline itself is an OK boundary
    # value where the bridge continues into ramps, but cells aligned with the
    # hole edge can carry dune artifacts - so when picking bank values below,
    # advance EPS along the integration direction past the hole edge to make
    # sure we hit a genuine ground value
    inside = _point_in_poly_grid(ee, nn, poly)
    mask = inside | (_dist_to_edges_grid(ee, nn, poly) <= hf.BRIDGE_BUFFER)
    occ[r0:r1, c0:c1] = mask
    if not mask.any():
        return occ, g.copy()
    gsub = g[r0:r1, c0:c1]
    valid = gsub != nodata
    if axis is None:
        # choose the integration axis = motorway/cut direction: the covered
        # tangent or its perpendicular, whichever has the LOWER bank median next
        # to the hole (the cut floor, not the deck/ramp at the bridge ends)
        def bank_median(axis_c):
            # banks the interpolation along axis_c would actually use: cells just
            # beyond the hole's s-extent, within the hole's w-extent (a ring at
            # the hole ends along axis_c, not the side rims)
            perp_c = np.array([-axis_c[1], axis_c[0]])
            s_all = (ee - c[0]) * axis_c[0] + (nn - c[1]) * axis_c[1]
            w_all = (ee - c[0]) * perp_c[0] + (nn - c[1]) * perp_c[1]
            sv = s_all[mask]
            wv = w_all[mask]
            if sv.size == 0:
                return np.inf
            lo, hi = sv.min(), sv.max()
            wlo, whi = wv.min(), wv.max()
            bsel = (valid & ~mask) & (w_all >= wlo) & (w_all <= whi) \
                & (((s_all >= lo - 30) & (s_all < lo)) | ((s_all > hi) & (s_all <= hi + 30)))
            return float(np.median(gsub[bsel])) if bsel.any() else np.inf
        perp_a = np.array([-a[1], a[0]])
        axis = a if bank_median(a) <= bank_median(perp_a) else perp_a
    axis = np.asarray(axis, dtype=np.float64)
    axis = axis / np.linalg.norm(axis)
    perp = np.array([-axis[1], axis[0]])     # bin axis (across the motorway)
    s = (ee - c[0]) * axis[0] + (nn - c[1]) * axis[1]      # integration direction
    w = (ee - c[0]) * perp[0] + (nn - c[1]) * perp[1]      # bin axis (across)
    wbin = np.round(w).astype(np.int64)
    bank = valid & ~mask
    from scipy.ndimage import uniform_filter
    # ramp cells (OSM ramp areas touching the bridge): where the hole edge meets
    # a ramp, the value ON the bridge boundary is used (no EPS advance) so the
    # ramp stays connected to the bridge
    ramp_sub = None
    if ramp_polys:
        ramp_sub = np.zeros(ee.shape, dtype=bool)
        for rp in ramp_polys:
            ramp_sub |= _point_in_poly_grid(ee, nn, rp)
    # bank values are the RAW rim cells (the rim looks correct), so the
    # interpolated hole edge is continuous with the surrounding DGM at the
    # polygon boundary; the in-hole diffusion below smooths the interior
    bank_by_bin = {}
    for r, c in np.argwhere(bank):
        bank_by_bin.setdefault(int(wbin[r, c]), []).append(
            (float(s[r, c]), float(gsub[r, c]), bool(ramp_sub[r, c]) if ramp_sub is not None else False))
    occ_by_bin = {}
    for r, c in np.argwhere(mask):
        occ_by_bin.setdefault(int(wbin[r, c]), []).append((r, c))
    all_bank = np.array(sorted((p[0], p[1]) for p in (q for cells in bank_by_bin.values() for q in cells))) if bank.any() else None
    TWIN = 0  # strictly 1D stencil: banks only from the same cross-bin (no heights
              # from next to the motorway); the in-hole diffusion smooths across bins
    EPS = 6.0  # default: advance up to this far along the integration direction past
               # the hole edge and hit the GROUND (minimum) value in that advance
               # window - skips edge-aligned artifact spikes without overshooting
               # sloped rims (which would recreate a dune under the bridge).
               # Exception: where the hole edge touches a ramp, the value ON the
               # bridge boundary is used instead, so the ramp stays connected.
    mask_s = {}
    for b, cells in occ_by_bin.items():
        ss = [float(s[r, c]) for r, c in cells]
        mask_s[b] = (min(ss), max(ss))

    def side_banks(side_pts, edge, is_left):
        if not side_pts:
            return []
        edge_pts = [p for p in side_pts if abs(p[0] - edge) <= 2.0]
        if any(p[2] for p in edge_pts):
            return side_pts  # ramp on this side: use the boundary value as-is
        # advance window: from the hole edge outwards to edge+EPS along s
        if is_left:
            adv = [p for p in side_pts if edge - EPS <= p[0] < edge]
            beyond = [p for p in side_pts if p[0] < edge - EPS]
        else:
            adv = [p for p in side_pts if edge < p[0] <= edge + EPS]
            beyond = [p for p in side_pts if p[0] > edge + EPS]
        if adv:
            anchor = min(adv, key=lambda p: p[1])  # the ground value in the window
            return [anchor] + beyond
        return side_pts  # no cells in the advance window: use the edge as-is

    filled = gsub.astype(np.float64).copy()
    for b, cells in occ_by_bin.items():
        pts = []
        for wb in range(b - TWIN, b + TWIN + 1):
            pts.extend(bank_by_bin.get(wb, []))
        pts = sorted(pts)
        if pts:
            # hole s-extent over the TWIN bin window = the keep-out zone
            lo, hi = np.inf, -np.inf
            for wb in range(b - TWIN, b + TWIN + 1):
                if wb in mask_s:
                    lo = min(lo, mask_s[wb][0])
                    hi = max(hi, mask_s[wb][1])
            left = [p for p in pts if p[0] < lo]
            right = [p for p in pts if p[0] > hi]
            kept = side_banks(left, lo, True) + side_banks(right, hi, False)
            if kept:
                pts = kept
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
        filled = np.where(mask, sm, filled)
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
    # DOM is needed to detect ramp areas (elevated DOM near a bridge) - where the
    # hole edge touches a ramp, the boundary value ON the bridge outline is used
    # (no EPS advance) so the ramp stays connected to the bridge
    dom_base = base_in.replace('dgm', 'dom')
    dh, dom = hf.load_grid(dom_base)
    osm = hf.dedupe_areas(hf.load_osm())
    bridges = []
    for f in osm['features']:
        if f['properties'].get('man_made') == 'bridge':
            for ring in hf.geojson_rings(f):
                bridges.append(hf.project_ring(ring))  # the bridge only defines the MASK
    bridge_polys_all = bridges
    ramp_polys = []
    for f in osm['features']:
        p = f['properties']
        if f['geometry']['type'] not in ('Polygon', 'GeometryCollection'):
            continue
        for ring in hf.geojson_rings(f):
            poly = hf.project_ring(ring)
            if hf.area_is_ramp(poly, p, (h, dgm), (dh, dom), bridge_polys_all):
                ramp_polys.append(poly)
    print(f'ramp areas detected: {len(ramp_polys)}')

    u = g.copy()
    occ_all = np.zeros((nr, nc), dtype=bool)
    for poly in bridges:
        # ramps touching THIS bridge polygon
        touching = [rp for rp in ramp_polys
                    if any(hf.point_in_poly(x, y, poly) for x, y in rp)
                    or min(hf.dist_to_poly_edges(x, y, poly) for x, y in rp) <= hf.TOUCH_RADIUS]
        # interpolation direction = ALONG the representative tangent of the
        # covered cut features (2D problem: the bridge polygon is the mask, the hole
        # is interpolated across it)
        occ, filled = fill_poly(g, h, poly, osm, ramp_polys=touching)
        occ_all |= occ
        u[occ] = filled[occ]

    hole = occ_all & (g != nodata)  # occ_all = bridge polygons + BRIDGE_BUFFER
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
        'method': 'mask bridge area (polygon + BRIDGE_BUFFER; the bridge ONLY defines the mask) + interpolate ALONG the motorway/cut direction: the representative tangent of all rails/highways covered by the bridge polygon (length-weighted mean of per-line covered directions; fallback: extreme covered points on the PCA axis, then PCA) OR its perpendicular, whichever has the lower bank median at the hole ends (the cut floor, not the deck/ramp); the stencil is strictly 1D along that axis (TWIN=0): per 1 m cross-bin, occluded cells linearly interpolated along the axis between valid non-occluded cells of the same bin; bank values default to the ground (minimum) within an EPS=6 m advance window beyond the hole edge along the integration axis (skips edge-aligned artifact cells without overshooting sloped rims) unless the edge touches a ramp area, where the value on the bridge boundary is used so the ramp stays connected; then 60x in-hole 3x3 diffusion with the rim fixed',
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
    header['label'] = header.get('label', '') + ' - bridge areas masked, hole interpolated along the covered-features (motorway) tangent'
    header.update(metrics)
    with open(base + '.json', 'w', encoding='utf-8') as f:
        json.dump(header, f, ensure_ascii=False, indent=2)
    print(f'wrote {base}.bin/.json')


if __name__ == '__main__':
    main()
