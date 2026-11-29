import functools
import json
import math
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from utm import wgs84_to_utm33

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')

BRIDGE_LAT, BRIDGE_LON = 52.467178, 13.337387
BRIDGE_E, BRIDGE_N = wgs84_to_utm33(BRIDGE_LAT, BRIDGE_LON)
BRIDGE_BUFFER = 2.0
DECK_CLAMP = 3.0
STRUCT_DIFF = 2.0
RAMP_RADIUS = 120.0
TOUCH_RADIUS = 20.0
POLY_SAMPLE_MARGIN = 2.0
VEHICULAR = {'motorway', 'motorway_link', 'trunk', 'trunk_link', 'primary', 'primary_link',
             'secondary', 'secondary_link', 'tertiary', 'tertiary_link', 'residential',
             'living_street', 'unclassified', 'road'}


def load_grid(name):
    with open(os.path.join(DATA, f'{name}.json'), encoding='utf-8') as f:
        header = json.load(f)
    with open(os.path.join(DATA, f'{name}.bin'), 'rb') as f:
        raw = f.read()
    n = header['ncols'] * header['nrows']
    assert len(raw) == n * 4
    return header, list(struct.unpack(f'<{n}f', raw))


def load_grid_np(name):
    """numpy zero-copy view of a grid (lazy numpy import; heightfield itself
    stays stdlib-only for the viewer/tests). Returns (header, flat float32 ndarray)."""
    import numpy as np
    with open(os.path.join(DATA, f'{name}.json'), encoding='utf-8') as f:
        header = json.load(f)
    with open(os.path.join(DATA, f'{name}.bin'), 'rb') as f:
        arr = np.frombuffer(f.read(), dtype='<f4')
    assert len(arr) == header['ncols'] * header['nrows']
    return header, arr


def load_osm():
    with open(os.path.join(DATA, 'osm_friedenauer_bruecke.geojson'), encoding='utf-8') as f:
        return json.load(f)


def load_objects():
    with open(os.path.join(DATA, 'osm_objects_friedenauer_bruecke.geojson'), encoding='utf-8') as f:
        return json.load(f)


def io_names(arg=None):
    """(dom_base, dgm_base, out_suffix) for the offline pipeline: default is the
    600x600 bridge window, 'region' is the whole-OSM-region grids."""
    if arg == 'region':
        return 'dom_osm_region', 'dgm_osm_region', '_osm_region'
    return 'dom_friedenauer_bruecke', 'dgm_friedenauer_bruecke', ''


def load_learned_mask(name='dom_object_mask'):
    """Learned object mask (tools/learn_dom_mask.py): uint8 grid, 1 = predicted object bump."""
    with open(os.path.join(DATA, name + '.json'), encoding='utf-8') as f:
        header = json.load(f)
    with open(os.path.join(DATA, name + '.bin'), 'rb') as f:
        raw = f.read()
    n = header['ncols'] * header['nrows']
    assert len(raw) == n
    return header, bytearray(struct.unpack(f'<{n}B', raw))


@functools.lru_cache(maxsize=1)
def _bbox_root():
    """Parsed raw bbox OSM XML, cached: the ~48 MB file was re-parsed on every
    building_polys()/vegetation_polys()/raw_way_poly() call otherwise."""
    import xml.etree.ElementTree as ET
    return ET.parse(os.path.join(DATA, 'raw', 'osm_friedenauer_bruecke_bbox.osm')).getroot()


@functools.lru_cache(maxsize=1)
def building_polys():
    """Building footprints from the raw bbox OSM XML (UTM33 polygons).
    Cached: callers only read the returned list."""
    root = _bbox_root()
    nodes = {n.get('id'): n for n in root.findall('node')}
    polys = []
    for w in root.findall('way'):
        tags = {t.get('k'): t.get('v') for t in w.findall('tag')}
        if 'building' not in tags and 'building:part' not in tags:
            continue
        coords = []
        for nd in w.findall('nd'):
            nn = nodes.get(nd.get('ref'))
            if nn is not None:
                coords.append(wgs84_to_utm33(float(nn.get('lat')), float(nn.get('lon'))))
        if len(coords) >= 3:
            polys.append(coords)
    return polys


VEGETATION_NATURAL = ('wood', 'scrub')
VEGETATION_LANDUSE = ('forest', 'grass', 'meadow', 'greenfield', 'recreation_ground')
VEGETATION_LEISURE = ('garden', 'park', 'nature_reserve')


@functools.lru_cache(maxsize=1)
def vegetation_polys():
    """Vegetation landuse polygons from the raw bbox OSM XML (UTM33 polys):
    gardens, scrub, woods, parks, grass - places where the DOM shows canopy,
    not ground. Cached: callers only read the returned list."""
    root = _bbox_root()
    nodes = {n.get('id'): n for n in root.findall('node')}
    polys = []
    for w in root.findall('way'):
        tags = {t.get('k'): t.get('v') for t in w.findall('tag')}
        if not (tags.get('natural') in VEGETATION_NATURAL
                or tags.get('landuse') in VEGETATION_LANDUSE
                or tags.get('leisure') in VEGETATION_LEISURE):
            continue
        coords = []
        for nd in w.findall('nd'):
            nn = nodes.get(nd.get('ref'))
            if nn is not None:
                coords.append(wgs84_to_utm33(float(nn.get('lat')), float(nn.get('lon'))))
        if len(coords) >= 3:
            polys.append(coords)
    return polys


