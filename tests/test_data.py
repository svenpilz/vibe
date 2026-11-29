import json
import os
import struct
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'tools'))
from utm import wgs84_to_utm33

DATA = os.path.join(REPO, 'data')
RAW = os.path.join(DATA, 'raw')

BRIDGE_LAT, BRIDGE_LON = 52.467178, 13.337387


def load_json(name):
    with open(os.path.join(DATA, name), encoding='utf-8') as f:
        return json.load(f)


def load_grid(name):
    header = load_json(f'{name}.json')
    with open(os.path.join(DATA, f'{name}.bin'), 'rb') as f:
        raw = f.read()
    n = header['ncols'] * header['nrows']
    assert len(raw) == n * 4, f'{name}: bin size {len(raw)} != {n * 4}'
    return header, struct.unpack(f'<{n}f', raw)


class TestBuildingsData(unittest.TestCase):
    """Building polygons for the ground-layer cutouts and extruded buildings;
    roof heights come from the DOM elevation data on the footprint."""

    @classmethod
    def setUpClass(cls):
        cls.bld = load_json('osm_buildings_friedenauer_bruecke.geojson')
        cls.dom_h, cls.dom = load_grid('dom_friedenauer_bruecke')
        cls.dgm_h, cls.dgm = load_grid('dgm_friedenauer_bruecke')

    def test_buildings_geojson(self):
        self.assertEqual(self.bld['type'], 'FeatureCollection')
        self.assertGreaterEqual(len(self.bld['features']), 600)
        for f in self.bld['features'][:50]:
            self.assertEqual(f['geometry']['type'], 'Polygon')
            self.assertTrue('building' in f['properties'] or 'building_part' in f['properties'])

    def test_building_parts_linked_to_parents(self):
        feats = self.bld['features']
        ids = {f['properties'].get('osm_id') for f in feats}
        parts = [f for f in feats if 'building_part' in f['properties']]
        parents = [f for f in feats if f['properties'].get('has_parts')]
        self.assertGreaterEqual(len(parts), 100, 'building:part ways must be extracted')
        self.assertGreaterEqual(len(parents), 50, 'parents with parts must be marked')
        linked = [f for f in parts if 'parent' in f['properties']]
        self.assertGreaterEqual(len(linked) / len(parts), 0.8,
                                'most parts must be spatially linked to their parent building')
        for f in linked:
            self.assertIn(f['properties']['parent'], ids,
                          'part parent osm_id must resolve to a building in the collection')

    def test_building_heights_from_elevation_data(self):
        import heightfield as hf
        osm = hf.dedupe_areas(hf.load_osm())
        mask = hf.combined_dom_mask((self.dom_h, self.dom), hf.load_objects(),
                                     (self.dgm_h, self.dgm), osm)
        h = self.dom_h
        nc, nr, cs = h['ncols'], h['nrows'], h['cellsize']
        in_grid = []
        for f in self.bld['features']:
            poly = [wgs84_to_utm33(lat, lon) for lon, lat in f['geometry']['coordinates'][0]]
            cx = sum(p[0] for p in poly) / len(poly)
            cy = sum(p[1] for p in poly) / len(poly)
            if h['origin_x'] <= cx < h['origin_x'] + nc * cs and h['origin_y'] <= cy < h['origin_y'] + nr * cs:
                in_grid.append(poly)
        self.assertGreater(len(in_grid), 200, 'need many buildings inside the raster window')
        tall = 0
        lv_ok = 0
        lv_n = 0
        for f in self.bld['features']:
            poly = [wgs84_to_utm33(lat, lon) for lon, lat in f['geometry']['coordinates'][0]]
            cx = sum(p[0] for p in poly) / len(poly)
            cy = sum(p[1] for p in poly) / len(poly)
            if not (h['origin_x'] <= cx < h['origin_x'] + nc * cs and h['origin_y'] <= cy < h['origin_y'] + nr * cs):
                continue
            roof = hf.area_inset_dom_median((self.dom_h, self.dom), poly, mask=mask)
            base = hf.sample((self.dgm_h, self.dgm), cx, cy)
            if roof is None:
                continue
            dh = roof - base
            if dh >= 3.0:
                tall += 1
            lv = f['properties'].get('building:levels')
            if lv is not None:
                try:
                    lv = float(lv)
                except ValueError:
                    continue
                lv_n += 1
                # OSM levels are a rough validation only (levels x 3 m misses
                # roof/attic; DOM is the measured height): allow generous slack
                if 0 <= dh - lv * 3.0 <= 8.0:
                    lv_ok += 1
        self.assertGreaterEqual(tall / len(in_grid), 0.8,
                                'most buildings must get a real roof height (DOM-DGM >= 3 m) from the elevation data')
        self.assertGreater(lv_n, 100, 'need many buildings with building:levels for validation')
        self.assertGreaterEqual(lv_ok / lv_n, 0.8,
                                'elevation-derived building heights must be plausible vs OSM building:levels (dh in [levels*3, levels*3+8])')


