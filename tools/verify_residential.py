"""Verify the DOM object filter on residential roads: the filtered DOM must
reproduce the DGM on residential road cells (ground level), while buildings are
kept (never masked, keep their DOM height). Writes data/raw/residential_metrics.json.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import heightfield as hf

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(REPO, 'data', 'raw')

LINE_BUFFER_M = 3.0


def pct(sorted_vals, q):
    if not sorted_vals:
        return None
    i = min(len(sorted_vals) - 1, max(0, int(round(q / 100.0 * (len(sorted_vals) - 1)))))
    return sorted_vals[i]


def stats(vals):
    s = sorted(vals)
    return {
        'n': len(s),
        'median': round(pct(s, 50), 3) if s else None,
        'p90': round(pct(s, 90), 3) if s else None,
        'p95': round(pct(s, 95), 3) if s else None,
        'p99': round(pct(s, 99), 3) if s else None,
        'max': round(s[-1], 3) if s else None,
    }


def main():
    dgm = hf.load_grid('dgm_friedenauer_bruecke')
    dom = hf.load_grid('dom_friedenauer_bruecke')
    h, domv = dom
    _, dgmv = dgm
    osm = hf.load_osm()
    objects = hf.load_objects()
    combined = hf.combined_dom_mask(dom, objects, dgm, osm)
    res_raw = hf.residential_road_mask(osm, h, LINE_BUFFER_M)

    bmask = bytearray(h['ncols'] * h['nrows'])
    cs = h['cellsize']
    for poly in hf.building_polys():
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                         min(h['nrows'], int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                             min(h['ncols'], int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                e = h['origin_x'] + (col + 0.5) * cs
                if hf.point_in_poly(e, n, poly):
                    bmask[row * h['ncols'] + col] = 1

    # road cells on protected annotated surfaces (bridges, layer=1, elevated
    # areas) or inside building footprints are kept by design - exclude them
    # from the ground-road measurement
    geom = hf.build_dom_mask(dom, objects)
    protected = hf.protected_surface_mask(dom, dgm, osm, geom)
    res = bytearray(r & ~b & ~p for r, b, p in zip(res_raw, bmask, protected))
    res_idx = [i for i in range(len(res)) if res[i]]
    b_idx = [i for i in range(len(bmask)) if bmask[i]]
    res_overlap_building = sum(r & b for r, b in zip(res_raw, bmask))
    res_on_protected = sum(r & p for r, p in zip(res_raw, protected))

    res_unmasked = [domv[i] - dgmv[i] for i in res_idx if not combined[i]]
    res_masked = [domv[i] - dgmv[i] for i in res_idx if combined[i]]
    res_all = [domv[i] - dgmv[i] for i in res_idx]
    res_filtered_err = [abs(domv[i] - dgmv[i]) if not combined[i] else 0.0 for i in res_idx]

    b_unmasked = [domv[i] - dgmv[i] for i in b_idx if not combined[i]]
    b_masked_frac = (sum(1 for i in b_idx if combined[i]) / max(1, len(b_idx)))

    metrics = {
        'line_buffer_m': LINE_BUFFER_M,
        'residential': {
            'cells': len(res_idx),
            'cells_overlapping_buildings_excluded': res_overlap_building,
            'cells_on_protected_surfaces_excluded': res_on_protected,
            'masked_cells': len(res_masked),
            'masked_fraction': round(len(res_masked) / max(1, len(res_idx)), 4),
            'unmasked_diff_dom_minus_dgm': stats(res_unmasked),
            'unmasked_abs_diff': stats([abs(v) for v in res_unmasked]),
            'masked_diff_dom_minus_dgm': stats(res_masked),
            'all_cells_diff_dom_minus_dgm': stats(res_all),
            'unfiltered_frac_abs_diff_gt_1m': round(sum(1 for v in res_all if abs(v) > 1.0) / max(1, len(res_all)), 4),
            'filtered_abs_err_vs_dgm': stats(res_filtered_err),
        },
        'buildings': {
            'cells': len(b_idx),
            'masked_fraction': round(b_masked_frac, 4),
            'unmasked_diff_dom_minus_dgm': stats(b_unmasked),
            'frac_diff_gt_3m': round(sum(1 for v in b_unmasked if v > 3.0) / max(1, len(b_unmasked)), 4),
        },
    }
    os.makedirs(RAW, exist_ok=True)
    with open(os.path.join(RAW, 'residential_metrics.json'), 'w', encoding='utf-8') as f:
        json.dump(metrics, f, indent=2)

    r = metrics['residential']
    b = metrics['buildings']
    print('residential road cells:', r['cells'], f"masked {r['masked_cells']} ({r['masked_fraction']:.1%})")
    print('  unmasked dom-dgm:', r['unmasked_diff_dom_minus_dgm'])
    print('  unmasked |dom-dgm|:', r['unmasked_abs_diff'])
    print('  masked (object) dom-dgm:', r['masked_diff_dom_minus_dgm'])
    print('  unfiltered frac |dom-dgm|>1m:', r['unfiltered_frac_abs_diff_gt_1m'])
    print('  filtered |domf-dgm| on residential cells:', r['filtered_abs_err_vs_dgm'])
    print('building cells:', b['cells'], f"masked {b['masked_fraction']:.2%}", 'frac dom-dgm>3m:', b['frac_diff_gt_3m'])
    print('  unmasked building dom-dgm:', b['unmasked_diff_dom_minus_dgm'])
    print('wrote data/raw/residential_metrics.json')


if __name__ == '__main__':
    main()