TREE_CROWN_MAX_M = 14.0   # DOM-derived crown expansion radius cap around mapped trees
CROWN_DIFF_M = 2.0        # DOM-DGM >= this counts as crown/vegetation cell
RAMP_LINE_BUFFER_M = 7.0  # buffer around ramp lines that counts as protected surface


def combined_dom_mask(dom_grid, objects, dgm_grid=None, osm=None,
                      learned_name='dom_object_mask'):
    """Geometric lamp/tree mask (with DOM-derived crown expansion) OR learned
    object mask, PLUS object spikes standing ON protected
    surfaces (lamps/trees on a deck or embankment, relative to the local surface
    median), PLUS the catch-all: every cell elevated >= STRUCT_DIFF above the
    DGM that is not on a protected surface (bridges, layer=1, elevated road
    areas, buildings, ramp-line buffers) is an object spike and gets masked.
    Result: the filtered DOM equals the DGM everywhere except on annotated
    structures, and on structures only their surface (no lamp/tree spikes)."""
    geom = build_dom_mask(dom_grid, objects, dgm_grid=dgm_grid, osm=osm)
    _, learned = load_learned_mask(learned_name)
    combined = bytearray(a | b for a, b in zip(geom, learned))
    if dgm_grid is not None and osm is not None:
        h, domv = dom_grid
        _, dgmv = dgm_grid
        prot = protected_surface_mask(dom_grid, dgm_grid, osm, geom)
        spikes, _ = protected_surface_spikes(dom_grid, prot, building_mask(h))
        for i in range(len(combined)):
            if spikes[i] or (not combined[i] and not prot[i] and domv[i] - dgmv[i] >= STRUCT_DIFF):
                combined[i] = 1
    return combined


def object_radius(props):
    if props.get('highway') == 'street_lamp':
        return 2.0
    if props.get('natural') == 'tree':
        d = props.get('diameter') or props.get('width') or props.get('crown_diameter')
        try:
            return min(max(float(d) / 2.0, 2.0), 8.0)
        except (TypeError, ValueError):
            return 3.0
    return 3.0


def _mark_circle(mask, h, e, n, r):
    nc, nr, cs = h['ncols'], h['nrows'], h['cellsize']
    col0 = max(0, int((e - r - h['origin_x']) / cs - 0.5))
    col1 = min(nc - 1, int((e + r - h['origin_x']) / cs - 0.5) + 1)
    row0 = max(0, int((n - r - h['origin_y']) / cs - 0.5))
    row1 = min(nr - 1, int((n + r - h['origin_y']) / cs - 0.5) + 1)
    for row in range(row0, row1 + 1):
        nn = h['origin_y'] + (row + 0.5) * cs
        for col in range(col0, col1 + 1):
            ee = h['origin_x'] + (col + 0.5) * cs
            if math.hypot(ee - e, nn - n) <= r:
                mask[row * nc + col] = 1


