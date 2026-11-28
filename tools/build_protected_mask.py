"""Write data/protected_mask.bin (+ .json): cells on protected, annotated
surfaces (bridges, layer=1 areas, elevated area:highway areas, buildings,
ramp-line buffers) where the DOM is kept by design. The viewer loads this to
expand mapped-tree crowns without masking protected surfaces.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import heightfield as hf

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')


def main():
    dom_base, dgm_base, sfx = hf.io_names(sys.argv[1] if len(sys.argv) > 1 else None)
    dom = hf.load_grid_np(dom_base)
    dgm = hf.load_grid_np(dgm_base)
    osm = hf.load_osm()
    objects = hf.load_objects()
    geom = hf.build_dom_mask(dom, objects)  # base (tagged radii) for the p25 test
    mask = hf.protected_surface_mask(dom, dgm, osm, geom)
    h = dom[0]
    # vegetation landuse polygons (gardens/scrub/parks/...) as a cell mask, for
    # the viewer's DOM-derived canopy masking
    veg = bytearray(h['ncols'] * h['nrows'])
    cs = h['cellsize']
    for poly in hf.vegetation_polys():
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                         min(h['nrows'], int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                             min(h['ncols'], int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                e = h['origin_x'] + (col + 0.5) * cs
                if hf.point_in_poly(e, n, poly):
                    veg[row * h['ncols'] + col] = 1
    with open(os.path.join(DATA, f'vegetation_mask{sfx}.bin'), 'wb') as f:
        f.write(bytes(veg))
    veg_meta = {'cells': int(sum(veg)),
                'note': '1 = inside a vegetation landuse polygon (garden/scrub/wood/park/grass/...); canopy cells (DOM-DGM >= 2 m) there are masked out of the DOM'}
    veg_meta.update({k: h[k] for k in ('ncols', 'nrows', 'cellsize', 'origin_x', 'origin_y', 'nodata')})
    with open(os.path.join(DATA, f'vegetation_mask{sfx}.json'), 'w', encoding='utf-8') as f:
        json.dump(veg_meta, f, indent=2)
    print(f'wrote data/vegetation_mask{sfx}.bin + .json ({sum(veg)} cells)')
    with open(os.path.join(DATA, f'protected_mask{sfx}.bin'), 'wb') as f:
        f.write(bytes(mask))
    meta = {
        'cells': int(sum(mask)),
        'note': '1 = protected annotated surface (bridge / layer=1 / elevated road area / building / ramp-line buffer); the DOM is kept there, never masked',
    }
    meta.update({k: h[k] for k in ('ncols', 'nrows', 'cellsize', 'origin_x', 'origin_y', 'nodata')})
    with open(os.path.join(DATA, f'protected_mask{sfx}.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f, indent=2)
    print(f'wrote data/protected_mask{sfx}.bin + .json ({sum(mask)} cells)')


if __name__ == '__main__':
    main()