class TestCanyonGround(unittest.TestCase):
    """DGM with the bridge area masked and the hole interpolated ORTHOGONAL to
    the bridge axis (per-bin cross-normal linear interp + in-hole diffusion):
    tools/harmonize_ground.py -> data/dgm_canyon_friedenauer_bruecke.*"""

    @classmethod
    def setUpClass(cls):
        cls.h, cls.u = load_grid('dgm_canyon_friedenauer_bruecke')
        cls.raw_h, cls.raw = load_grid('dgm_friedenauer_bruecke')

    def test_header_matches_dgm(self):
        for k in ('ncols', 'nrows', 'cellsize', 'origin_x', 'origin_y', 'nodata', 'crs'):
            self.assertEqual(self.h[k], self.raw_h[k], f'canyon grid header mismatch on {k}')
        self.assertGreater(self.h['hole_cells'], 1000)
        self.assertLess(self.h['p99_adjacent_jump_inside_hole_m'], 0.75,
                        'canyon-centerline fill must be smooth inside the hole (no dunes)')

    def test_hole_filled_and_smooth(self):
        import heightfield as hf
        osm = hf.dedupe_areas(hf.load_osm())
        bridges = hf.bridge_polygons(osm)
        h = self.h
        nc, nr, cs = h['ncols'], h['nrows'], h['cellsize']
        hole = 0
        jumps = []
        for row in range(nr):
            for col in range(nc):
                e = h['origin_x'] + (col + 0.5) * cs
                n = h['origin_y'] + (row + 0.5) * cs
                if not any(hf.point_in_poly(e, n, p) for p in bridges):
                    continue
                i = row * nc + col
                self.assertNotEqual(self.u[i], h['nodata'], 'hole cell must be filled (no nodata)')
                hole += 1
                for dr, dc in ((1, 0), (0, 1)):
                    rr, cc = row + dr, col + dc
                    if 0 <= rr < nr and 0 <= cc < nc:
                        ee = h['origin_x'] + (cc + 0.5) * cs
                        nn = h['origin_y'] + (rr + 0.5) * cs
                        if any(hf.point_in_poly(ee, nn, p) for p in bridges):
                            # smoothness INSIDE the filled hole only (the raw DGM
                            # just outside the boundary carries the artifact edge)
                            jumps.append(abs(self.u[i] - self.u[rr * nc + cc]))
        self.assertGreater(hole, 1000, 'bridge hole must cover many cells')
        jumps.sort()
        p99 = jumps[int(0.99 * (len(jumps) - 1))]
        self.assertLess(p99, 0.75, 'filled ground must be smooth (no dunes) under the bridge')
        self.assertLess(jumps[-1], 2.0, 'no large jump even next to the rough boundary')

    def test_no_trench_under_bridge(self):
        # orthogonal-interp fill: the ground under the bridge polygon must be
        # continuous with the surrounding ground, NOT cut down to distant low
        # ground (canal ~1.3 km away)
        import heightfield as hf
        osm = hf.dedupe_areas(hf.load_osm())
        f = [x for x in osm['features'] if x['properties'].get('osm_id') == 396510718][0]
        poly = hf.project_ring(hf.geojson_rings(f)[0])
        h = self.h
        nc, nr, cs = h['ncols'], h['nrows'], h['cellsize']
        # the masked hole for THIS bridge = polygon + BRIDGE_BUFFER (same mask as
        # tools/harmonize_ground.py); the rim = unchanged cells just outside it
        def in_mask(e, n):
            return hf.point_in_poly(e, n, poly) or hf.dist_to_poly_edges(e, n, poly) <= hf.BRIDGE_BUFFER
        inside, rim = [], []
        for row in range(nr):
            for col in range(nc):
                e = h['origin_x'] + (col + 0.5) * cs
                n = h['origin_y'] + (row + 0.5) * cs
                if in_mask(e, n):
                    inside.append(self.u[row * nc + col])
                elif abs(self.u[row * nc + col] - self.raw[row * nc + col]) < 1e-6:
                    for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        rr, cc = row + dr, col + dc
                        if 0 <= rr < nr and 0 <= cc < nc:
                            ee = h['origin_x'] + (cc + 0.5) * cs
                            nn = h['origin_y'] + (rr + 0.5) * cs
                            if in_mask(ee, nn):
                                rim.append(self.raw[row * nc + col])
                                break
        self.assertGreater(len(inside), 1000)
        self.assertGreater(len(rim), 100)
        import statistics
        self.assertLess(abs(statistics.mean(inside) - statistics.mean(rim)), 3.0,
                        'filled ground under the bridge must match the rim level (no trench)')

    def test_under_bridge_uses_canyon(self):
        import heightfield as hf
        h, u = self.h, self.u
        raw_h, raw = self.raw_h, self.raw
        osm = hf.dedupe_areas(hf.load_osm())
        bridges = hf.bridge_polygons(osm)
        deck_med = hf.deck_medians(hf.load_grid('dom_friedenauer_bruecke'), bridges)
        be, bn = hf.BRIDGE_E, hf.BRIDGE_N
        a = hf.assign_height((raw_h, raw), hf.load_grid('dom_friedenauer_bruecke'), be, bn, {},
                             bridges, deck_med, dgm_canyon_grid=(h, u))
        self.assertFalse(a['on_bridge'])
        self.assertAlmostEqual(a['height'], hf.sample((h, u), be, bn), places=3,
                               msg='under the bridge the canyon-filled DGM is authoritative')


