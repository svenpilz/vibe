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