def build_dom_mask(dom_grid, objects, dgm_grid=None, osm=None):
    h, vals = dom_grid
    mask = bytearray(h['ncols'] * h['nrows'])
    tree_pts = []
    for f in objects['features']:
        props = f['properties']
        r = object_radius(props)
        g = f['geometry']
        if g['type'] == 'Point':
            lon, lat = g['coordinates']
            e, n = wgs84_to_utm33(lat, lon)
            _mark_circle(mask, h, e, n, r)
            if props.get('natural') == 'tree':
                tree_pts.append((e, n))
        else:
            pts = [wgs84_to_utm33(lat, lon) for lon, lat in g['coordinates']]
            for (e0, n0), (e1, n1) in zip(pts, pts[1:]):
                steps = max(1, int(math.hypot(e1 - e0, n1 - n0)))
                for s in range(steps + 1):
                    _mark_circle(mask, h, e0 + (e1 - e0) * s / steps, n0 + (n1 - n0) * s / steps, r)
            if props.get('natural') == 'tree_row':
                tree_pts.extend(pts)
    # DOM-derived crown expansion: many mapped trees have no diameter tag (r=3 m)
    # but crowns reaching 10+ m in the DOM. Mark every elevated (DOM-DGM >=
    # CROWN_DIFF_M) cell within TREE_CROWN_MAX_M of a mapped tree, except on
    # protected surfaces (buildings, bridges, ramps) which must be preserved.
    if dgm_grid is not None and osm is not None:
        _, dgmv = dgm_grid
        prot = protected_surface_mask(dom_grid, dgm_grid, osm, mask)
        nc, nr, cs = h['ncols'], h['nrows'], h['cellsize']
        r = TREE_CROWN_MAX_M
        for e, n in tree_pts:
            col0 = max(0, int((e - r - h['origin_x']) / cs - 0.5))
            col1 = min(nc - 1, int((e + r - h['origin_x']) / cs - 0.5) + 1)
            row0 = max(0, int((n - r - h['origin_y']) / cs - 0.5))
            row1 = min(nr - 1, int((n + r - h['origin_y']) / cs - 0.5) + 1)
            for row in range(row0, row1 + 1):
                nn = h['origin_y'] + (row + 0.5) * cs
                for col in range(col0, col1 + 1):
                    ee = h['origin_x'] + (col + 0.5) * cs
                    idx = row * nc + col
                    if math.hypot(ee - e, nn - n) <= r and not prot[idx] \
                            and vals[idx] - dgmv[idx] >= CROWN_DIFF_M:
                        mask[idx] = 1
        # vegetation landuse polygons (gardens, scrub, parks, ...): mask the
        # canopy cells (elevated above DGM), keep protected surfaces untouched
        for poly in vegetation_polys():
            xs = [q[0] for q in poly]
            ys = [q[1] for q in poly]
            for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                             min(nr, int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
                nn = h['origin_y'] + (row + 0.5) * cs
                for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                                 min(nc, int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                    ee = h['origin_x'] + (col + 0.5) * cs
                    idx = row * nc + col
                    if point_in_poly(ee, nn, poly) and not prot[idx] \
                            and vals[idx] - dgmv[idx] >= CROWN_DIFF_M:
                        mask[idx] = 1
    return mask


def residential_road_mask(osm, h, line_buffer_m=3.0):
    """Cells on residential roads: inside area:highway=residential polygons or
    within line_buffer_m of highway=residential lines."""
    mask = bytearray(h['ncols'] * h['nrows'])
    for f in dedupe_areas(osm)['features']:
        p = f['properties']
        if p.get('area:highway') == 'residential':
            for ring in geojson_rings(f):
                poly = project_ring(ring)
                xs = [q[0] for q in poly]
                ys = [q[1] for q in poly]
                cs = h['cellsize']
                for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                                 min(h['nrows'], int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
                    n = h['origin_y'] + (row + 0.5) * cs
                    for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                                     min(h['ncols'], int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                        e = h['origin_x'] + (col + 0.5) * cs
                        if point_in_poly(e, n, poly):
                            mask[row * h['ncols'] + col] = 1
        elif p.get('highway') == 'residential' and f['geometry']['type'] == 'LineString':
            pts = [wgs84_to_utm33(lat, lon) for lon, lat in f['geometry']['coordinates']]
            for (e0, n0), (e1, n1) in zip(pts, pts[1:]):
                steps = max(1, int(math.hypot(e1 - e0, n1 - n0)))
                for s in range(steps + 1):
                    _mark_circle(mask, h, e0 + (e1 - e0) * s / steps, n0 + (n1 - n0) * s / steps, line_buffer_m)
    return mask


PROTECTED_AREA_DIFF_M = 1.0  # area:highway polygon whose median of masked DOM-DGM
                             # >= this is elevated (ramps/embankments); the median
                             # plus the flatness test below separates flat elevated
                             # surfaces from bumpy tree canopy in residential areas
PROTECTED_AREA_STD_M = 0.8   # ...and whose median 3x3 local DOM std is below this: real
                             # elevated surfaces are flat plateaus, tree canopy is bumpy


def local_std3(domv, nc, nr, row0=0, row1=None, col0=0, col1=None):
    """3x3 local standard deviation of the DOM grid (flat array -> flat array).
    Only the given cell range is computed (cells outside stay 0.0); the default
    range is the whole grid."""
    if row1 is None:
        row1 = nr
    if col1 is None:
        col1 = nc
    out = [0.0] * (nc * nr)
    for row in range(max(0, row0), min(nr, row1)):
        for col in range(max(0, col0), min(nc, col1)):
            vals = []
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    rr, cc = row + dr, col + dc
                    if 0 <= rr < nr and 0 <= cc < nc:
                        vals.append(domv[rr * nc + cc])
            m = sum(vals) / len(vals)
            out[row * nc + col] = (sum((v - m) ** 2 for v in vals) / len(vals)) ** 0.5
    return out


def local_median3(vals, nc, nr):
    """3x3 local median (flat array -> flat array). Uses scipy when available,
    else a numpy sliding-window median (edge-padded == mode='nearest'), else a
    pure-python fallback - so the library stays usable stdlib-only."""
    try:
        import numpy as np
        from scipy.ndimage import median_filter
        a = np.asarray(vals, dtype=np.float64).reshape(nr, nc)
        return median_filter(a, size=3, mode='nearest').reshape(-1).tolist()
    except ImportError:
        pass
    try:
        import numpy as np
        a = np.asarray(vals, dtype=np.float64).reshape(nr, nc)
        ap = np.pad(a, 1, mode='edge')
        w = np.lib.stride_tricks.sliding_window_view(ap, (3, 3))
        return np.median(w, axis=(-2, -1)).reshape(-1).tolist()
    except ImportError:
        out = [0.0] * (nc * nr)
        for row in range(nr):
            for col in range(nc):
                vs = []
                for dr in (-1, 0, 1):
                    for dc in (-1, 0, 1):
                        rr, cc = row + dr, col + dc
                        if 0 <= rr < nr and 0 <= cc < nc:
                            vs.append(vals[rr * nc + cc])
                vs.sort()
                out[row * nc + col] = vs[len(vs) // 2]
        return out


def area_elevated(dom_grid, dgm_grid, poly, obj_mask=None, inset=2.0, std=None):
    """True if the polygon is an elevated surface (ramp/embankment/deck-like):
    median of masked DOM-DGM >= PROTECTED_AREA_DIFF_M AND median local std below
    PROTECTED_AREA_STD_M (flat plateau, not tree canopy). Pass a precomputed
    std=local_std3(...) when testing many polygons."""
    h, domv = dom_grid
    _, dgmv = dgm_grid
    nc, nr, cs = h['ncols'], h['nrows'], h['cellsize']
    xs = [q[0] for q in poly]
    ys = [q[1] for q in poly]
    if std is None:
        # only cells inside the polygon are ever read from std: compute the 3x3
        # std just over the polygon's cell range (+1 margin), not the whole grid
        std = local_std3(domv, nc, nr,
                         max(0, int((min(ys) - h['origin_y']) / cs - 0.5) - 1),
                         min(nr, int((max(ys) - h['origin_y']) / cs - 0.5) + 3),
                         max(0, int((min(xs) - h['origin_x']) / cs - 0.5) - 1),
                         min(nc, int((max(xs) - h['origin_x']) / cs - 0.5) + 3))
    diffs = []
    stds = []
    for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                     min(nr, int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
        n = h['origin_y'] + (row + 0.5) * cs
        for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                         min(nc, int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
            e = h['origin_x'] + (col + 0.5) * cs
            idx = row * nc + col
            if point_in_poly(e, n, poly) and dist_to_poly_edges(e, n, poly) >= inset \
                    and (obj_mask is None or not obj_mask[idx]):
                diffs.append(domv[idx] - dgmv[idx])
                stds.append(std[idx])
    if not diffs:
        return False
    diffs.sort()
    stds.sort()
    d50 = diffs[len(diffs) // 2]
    s50 = stds[len(stds) // 2]
    return d50 >= PROTECTED_AREA_DIFF_M and s50 < PROTECTED_AREA_STD_M


def protected_surface_mask(dom_grid, dgm_grid, osm, obj_mask=None):
    """Cells on protected, annotated surfaces: man_made=bridge polygons, layer=1
    area:highway polygons, elevated area:highway polygons (median of masked
    DOM-DGM >= PROTECTED_AREA_DIFF_M), building footprints, and
    RAMP_LINE_BUFFER_M around
    ramp lines. The DOM is kept there by design (bridges/ramps/embankments
    annotate the DGM); everywhere else the filtered DOM should reproduce the
    DGM."""
    h, domv = dom_grid
    _, dgmv = dgm_grid
    nc, nr, cs = h['ncols'], h['nrows'], h['cellsize']
    mask = bytearray(nc * nr)
    std3 = local_std3(domv, nc, nr)
    # local median of DOM-DGM: ramp-line buffer circles only protect cells whose
    # SURFACE is genuinely elevated AND flat - a buffer reaching onto neighboring
    # ground (e.g. a residential road next to a ramp) must not protect those
    # cells, or parked-car spikes there are kept as "protected DOM" in the CNN
    # target/output (car clusters pass a median test but have high local std)
    med_diff = local_median3([d - g for d, g in zip(domv, dgmv)], nc, nr)

    def mark_poly(poly):
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                         min(nr, int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                             min(nc, int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                e = h['origin_x'] + (col + 0.5) * cs
                if point_in_poly(e, n, poly):
                    mask[row * nc + col] = 1

    for poly in bridge_polygons(osm):
        mark_poly(poly)
    for f in dedupe_areas(osm)['features']:
        p = f['properties']
        if 'area:highway' not in p:
            continue
        is_l1 = str(p.get('layer')) == '1'
        for ring in geojson_rings(f):
            poly = project_ring(ring)
            if is_l1 or area_elevated(dom_grid, dgm_grid, poly, obj_mask, std=std3):
                mark_poly(poly)
    for poly in building_polys():
        mark_poly(poly)

    def mark_circle(e, n, r):
        for row in range(max(0, int((n - r - h['origin_y']) / cs - 0.5)),
                         min(nr, int((n + r - h['origin_y']) / cs - 0.5) + 2)):
            nn = h['origin_y'] + (row + 0.5) * cs
            for col in range(max(0, int((e - r - h['origin_x']) / cs - 0.5)),
                             min(nc, int((e + r - h['origin_x']) / cs - 0.5) + 2)):
                ee = h['origin_x'] + (col + 0.5) * cs
                idx = row * nc + col
                if math.hypot(ee - e, nn - n) <= r and med_diff[idx] >= PROTECTED_AREA_DIFF_M \
                        and std3[idx] < PROTECTED_AREA_STD_M:
                    mask[idx] = 1

    bridges = bridge_polygons(osm)
    for f in dedupe_areas(osm)['features']:
        p = f['properties']
        if p.get('highway') and f['geometry']['type'] == 'LineString':
            pts = [wgs84_to_utm33(lat, lon) for lon, lat in f['geometry']['coordinates']]
            if line_is_ramp(pts, p, dgm_grid, dom_grid, bridges, dom_mask=obj_mask):
                for e, n in pts:
                    mark_circle(e, n, RAMP_LINE_BUFFER_M)
    return mask


def building_mask(h, cell_range=None):
    """Cell mask of building footprints (from the raw bbox OSM XML). With
    cell_range=(row0, row1, col0, col1) (exclusive bounds) only that block of
    cells is computed - enough when only cells inside one polygon are read."""
    mask = bytearray(h['ncols'] * h['nrows'])
    cs = h['cellsize']
    br0, br1, bc0, bc1 = cell_range if cell_range else (0, h['nrows'], 0, h['ncols'])
    for poly in building_polys():
        xs = [q[0] for q in poly]
        ys = [q[1] for q in poly]
        for row in range(max(br0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                         min(br1, h['nrows'], int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(max(bc0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                             min(bc1, h['ncols'], int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                e = h['origin_x'] + (col + 0.5) * cs
                if point_in_poly(e, n, poly):
                    mask[row * h['ncols'] + col] = 1
    return mask


def protected_surface_spikes(dom_grid, prot_mask, bld_mask, win=4):
    """Object spikes standing ON protected surfaces: cells on protected
    non-building areas (bridge decks, layer=1 areas, elevated road areas, ramp
    buffers) whose DOM is >= STRUCT_DIFF above the local window median of that
    protected surface (lamps/trees/masts on a deck or embankment). Returns
    (spike_mask, cleaned_vals) where cleaned_vals replaces spike cells by the
    window median. Buildings are excluded - their roofs are legitimate height."""
    h, domv = dom_grid
    nc, nr = h['ncols'], h['nrows']
    nodata = h['nodata']
    spikes = bytearray(nc * nr)
    cleaned = list(domv)
    for row in range(nr):
        for col in range(nc):
            idx = row * nc + col
            if not prot_mask[idx] or bld_mask[idx] or domv[idx] == nodata:
                continue
            vals = []
            for rr in range(max(0, row - win), min(nr, row + win + 1)):
                base = rr * nc
                for cc in range(max(0, col - win), min(nc, col + win + 1)):
                    j = base + cc
                    if prot_mask[j] and not bld_mask[j] and domv[j] != nodata:
                        vals.append(domv[j])
            if len(vals) < 5:
                continue
            vals.sort()
            med = vals[len(vals) // 2]
            if domv[idx] - med >= STRUCT_DIFF:
                spikes[idx] = 1
                cleaned[idx] = med
    return spikes, cleaned


@functools.lru_cache(maxsize=None)
def raw_way_poly(wid):
    """UTM33 ring of a way from the raw bbox OSM XML - for validation areas that
    are not part of the app's filtered OSM extract (e.g. parking lots)."""
    root = _bbox_root()
    nodes = {n.get('id'): n for n in root.findall('node')}
    for w in root.findall('way'):
        if w.get('id') != str(wid):
            continue
        coords = []
        for nd in w.findall('nd'):
            nn = nodes.get(nd.get('ref'))
            if nn is not None:
                coords.append(wgs84_to_utm33(float(nn.get('lat')), float(nn.get('lon'))))
        if coords:
            return coords
    return None


def domf_grid(dom_grid, dgm_grid, osm, obj_mask=None):
    """Filtered DOM used for elevations: the DOM on protected surfaces
    (bridges, layer=1, elevated road areas, buildings, ramp-line buffers) with
    object spikes on those surfaces (lamps/trees on a deck or embankment)
    flattened to the local surface median, the DGM everywhere else - i.e. a
    DGM annotated by the DOM for structures only."""
    h, domv = dom_grid
    _, dgmv = dgm_grid
    prot = protected_surface_mask(dom_grid, dgm_grid, osm, obj_mask)
    _, cleaned = protected_surface_spikes(dom_grid, prot, building_mask(h))
    return (h, [cleaned[i] if prot[i] else dgmv[i] for i in range(len(domv))])


def mask_at(mask, h, e, n):
    cs = h['cellsize']
    col = min(max(int((e - h['origin_x']) / cs - 0.5), 0), h['ncols'] - 1)
    row = min(max(int((n - h['origin_y']) / cs - 0.5), 0), h['nrows'] - 1)
    return mask[row * h['ncols'] + col] == 1


def sample(grid, e, n):
    h, vals = grid
    nc, nr = h['ncols'], h['nrows']
    nodata = h['nodata']
    cs = h['cellsize']
    col = (e - h['origin_x']) / cs - 0.5
    row = (n - h['origin_y']) / cs - 0.5
    col = min(max(col, 0.0), nc - 1.0 - 1e-9)
    row = min(max(row, 0.0), nr - 1.0 - 1e-9)
    c0 = int(math.floor(col))
    r0 = int(math.floor(row))
    c1 = min(c0 + 1, nc - 1)
    r1 = min(r0 + 1, nr - 1)
    fx = col - c0
    fy = row - r0
    corners = [(c0, r0), (c1, r0), (c0, r1), (c1, r1)]
    wts = [(1 - fx) * (1 - fy), fx * (1 - fy), (1 - fx) * fy, fx * fy]
    cells = [vals[r * nc + c] for c, r in corners]
    valid = [i for i, v in enumerate(cells) if v != nodata]
    if not valid:
        v = nearest_valid(grid, e, n)
        return v if v is not None else min(x for x in vals if x != nodata)
    if len(valid) < 4:
        return cells[valid[0]]
    return sum(cells[i] * wts[i] for i in range(4))


def nearest_valid(grid, e, n, max_radius=100):
    h, vals = grid
    nc, nr = h['ncols'], h['nrows']
    nodata = h['nodata']
    cs = h['cellsize']
    col = int((e - h['origin_x']) / cs - 0.5)
    row = int((n - h['origin_y']) / cs - 0.5)
    for rad in range(1, max_radius):
        best = None
        for dr in range(-rad, rad + 1):
            for dc in range(-rad, rad + 1):
                if max(abs(dr), abs(dc)) != rad:
                    continue
                c, r = col + dc, row + dr
                if 0 <= c < nc and 0 <= r < nr:
                    v = vals[r * nc + c]
                    if v != nodata:
                        d = rad
                        if best is None or d < best[0]:
                            best = (d, v)
        if best:
            return best[1]
    return None


def point_in_poly(x, y, poly):
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def dist_to_poly_edges(x, y, poly):
    best = float('inf')
    j = len(poly) - 1
    for i in range(len(poly)):
        x1, y1 = poly[j]
        x2, y2 = poly[i]
        dx, dy = x2 - x1, y2 - y1
        if dx == 0 and dy == 0:
            d = math.hypot(x - x1, y - y1)
        else:
            t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy)))
            d = math.hypot(x - (x1 + t * dx), y - (y1 + t * dy))
        best = min(best, d)
        j = i
    return best


def geojson_rings(feature):
    g = feature['geometry']
    if g['type'] == 'Polygon':
        return [g['coordinates'][0]]
    if g['type'] == 'GeometryCollection':
        rings = []
        for gg in g['geometries']:
            if gg['type'] == 'Polygon':
                rings.append(gg['coordinates'][0])
        return rings
    return []


def project_ring(ring_wgs84):
    return [wgs84_to_utm33(lat, lon) for lon, lat in ring_wgs84]


def dedupe_areas(osm):
    def is_area(f):
        p = f['properties']
        return 'area:highway' in p or p.get('man_made') == 'bridge'
    infos = []
    for f in osm['features']:
        if not is_area(f):
            continue
        rings = geojson_rings(f)
        s = {f'{lon},{lat}' for lon, lat in rings[0]} if rings else set()
        infos.append((f, s))
    keep = set()
    kept = []
    for f, s in infos:
        if f['properties'].get('man_made') == 'bridge' or len(s) < 8:
            keep.add(id(f))
            kept.append((f, s))
            continue
        dup = False
        for _, ks in kept:
            if len(ks) < 8:
                continue
            inter = len(s & ks)
            if inter >= 0.9 * min(len(s), len(ks)):
                dup = True
                break
        if dup:
            continue
        keep.add(id(f))
        kept.append((f, s))
    return {'type': 'FeatureCollection',
            'features': [f for f in osm['features'] if not is_area(f) or id(f) in keep]}


def bridge_polygons(osm):
    out = []
    for f in osm['features']:
        if f['properties'].get('man_made') == 'bridge':
            for ring in geojson_rings(f):
                out.append(project_ring(ring))
    return out


def in_bridge_mask(x, y, bridge_polys, buffer_m=BRIDGE_BUFFER):
    for poly in bridge_polys:
        if point_in_poly(x, y, poly):
            return True
        if dist_to_poly_edges(x, y, poly) <= buffer_m:
            return True
    return False


def dist_to_bridge_outline(x, y, bridge_polys):
    return min((dist_to_poly_edges(x, y, poly) for poly in bridge_polys), default=float('inf'))


def dom_window_median(dom_grid, e, n, r=2, mask=None):
    h = dom_grid[0]
    all_vals = []
    vals = []
    for dn in range(-r, r + 1):
        for de in range(-r, r + 1):
            v = sample(dom_grid, e + de, n + dn)
            all_vals.append(v)
            if mask is None or not mask_at(mask, h, e + de, n + dn):
                vals.append(v)
    if len(vals) < 5:
        vals = all_vals
    vals.sort()
    return vals[len(vals) // 2]


def area_is_ramp(poly, props, dgm_grid, dom_grid, bridge_polys, dom_mask=None):
    """Area polygon of a vehicular road that actually touches the bridge and has
    elevated (masked window-median) DOM near it - the same rule as line_is_ramp,
    so area:highway polygons of ramps/motorway links match their centerlines
    instead of falling back to the DGM."""
    cls = props.get('area:highway') or props.get('highway')
    if cls not in VEHICULAR:
        return False
    layer = props.get('layer')
    try:
        if layer is not None and float(layer) < 0:
            return False
    except (TypeError, ValueError):
        pass
    if not poly or min(dist_to_bridge_outline(e, n, bridge_polys) for e, n in poly) > TOUCH_RADIUS:
        return False
    pts = []
    closed = list(poly)
    if closed[0] != closed[-1]:
        closed.append(closed[0])
    for (e0, n0), (e1, n1) in zip(closed, closed[1:]):
        steps = max(1, int(math.hypot(e1 - e0, n1 - n0) / 5.0))
        for s in range(steps + 1):
            pts.append((e0 + (e1 - e0) * s / steps, n0 + (n1 - n0) * s / steps))
    for e, n in pts:
        if dist_to_bridge_outline(e, n, bridge_polys) > RAMP_RADIUS:
            continue
        if dom_window_median(dom_grid, e, n, mask=dom_mask) - sample(dgm_grid, e, n) >= STRUCT_DIFF:
            return True
    return False


def area_on_dom(poly, props, dgm_grid, dom_grid, bridge_polys, dom_mask=None, std=None):
    """Area polygon that is visibly elevated in the (masked) DOM - e.g. on a
    viaduct (way/1281699603) or an embankment - anywhere in the scene, not only
    near a bridge. Such areas keep their DOM elevation. EXCEPT under a bridge:
    if most of the polygon lies inside a bridge footprint, the DOM there shows
    the deck, so the area must stay on the (canyon-filled) ground instead.
    The elevation test uses area_elevated (median masked DOM-DGM >= 1 m AND flat
    plateau), with building-footprint cells excluded as well, so a building
    overlapping the road cannot lift it."""
    cls = props.get('area:highway') or props.get('highway')
    if cls not in VEHICULAR and not props.get('railway'):
        return False
    layer = props.get('layer')
    try:
        if layer is not None and float(layer) < 0:
            return False
    except (TypeError, ValueError):
        pass
    if not poly:
        return False
    under = sum(1 for e, n in poly if in_bridge_mask(e, n, bridge_polys))
    if under >= 0.5 * len(poly):
        return False
    h = dom_grid[0]
    test_mask = dom_mask
    if dom_mask is not None:
        # only cells inside poly are ever read from the mask: rasterize the
        # building footprints just over the polygon's cell range
        col0, col1, row0, row1 = _cell_range(h, poly)
        bmask = building_mask(h, (row0, row1 + 1, col0, col1 + 1))
        test_mask = bytearray(a | b for a, b in zip(dom_mask, bmask))
    return area_elevated(dom_grid, dgm_grid, poly, test_mask, std=std)


def on_structure(e, n, props, dgm, bridge_polys, kind='line', line_ramp=False, area_ramp=False):
    if props.get('man_made') == 'bridge' or props.get('bridge') == 'yes':
        return True
    if in_bridge_mask(e, n, bridge_polys) and str(props.get('layer')) == '1':
        return True
    layer = props.get('layer')
    try:
        if layer is not None and float(layer) < 0:
            return False
    except (TypeError, ValueError):
        pass
    if kind == 'area':
        return area_ramp
    if not line_ramp:
        return False
    cls = props.get('highway') or props.get('area:highway')
    if cls in VEHICULAR and dist_to_bridge_outline(e, n, bridge_polys) <= RAMP_RADIUS:
        return True
    return False


def line_is_ramp(pts, props, dgm_grid, dom_grid, bridge_polys, dom_mask=None):
    cls = props.get('highway') or props.get('area:highway')
    if cls not in VEHICULAR:
        return False
    layer = props.get('layer')
    try:
        if layer is not None and float(layer) < 0:
            return False
    except (TypeError, ValueError):
        pass
    if not pts or min(dist_to_bridge_outline(e, n, bridge_polys) for e, n in pts) > TOUCH_RADIUS:
        return False
    for e, n in pts:
        if dist_to_bridge_outline(e, n, bridge_polys) > RAMP_RADIUS:
            continue
        if dom_window_median(dom_grid, e, n, mask=dom_mask) - sample(dgm_grid, e, n) >= STRUCT_DIFF:
            return True
    return False


def area_inset_dom_median(dom_grid, poly, inset_m=BRIDGE_BUFFER, mask=None):
    h, vals = dom_grid
    nc = h['ncols']
    cs = h['cellsize']
    col0, col1, row0, row1 = _cell_range(h, poly)
    inside = []
    inside_all = []
    for row in range(row0, row1 + 1):
        n = h['origin_y'] + (row + 0.5) * cs
        for col in range(col0, col1 + 1):
            e = h['origin_x'] + (col + 0.5) * cs
            if point_in_poly(e, n, poly) and dist_to_poly_edges(e, n, poly) >= inset_m:
                v = vals[row * nc + col]
                if v != h['nodata']:
                    inside_all.append(v)
                    if mask is None or not mask_at(mask, h, e, n):
                        inside.append(v)
    if not inside:
        inside = inside_all
    if not inside:
        return None
    inside.sort()
    return inside[len(inside) // 2]


def _cell_range(h, poly):
    cs = h['cellsize']
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    col0 = max(0, int((min(xs) - h['origin_x']) / cs - 0.5))
    col1 = min(h['ncols'] - 1, int((max(xs) - h['origin_x']) / cs - 0.5) + 1)
    row0 = max(0, int((min(ys) - h['origin_y']) / cs - 0.5))
    row1 = min(h['nrows'] - 1, int((max(ys) - h['origin_y']) / cs - 0.5) + 1)
    return col0, col1, row0, row1


def deck_medians(dom_grid, bridge_polys, inset_m=BRIDGE_BUFFER, mask=None):
    h = dom_grid[0]
    nc = h['ncols']
    cs = h['cellsize']
    medians = []
    for poly in bridge_polys:
        col0, col1, row0, row1 = _cell_range(h, poly)
        vals = []
        vals_all = []
        for row in range(row0, row1 + 1):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(col0, col1 + 1):
                e = h['origin_x'] + (col + 0.5) * cs
                if point_in_poly(e, n, poly) and dist_to_poly_edges(e, n, poly) >= inset_m:
                    v = dom_grid[1][row * nc + col]
                    if v != h['nodata']:
                        vals_all.append(v)
                        if mask is None or not mask_at(mask, h, e, n):
                            vals.append(v)
        if not vals:
            vals = vals_all
        if vals:
            vals.sort()
            medians.append(vals[len(vals) // 2])
        else:
            medians.append(None)
    return medians


def polygon_centroid(poly):
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return sum(xs) / len(xs), sum(ys) / len(ys)


def inset_sample_point(e, n, poly, margin=POLY_SAMPLE_MARGIN):
    cx, cy = polygon_centroid(poly)
    dx, dy = cx - e, cy - n
    length = math.hypot(dx, dy)
    if length == 0:
        return e, n
    m = margin
    for _ in range(6):
        sx, sy = e + dx / length * m, n + dy / length * m
        if point_in_poly(sx, sy, poly):
            return sx, sy
        m /= 2
    return e, n


def deck_at(e, n, bridge_polys, deck_med):
    for i, poly in enumerate(bridge_polys):
        if point_in_poly(e, n, poly):
            return deck_med[i]
    return None


def deck_at_buffered(e, n, bridge_polys, deck_med, buffer_m=BRIDGE_BUFFER):
    """Deck median of the bridge polygon containing the point, else of the
    nearest polygon within buffer_m (abutment vertices in the buffer zone)."""
    best_d = None
    best = None
    for i, poly in enumerate(bridge_polys):
        if point_in_poly(e, n, poly):
            return deck_med[i]
        d = dist_to_poly_edges(e, n, poly)
        if d <= buffer_m and (best_d is None or d < best_d):
            best_d = d
            best = deck_med[i]
    return best


def _neg_layer(props):
    layer = props.get('layer')
    try:
        return layer is not None and float(layer) < 0
    except (TypeError, ValueError):
        return False


def assign_height(dgm_grid, dom_grid, e, n, props, bridge_polys, deck_med, buffer_m=BRIDGE_BUFFER,
                  poly=None, kind='line', area_dom_med=None, dom_mask=None, line_ramp=False,
                  domf_grid=None, area_ramp=False, cache=None, dgm_canyon_grid=None):
    """Height for one vertex. If cache (a dict) is passed, results are keyed by
    the true vertex position + structure class, so OSM nodes shared by adjacent
    objects get identical heights and the rendering has no gaps/cracks at shared
    vertices (area polygons sample at an inset point, which would otherwise give
    different heights on the two sides of a shared edge). dgm_canyon_grid: the
    DGM with the bridge-occluded hole Laplace-filled; used as the authoritative
    ground under the bridge footprint (the raw DGM is not robust there)."""
    se, sn = (e, n)
    if poly is not None:
        se, sn = inset_sample_point(e, n, poly)
    dgm = sample(dgm_grid, se, sn)
    dom = sample(dom_grid, se, sn)
    props = props or {}
    bridge_tag = props.get('man_made') == 'bridge' or props.get('bridge') == 'yes'
    l1 = (not bridge_tag) and in_bridge_mask(e, n, bridge_polys, buffer_m) and str(props.get('layer')) == '1'
    dom_med = None
    if kind == 'line' and not bridge_tag and line_ramp:
        cls = props.get('highway') or props.get('area:highway')
        if cls in VEHICULAR and dist_to_bridge_outline(e, n, bridge_polys) <= RAMP_RADIUS:
            dom_med = dom_window_median(dom_grid, se, sn, mask=dom_mask)
    on = on_structure(e, n, props, dgm, bridge_polys, kind=kind, line_ramp=line_ramp,
                      area_ramp=area_ramp)
    # elevated areas keep their DOM elevation EXCEPT under a bridge: a vertex
    # inside the bridge footprint (not the bridge/layer=1 itself) stays on the
    # canyon-filled ground - the DOM there is the deck
    if kind == 'area' and on and not bridge_tag and not l1 \
            and in_bridge_mask(e, n, bridge_polys, buffer_m):
        on = False
    if cache is not None:
        key = (round(e, 6), round(n, 6), on)
        if key in cache:
            return cache[key]
    if not on:
        # default elevation: the filtered DOM (objects masked back to DGM); under
        # the bridge footprint and for negative layers the DGM stays authoritative
        # (the canyon-filled DGM there, if given - raw DGM is not robust under
        # bridges). Exception: an abutment/rim vertex whose own ground is at deck
        # level (DGM within STRUCT_DIFF of the containing/nearest bridge's deck
        # median) is not in the cut - it keeps the DOM-filtered elevation, so e.g.
        # the ground-level segments adjacent to a bridge-tagged rail segment do
        # not drop to the cut floor at their shared abutment nodes
        if in_bridge_mask(e, n, bridge_polys, buffer_m):
            deck = deck_at_buffered(e, n, bridge_polys, deck_med, buffer_m)
            if deck is not None and dgm >= deck - STRUCT_DIFF \
                    and domf_grid is not None and not _neg_layer(props):
                height = max(sample(domf_grid, se, sn), dgm)
            else:
                height = sample(dgm_canyon_grid, se, sn) if dgm_canyon_grid is not None else dgm
        elif domf_grid is not None and not _neg_layer(props):
            height = max(sample(domf_grid, se, sn), dgm)
        else:
            height = dgm
        result = {'height': height, 'dgm': dgm, 'dom': dom, 'on_bridge': False}
    else:
        med = max((m for m in deck_med if m is not None), default=None)
        if dom_med is not None and not bridge_tag and not l1:
            top = dom_med
        elif kind == 'area' and area_dom_med is not None:
            top = area_dom_med
        elif bridge_tag or l1:
            top = deck_at(e, n, bridge_polys, deck_med)
            if top is None:
                top = dom_window_median(dom_grid, se, sn, mask=dom_mask)
        else:
            top = dom_window_median(dom_grid, se, sn, mask=dom_mask)
        if med is not None:
            top = min(max(top, dgm), med + DECK_CLAMP)
        else:
            top = max(top, dgm)
        result = {'height': top, 'dgm': dgm, 'dom': dom, 'on_bridge': True}
    if cache is not None:
        cache[key] = result
    return result