class TestRegionGrids(unittest.TestCase):
    """DGM/DOM for the whole OSM data region: tools/fetch_height_region.py ->
    data/{dgm,dom}_osm_region.{bin,json}."""

    @classmethod
    def setUpClass(cls):
        cls.dgm_h, cls.dgm = load_grid('dgm_osm_region')
        cls.dom_h, cls.dom = load_grid('dom_osm_region')

    def test_region_covers_osm_bbox(self):
        from utm import wgs84_to_utm33
        from fetch_osm import BBOX
        minlon, minlat, maxlon, maxlat = BBOX
        pts = [wgs84_to_utm33(lat, lon) for lon in (minlon, maxlon) for lat in (minlat, maxlat)]
        for h in (self.dgm_h, self.dom_h):
            self.assertEqual(h['cellsize'], 1.0)
            self.assertIn('25833', h['crs'])
            self.assertLessEqual(h['origin_x'], min(p[0] for p in pts))
            self.assertLessEqual(h['origin_y'], min(p[1] for p in pts))
            self.assertGreaterEqual(h['origin_x'] + h['ncols'], max(p[0] for p in pts))
            self.assertGreaterEqual(h['origin_y'] + h['nrows'], max(p[1] for p in pts))
            # bigger than the 600x600 bridge window
            self.assertGreater(h['ncols'] * h['nrows'], 600 * 600)

    def test_region_fully_covered_and_plausible(self):
        for name, h, vals in (('dgm', self.dgm_h, self.dgm), ('dom', self.dom_h, self.dom)):
            nodata = sum(1 for v in vals if v == h['nodata'])
            self.assertEqual(nodata, 0, f'{name} region must be fully covered')
            good = [v for v in vals if v != h['nodata']]
            self.assertTrue(all(20 < v < 120 for v in good), f'{name} region heights plausible (Teltowkanal bed is ~25 m)')

    def test_region_contains_bridge_window(self):
        bh, _ = load_grid('dgm_friedenauer_bruecke')
        for h in (self.dgm_h, self.dom_h):
            self.assertLessEqual(h['origin_x'], bh['origin_x'])
            self.assertLessEqual(h['origin_y'], bh['origin_y'])
            self.assertGreaterEqual(h['origin_x'] + h['ncols'], bh['origin_x'] + bh['ncols'])
            self.assertGreaterEqual(h['origin_y'] + h['nrows'], bh['origin_y'] + bh['nrows'])

    def test_region_covers_schoeneberg_and_innsbrucker_platz(self):
        from utm import wgs84_to_utm33
        spots = {'S Schoeneberg': (13.3506, 52.4785), 'Innsbrucker Platz': (13.3784, 52.4764)}
        for name, (lon, lat) in spots.items():
            e, n = wgs84_to_utm33(lat, lon)
            for h in (self.dgm_h, self.dom_h):
                self.assertTrue(h['origin_x'] <= e < h['origin_x'] + h['ncols'] * h['cellsize']
                                and h['origin_y'] <= n < h['origin_y'] + h['nrows'] * h['cellsize'],
                                f'{name} must be inside the {name} region grid extent')

    def test_region_under_bridge_orthogonal_interp(self):
        # the bridge area is masked in the elevation field and the hole is
        # interpolated ORTHOGONAL to the bridge axis: the filled ground under the
        # bridge must be continuous with the rim (no trench, no dunes) and must
        # NOT copy the broken raw DGM under the polygon
        import heightfield as hf
        _, u = load_grid('dgm_canyon_osm_region')
        _, g = load_grid('dgm_osm_region')
        osm = hf.dedupe_areas(hf.load_osm())
        f = next(x for x in osm['features'] if x['properties'].get('osm_id') == 396510718)
        poly = hf.project_ring(hf.geojson_rings(f)[0])
        h = self.dgm_h
        nc, nr, cs = h['ncols'], h['nrows'], h['cellsize']
        # the masked hole for THIS bridge = polygon + BRIDGE_BUFFER (same mask as
        # tools/harmonize_ground.py); the rim = unchanged cells just outside it.
        # Precompute the mask over the polygon's bbox (padded past the buffer) -
        # testing every one of the 7.2M region cells against the polygon directly
        # makes this test take many minutes
        xs = [p[0] for p in poly]
        ys = [p[1] for p in poly]
        pad = int(hf.BRIDGE_BUFFER / cs) + 2
        c0 = max(0, int((min(xs) - h['origin_x']) / cs - 0.5) - pad)
        c1 = min(nc - 1, int((max(xs) - h['origin_x']) / cs - 0.5) + pad + 1)
        r0 = max(0, int((min(ys) - h['origin_y']) / cs - 0.5) - pad)
        r1 = min(nr - 1, int((max(ys) - h['origin_y']) / cs - 0.5) + pad + 1)
        bmask = bytearray(nc * nr)
        for row in range(r0, r1 + 1):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(c0, c1 + 1):
                e = h['origin_x'] + (col + 0.5) * cs
                if hf.point_in_poly(e, n, poly) or hf.dist_to_poly_edges(e, n, poly) <= hf.BRIDGE_BUFFER:
                    bmask[row * nc + col] = 1

        def in_mask(e, n):
            col = int((e - h['origin_x']) / cs - 0.5)
            row = int((n - h['origin_y']) / cs - 0.5)
            if not (0 <= col < nc and 0 <= row < nr):
                return False
            return bmask[row * nc + col] == 1
        hole = set(i for i in range(len(u)) if g[i] != u[i])
        inside, rim = [], []
        for row in range(nr):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(nc):
                e = h['origin_x'] + (col + 0.5) * cs
                i = row * nc + col
                if in_mask(e, n):
                    inside.append((i, u[i], g[i]))
                elif i not in hole:
                    for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        rr, cc = row + dr, col + dc
                        if 0 <= rr < nr and 0 <= cc < nc and in_mask(h['origin_x'] + (cc + 0.5) * cs,
                                                                     h['origin_y'] + (rr + 0.5) * cs):
                            rim.append(g[i])
                            break
        self.assertGreater(len(inside), 1000)
        self.assertGreater(len(rim), 100)
        import statistics
        fill_mean = statistics.mean(v for _, v, _ in inside)
        rim_mean = statistics.mean(rim)
        self.assertLess(abs(fill_mean - rim_mean), 3.0,
                        'filled ground under the bridge must match the rim level (orthogonal interpolation, no trench)')
        # boundary continuity: hole cells adjacent to the rim must be close to it
        jumps = []
        for row in range(nr):
            for col in range(nc):
                e = h['origin_x'] + (col + 0.5) * cs
                n = h['origin_y'] + (row + 0.5) * cs
                i = row * nc + col
                if not in_mask(e, n):
                    continue
                for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    rr, cc = row + dr, col + dc
                    if 0 <= rr < nr and 0 <= cc < nc:
                        ee = h['origin_x'] + (cc + 0.5) * cs
                        nn = h['origin_y'] + (rr + 0.5) * cs
                        if not in_mask(ee, nn) and g[rr * nc + cc] == u[rr * nc + cc]:
                            jumps.append(abs(u[i] - g[rr * nc + cc]))
        jumps.sort()
        self.assertGreater(len(jumps), 100)
        # the polygon edge can cross real terrain gradients (at the cutting edge
        # the raw rim cells around a single hole cell span ~5 m diagonally), so a
        # perfect boundary match is impossible there; where the terrain is smooth
        # the fill must be seam-free (median jump small), and no seam beyond the
        # terrain's own gradient may be introduced (p99 bounded)
        self.assertLess(jumps[len(jumps) // 2], 0.5,
                        'orthogonal interpolation must be continuous with the rim at the hole boundary')
        self.assertLess(jumps[int(0.99 * (len(jumps) - 1))], 3.0,
                        'no boundary seam beyond the raw terrain gradient at the polygon edge')

    def test_viewer_uses_region_grids(self):
        with open(os.path.join(REPO, 'src', 'main.js'), encoding='utf-8') as f:
            main_js = f.read()
        for name in ('dgm_osm_region', 'dom_osm_region', 'dgm_canyon_osm_region'):
            self.assertIn(f'data/{name}', main_js, f'viewer must load the region grid {name}')
        # the whole scene must run on the region-wide filtered DOM (masks + CNN),
        # not on the raw DGM outside the 600x600 window
        for name in ('protected_mask_osm_region', 'vegetation_mask_osm_region',
                     'dom_object_mask_osm_region',
                     'dom_cnn_height_osm_region', 'dom_train_target_osm_region'):
            self.assertIn(f'data/{name}', main_js, f'viewer must load the region-wide pipeline output {name}')
        self.assertNotIn('stamp(', main_js, 'viewer must not stamp window grids into the region any more')
        hh, hv = load_grid('dgm_canyon_osm_region')
        self.assertEqual((hh['ncols'], hh['nrows']), (self.dgm_h['ncols'], self.dgm_h['nrows']))
        self.assertGreater(hh['hole_cells'], 1000)
        self.assertLess(hh['p99_adjacent_jump_inside_hole_m'], 1.0,
                        'region canyon fill must be smooth inside the hole (33 bridges, more diverse cuts than the window)')

    def test_bridge_polys_built_before_ground_overwrite(self):
        # regression: bridgePolys must be assigned BEFORE the domfGround loop that
        # overwrites bridge-footprint cells with the canyon DGM - otherwise the
        # loop iterates an empty array and the ground layer fills up to the deck
        # under bridges (as if the bridge did not mask the area)
        with open(os.path.join(REPO, 'src', 'main.js'), encoding='utf-8') as f:
            main_js = f.read()
        i_assign = main_js.find('bridgePolys = buildBridgePolys(osm)')
        i_loop = main_js.find('for (const poly of bridgePolys)')
        self.assertGreaterEqual(i_assign, 0, 'viewer must build bridgePolys from the OSM data')
        self.assertGreaterEqual(i_loop, 0, 'viewer must overwrite bridge-footprint cells in the ground grid')
        self.assertLess(i_assign, i_loop,
                        'bridgePolys must be built before the domfGround canyon-overwrite loop, '
                        'else the ground layer fills the area under bridges up to the deck')


class TestRegionPipeline(unittest.TestCase):
    """Region-wide mask/CNN outputs (tools run with the 'region' arg):
    protected/vegetation/learned masks + CNN height + training target,
    all covering the full OSM region grid - the viewer renders from these."""

    @classmethod
    def setUpClass(cls):
        cls.dom_h = load_json('dom_osm_region.json')
        cls.names = ('protected_mask_osm_region', 'vegetation_mask_osm_region',
                     'dom_object_mask_osm_region')

    def test_region_masks_cover_region(self):
        n = self.dom_h['ncols'] * self.dom_h['nrows']
        for name in self.names:
            h = load_json(f'{name}.json')
            with open(os.path.join(DATA, f'{name}.bin'), 'rb') as f:
                raw = f.read()
            self.assertEqual(len(raw), n, f'{name}: bin size mismatch')
            self.assertEqual((h['ncols'], h['nrows'], h['origin_x'], h['origin_y']),
                             (self.dom_h['ncols'], self.dom_h['nrows'],
                              self.dom_h['origin_x'], self.dom_h['origin_y']),
                             f'{name} must align with the region grid')
            cells = sum(raw)
            self.assertGreater(cells, 1000, f'{name} suspiciously small')

    def test_region_cnn_and_target_grids(self):
        for name in ('dom_cnn_height_osm_region', 'dom_train_target_osm_region'):
            h, vals = load_grid(name)
            self.assertEqual((h['ncols'], h['nrows'], h['origin_x'], h['origin_y']),
                             (self.dom_h['ncols'], self.dom_h['nrows'],
                              self.dom_h['origin_x'], self.dom_h['origin_y']),
                             f'{name} must align with the region grid')
            good = [v for v in vals if v != h['nodata']]
            self.assertEqual(len(good), len(vals), f'{name} region must be fully covered')
            self.assertTrue(all(20 < v < 120 for v in good), f'{name} region heights plausible')

    def test_region_cnn_is_filtered_not_raw_dom(self):
        # off protected surfaces the CNN grid must sit close to the DGM
        # (filtered DOM ~ DGM on ground), i.e. it must NOT equal the raw DOM
        # on the many tree/lamp cells
        _, dom = load_grid('dom_osm_region')
        _, dgm = load_grid('dgm_osm_region')
        _, cnn = load_grid('dom_cnn_height_osm_region')
        with open(os.path.join(DATA, 'protected_mask_osm_region.bin'), 'rb') as f:
            prot = f.read()
        n = self.dom_h['ncols'] * self.dom_h['nrows']
        off = [i for i in range(0, n, 97) if not prot[i] and dom[i] - dgm[i] >= 2.0]
        self.assertGreater(len(off), 1000, 'need many object cells off protected surfaces')
        close = sum(1 for i in off if abs(cnn[i] - dgm[i]) <= 1.0)
        self.assertGreaterEqual(close / len(off), 0.9,
                                'off protected surfaces the CNN filtered DOM must fall back near the DGM on object cells')


class TestElevatedAreasDom(unittest.TestCase):
    """Elevated areas keep their DOM elevation ANYWHERE in the scene - viaducts
    not tagged as bridges (e.g. way/1281699603, median DOM-DGM ~6.4 m), ramps,
    embankments - EXCEPT under a bridge, where the canyon-filled ground stays
    authoritative (the DOM there shows the deck). heightfield.area_on_dom +
    the per-vertex under-bridge override in assign_height."""

    @classmethod
    def setUpClass(cls):
        import heightfield as hf
        cls.hf = hf
        cls.dom_h, cls.dom = load_grid('dom_osm_region')
        cls.dgm_h, cls.dgm = load_grid('dgm_osm_region')
        cls.canyon_h, cls.canyon = load_grid('dgm_canyon_osm_region')
        cls.cnn_h, cls.cnn = load_grid('dom_cnn_height_osm_region')
        cls.osm = hf.dedupe_areas(hf.load_osm())
        cls.bridges = hf.bridge_polygons(cls.osm)
        cls.geom = hf.build_dom_mask((cls.dom_h, cls.dom), hf.load_objects())
        cls.deck_med = hf.deck_medians((cls.dom_h, cls.dom), cls.bridges, mask=cls.geom)

    def area_feature(self, wid):
        f = next(f for f in self.osm['features'] if f['properties'].get('osm_id') == wid)
        return f, self.hf.project_ring(self.hf.geojson_rings(f)[0])

    def test_viaduct_area_keeps_dom_elevation(self):
        hf = self.hf
        f, poly = self.area_feature(1281699603)  # area:highway=motorway on a viaduct
        props = f['properties']
        self.assertTrue(hf.area_on_dom(poly, props, (self.dgm_h, self.dgm), (self.dom_h, self.dom),
                                      self.bridges, dom_mask=self.geom),
                        'way/1281699603 is visibly elevated in the DOM (viaduct) and must keep the DOM elevation')
        amed = hf.area_inset_dom_median((self.dom_h, self.dom), poly, mask=self.geom)
        self.assertIsNotNone(amed)
        lifts, under = [], 0
        for e, n in poly:
            a = hf.assign_height((self.dgm_h, self.dgm), (self.dom_h, self.dom), e, n, props,
                                 self.bridges, self.deck_med, poly=poly, kind='area',
                                 area_dom_med=amed, dom_mask=self.geom, area_ramp=True,
                                 dgm_canyon_grid=(self.canyon_h, self.canyon))
            if hf.in_bridge_mask(e, n, self.bridges):
                under += 1
                self.assertFalse(a['on_bridge'], 'area vertex under a bridge must NOT be lifted to the deck')
                se, sn = hf.inset_sample_point(e, n, poly)
                self.assertAlmostEqual(a['height'], hf.sample((self.canyon_h, self.canyon), se, sn), places=3,
                                       msg='under-bridge area vertex must sit on the canyon-filled ground')
            else:
                self.assertTrue(a['on_bridge'])
                lifts.append(a['height'] - a['dgm'])
        lifts.sort()
        self.assertGreaterEqual(lifts[len(lifts) // 2], 1.0,
                                'viaduct area must render elevated (inset-median DOM), not flat at the DGM')

    def test_area_mostly_under_bridge_not_lifted(self):
        hf = self.hf
        # way/1193227889: primary road area fully inside a bridge footprint
        f, poly = self.area_feature(1193227889)
        props = f['properties']
        self.assertFalse(hf.area_on_dom(poly, props, (self.dgm_h, self.dgm), (self.dom_h, self.dom),
                                       self.bridges, dom_mask=self.geom),
                         'area mostly under a bridge must not keep the (deck) DOM elevation')
        e, n = poly[len(poly) // 2]
        a = hf.assign_height((self.dgm_h, self.dgm), (self.dom_h, self.dom), e, n, props,
                             self.bridges, self.deck_med, poly=poly, kind='area',
                             dom_mask=self.geom, area_ramp=True,
                             dgm_canyon_grid=(self.canyon_h, self.canyon))
        self.assertFalse(a['on_bridge'])
        se, sn = hf.inset_sample_point(e, n, poly)
        self.assertAlmostEqual(a['height'], hf.sample((self.canyon_h, self.canyon), se, sn), places=3)

    def test_ground_level_area_far_away_not_lifted(self):
        hf = self.hf
        f, poly = self.area_feature(1114964719)  # residential area at ground level
        props = f['properties']
        self.assertFalse(hf.area_on_dom(poly, props, (self.dgm_h, self.dgm), (self.dom_h, self.dom),
                                       self.bridges, dom_mask=self.geom),
                         'ground-level residential area must not be lifted')

    def way_pts(self, wid):
        f = next(f for f in self.osm['features'] if f['properties'].get('osm_id') == wid)
        return f['properties'], [wgs84_to_utm33(lat, lon) for lon, lat in f['geometry']['coordinates']]

    def test_rail_abutments_stay_at_deck_level(self):
        # way/4431761, way/4449243 (bridge=yes, layer=1) and way/4517399 are adjacent
        # segments of one light_rail track crossing the rail bridge way/341989076
        # (deck median ~45.2 m, DGM in the cut below ~39-40 m). The abutment nodes
        # shared with the bridge-tagged segment lie inside the bridge footprint
        # mask: they must render at deck level, not drop to the canyon-filled cut
        # floor (~43.7 m), so all three ways line up
        hf = self.hf
        cache = {}
        at_node = {}
        for wid in (4431761, 4449243, 4517399):
            props, pts = self.way_pts(wid)
            self.assertEqual(props.get('railway'), 'light_rail')
            ramp = hf.line_is_ramp(pts, props, (self.dgm_h, self.dgm), (self.dom_h, self.dom), self.bridges)
            self.assertFalse(ramp, 'railway lines are never ramp lines')
            for e, n in pts:
                a = hf.assign_height((self.dgm_h, self.dgm), (self.dom_h, self.dom), e, n, props,
                                     self.bridges, self.deck_med, kind='line', line_ramp=ramp,
                                     domf_grid=(self.cnn_h, self.cnn),
                                     dgm_canyon_grid=(self.canyon_h, self.canyon), cache=cache)
                at_node.setdefault((round(e, 3), round(n, 3)), []).append((wid, a))
        bridge_props, bridge_pts = self.way_pts(4449243)
        self.assertEqual(bridge_props.get('bridge'), 'yes')
        deck = hf.deck_at_buffered(bridge_pts[0][0], bridge_pts[0][1], self.bridges, self.deck_med)
        self.assertAlmostEqual(deck, 45.21, delta=0.2)
        for e, n in bridge_pts:
            entries = at_node[(round(e, 3), round(n, 3))]
            self.assertEqual(len(entries), 2, 'abutment node must be shared by the bridge way and a ground way')
            if entries[0][0] == 4449243:
                _, a_bridge = entries[0]
                w_ground, a_ground = entries[1]
            else:
                w_ground, a_ground = entries[0]
                _, a_bridge = entries[1]
            self.assertNotEqual(w_ground, 4449243)
            self.assertTrue(a_bridge['on_bridge'])
            self.assertFalse(a_ground['on_bridge'])
            self.assertAlmostEqual(a_bridge['height'], deck, delta=0.5)
            self.assertGreater(a_ground['height'], 44.5,
                               'abutment vertex must not drop to the canyon cut floor (~43.7 m)')
            self.assertLess(abs(a_ground['height'] - a_bridge['height']), 0.5,
                            'shared abutment node: ground way and bridge way must line up')
        # the far end of way/4517399 (node 27186925) sits in the 2 m buffer of the
        # rail bridge way/341989070 (deck ~42.5 m), shared with bridge=yes way/4517398
        props, pts = self.way_pts(4517399)
        a0 = hf.assign_height((self.dgm_h, self.dgm), (self.dom_h, self.dom), pts[0][0], pts[0][1], props,
                              self.bridges, self.deck_med, kind='line',
                              domf_grid=(self.cnn_h, self.cnn),
                              dgm_canyon_grid=(self.canyon_h, self.canyon))
        self.assertGreater(a0['height'], 41.5, 'buffer-zone abutment must not drop to the canyon (~40.3 m)')

    def test_under_bridge_cut_floor_unchanged(self):
        # a vertex genuinely in the cut under the main bridge (DGM more than
        # STRUCT_DIFF below the deck) keeps the canyon-filled ground even with the
        # filtered DOM available
        hf = self.hf
        be, bn = hf.BRIDGE_E, hf.BRIDGE_N
        a = hf.assign_height((self.dgm_h, self.dgm), (self.dom_h, self.dom), be, bn, {},
                             self.bridges, self.deck_med,
                             domf_grid=(self.cnn_h, self.cnn),
                             dgm_canyon_grid=(self.canyon_h, self.canyon))
        self.assertFalse(a['on_bridge'])
        self.assertAlmostEqual(a['height'], hf.sample((self.canyon_h, self.canyon), be, bn), places=3)


class TestOsmData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gj = load_json('osm_friedenauer_bruecke.geojson')
        cls.meta = load_json('osm_friedenauer_bruecke.meta.json')

    def test_geojson_is_featurecollection(self):
        self.assertEqual(self.gj['type'], 'FeatureCollection')
        self.assertGreater(len(self.gj['features']), 400)

    def test_bridge_polygon_present(self):
        bridges = [f for f in self.gj['features'] if f['properties'].get('man_made') == 'bridge']
        self.assertGreaterEqual(len(bridges), 1)
        named = [f for f in bridges if f['properties'].get('name') == 'Friedenauer Brücke']
        self.assertEqual(len(named), 1)
        f = named[0]
        self.assertEqual(f['properties']['osm_id'], 396510718)
        self.assertEqual(f['geometry']['type'], 'Polygon')
        ring = f['geometry']['coordinates'][0]
        self.assertEqual(ring[0], ring[-1])
        self.assertGreaterEqual(len(ring), 4)

    def test_area_highway_present(self):
        areas = [f for f in self.gj['features'] if 'area:highway' in f['properties']]
        self.assertGreater(len(areas), 100)

    def test_railway_present(self):
        rail = [f for f in self.gj['features'] if 'railway' in f['properties']]
        self.assertGreaterEqual(len(rail), 10, 'train tracks (railway=*) must be in the OSM extract')
        self.assertTrue(any(f['properties']['railway'] in ('rail', 'light_rail', 'subway')
                            and f['geometry']['type'] == 'LineString' for f in rail),
                        'need railway line features (tracks)')

    def test_highway_lines_present(self):
        lines = [f for f in self.gj['features'] if 'highway' in f['properties']]
        self.assertGreater(len(lines), 500)
        kinds = {f['properties']['highway'] for f in lines}
        self.assertIn('motorway', kinds)
        self.assertIn('motorway_link', kinds)
        on_bridge = [f for f in lines if f['properties'].get('bridge') == 'yes']
        self.assertTrue(on_bridge, 'expected highway lines on the bridge (layer 1)')
        under = [f for f in lines if f['properties']['highway'] == 'motorway' and f['properties'].get('bridge') != 'yes']
        self.assertTrue(under, 'expected motorway passing under the bridge')

    def test_meta_bridge_utm33(self):
        e, n = self.meta['bridge']['utm33']
        be, bn = wgs84_to_utm33(BRIDGE_LAT, BRIDGE_LON)
        self.assertAlmostEqual(e, be, delta=1.0)
        self.assertAlmostEqual(n, bn, delta=1.0)

    def test_raw_files_exist(self):
        self.assertTrue(os.path.exists(os.path.join(RAW, 'osm_friedenauer_bruecke.osm')))
        self.assertTrue(os.path.exists(os.path.join(RAW, 'osm_friedenauer_bruecke_bbox.osm')))
        self.assertTrue(os.path.exists(os.path.join(RAW, 'atom_dgm.xml')))
        self.assertTrue(os.path.exists(os.path.join(RAW, 'atom_dom.xml')))


class TestHeightData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dgm_h, cls.dgm = load_grid('dgm_friedenauer_bruecke')
        cls.dom_h, cls.dom = load_grid('dom_friedenauer_bruecke')

    def test_headers_match(self):
        for h in (self.dgm_h, self.dom_h):
            self.assertEqual(h['ncols'], 600)
            self.assertEqual(h['nrows'], 600)
        # DGM and DOM share grid geometry and vertical datum -> zero offset,
        # per-cell DOM-DGM is a true height difference
        for k in ('ncols', 'nrows', 'cellsize', 'origin_x', 'origin_y', 'nodata'):
            self.assertEqual(self.dgm_h[k], self.dom_h[k], f'DGM/DOM header mismatch on {k}')
        self.assertIn('DHHN2016', self.dgm_h.get('value_convention', ''))
        self.assertIn('DHHN2016', self.dom_h.get('value_convention', ''))
        for h in (self.dgm_h, self.dom_h):
            self.assertEqual(h['cellsize'], 1.0)
            self.assertIn('25833', h['crs'])
        self.assertEqual(
            (self.dgm_h['origin_x'], self.dgm_h['origin_y']),
            (self.dom_h['origin_x'], self.dom_h['origin_y']),
        )

    def test_cnn_height_grid(self):
        import heightfield as hf
        cnn_h, cnn = load_grid('dom_cnn_height')
        for k in ('ncols', 'nrows', 'cellsize', 'origin_x', 'origin_y', 'nodata'):
            self.assertEqual(cnn_h[k], self.dom_h[k], f'CNN grid header mismatch on {k}')
        vals = [v for v in cnn if v != cnn_h['nodata']]
        self.assertTrue(vals)
        self.assertGreater(min(vals), 30.0)
        self.assertLess(max(vals), 90.0)
        # on ground-level residential cells the CNN elevations sit at the DGM
        osm = hf.load_osm()
        objects = hf.load_objects()
        geom = hf.build_dom_mask((self.dom_h, self.dom), objects, (self.dgm_h, self.dgm), osm)
        prot = hf.protected_surface_mask((self.dom_h, self.dom), (self.dgm_h, self.dgm), osm, geom)
        res = hf.residential_road_mask(osm, self.dom_h, 3.0)
        errs = sorted(abs(cnn[i] - self.dgm[i]) for i in range(len(res))
                      if res[i] and not prot[i])
        self.assertGreater(len(errs), 10000)
        self.assertLess(errs[len(errs) // 2], 0.5,
                        'CNN elevation on residential ground: median |cnn-dgm| must be small')
        self.assertLess(errs[int(0.9 * (len(errs) - 1))], 2.0,
                        'CNN elevation on residential ground: p90 |cnn-dgm| must be small')

    def test_heights_plausible(self):
        nodata = self.dgm_h['nodata']
        dgm = [v for v in self.dgm if v != nodata]
        dom = [v for v in self.dom if v != nodata]
        self.assertTrue(all(20 < v < 120 for v in dgm), 'DGM out of range')
        self.assertTrue(all(20 < v < 120 for v in dom), 'DOM out of range')

    def test_dom_above_dgm(self):
        nodata = self.dgm_h['nodata']
        diffs = [s - d for d, s in zip(self.dgm, self.dom) if d != nodata and s != nodata]
        below = sum(1 for x in diffs if x < -1.0)
        self.assertLess(below / len(diffs), 0.001, 'DOM below DGM by >1 m in too many cells')
        self.assertGreater(sum(diffs) / len(diffs), 5.0, 'mean DOM-DGM should reflect surface objects')

    def test_bridge_deck_elevated(self):
        h = self.dgm_h
        be, bn = wgs84_to_utm33(BRIDGE_LAT, BRIDGE_LON)
        col = int(be - h['origin_x'] - 0.5)
        row = int(bn - h['origin_y'] - 0.5)
        idx = row * h['ncols'] + col
        deck = self.dom[idx]
        ground = self.dgm[idx]
        self.assertGreater(deck - ground, 3.0, f'bridge deck should be >3 m above terrain, got {deck - ground:.2f} m')

    def test_window_contains_bridge(self):
        h = self.dgm_h
        be, bn = wgs84_to_utm33(BRIDGE_LAT, BRIDGE_LON)
        self.assertGreaterEqual(be, h['origin_x'])
        self.assertLessEqual(be, h['origin_x'] + h['ncols'])
        self.assertGreaterEqual(bn, h['origin_y'])
        self.assertLessEqual(bn, h['origin_y'] + h['nrows'])


if __name__ == '__main__':
    unittest.main()
