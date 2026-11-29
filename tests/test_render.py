import json
import os
import re
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'tools'))
import heightfield as hf

RAW = os.path.join(REPO, 'data', 'raw')


class TestSampler(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dgm = hf.load_grid('dgm_friedenauer_bruecke')
        cls.dom = hf.load_grid('dom_friedenauer_bruecke')
        cls.osm = hf.load_osm()
        cls.bridges = hf.bridge_polygons(cls.osm)
        cls.deck_med = hf.deck_medians(cls.dom, cls.bridges)
        cls.mask = hf.build_dom_mask(cls.dom, hf.load_objects(), cls.dgm, cls.osm)

    def test_sample_exact_at_cell_centers(self):
        h, vals = self.dgm
        for col, row in [(0, 0), (299, 299), (599, 599), (123, 456)]:
            e = h['origin_x'] + col + 0.5
            n = h['origin_y'] + row + 0.5
            self.assertAlmostEqual(hf.sample(self.dgm, e, n), vals[row * h['ncols'] + col], places=4)

    def test_sample_clamped_outside_window(self):
        h, vals = self.dgm
        e_in = h['origin_x'] + 0.5
        n_in = h['origin_y'] + 0.5
        self.assertAlmostEqual(hf.sample(self.dgm, h['origin_x'] - 500, h['origin_y'] - 500), vals[0], places=4)
        self.assertAlmostEqual(hf.sample(self.dgm, e_in, n_in), vals[0], places=4)

    def test_bridge_mask(self):
        be, bn = hf.BRIDGE_E, hf.BRIDGE_N
        self.assertTrue(hf.in_bridge_mask(be, bn, self.bridges))
        h = self.dgm[0]
        self.assertFalse(hf.in_bridge_mask(h['origin_x'] + 5, h['origin_y'] + 5, self.bridges))

    def test_deck_median(self):
        med = [m for m in self.deck_med if m is not None]
        self.assertTrue(med, 'no deck median computed')
        for m in med:
            self.assertGreater(m, 50.0)
            self.assertLess(m, 56.0)

    def test_height_rule(self):
        be, bn = hf.BRIDGE_E, hf.BRIDGE_N
        on = hf.assign_height(self.dgm, self.dom, be, bn, {'man_made': 'bridge'}, self.bridges, self.deck_med)
        self.assertTrue(on['on_bridge'])
        on_l1 = hf.assign_height(self.dgm, self.dom, be, bn, {'layer': '1'}, self.bridges, self.deck_med)
        self.assertTrue(on_l1['on_bridge'])
        on_ground = hf.assign_height(self.dgm, self.dom, be, bn, {}, self.bridges, self.deck_med)
        self.assertFalse(on_ground['on_bridge'])
        self.assertGreater(on['dom'], 52.5)
        self.assertLess(on['dom'], 55.0)
        self.assertGreater(on['height'], on['dgm'] + 3.0)
        med = max(m for m in self.deck_med if m is not None)
        self.assertLessEqual(on['height'], med + hf.DECK_CLAMP + 1e-6)
        h = self.dgm[0]
        off = hf.assign_height(self.dgm, self.dom, h['origin_x'] + 5, h['origin_y'] + 5, {}, self.bridges, self.deck_med)
        self.assertFalse(off['on_bridge'])
        self.assertAlmostEqual(off['height'], off['dgm'], places=6)

    def test_filtered_dom_elevations(self):
        """Default (non-structure) elevations come from the filtered DOM (masked
        cells back to DGM): ground-level cells match the DGM, protected elevated
        surfaces keep their DOM height, under the bridge and negative layers
        stay at DGM."""
        h, domv = self.dom
        _, dgmv = self.dgm
        mask = hf.combined_dom_mask(self.dom, hf.load_objects(), self.dgm, self.osm)
        domf = hf.domf_grid(self.dom, self.dgm, self.osm, mask)
        be, bn = hf.BRIDGE_E, hf.BRIDGE_N
        # under the bridge (inside bridge mask, no layer=1): DGM stays authoritative
        a = hf.assign_height(self.dgm, self.dom, be, bn, {}, self.bridges, self.deck_med, domf_grid=domf)
        self.assertFalse(a['on_bridge'])
        self.assertAlmostEqual(a['height'], a['dgm'], places=6)
        # negative layer outside the bridge mask: DGM
        e0, n0 = h['origin_x'] + 5, h['origin_y'] + 5
        a = hf.assign_height(self.dgm, self.dom, e0, n0, {'layer': '-1'}, self.bridges, self.deck_med, domf_grid=domf)
        self.assertAlmostEqual(a['height'], a['dgm'], places=6)
        # ground-level residential cells: filtered DOM == DGM there
        cs = h['cellsize']
        prot = hf.protected_surface_mask(self.dom, self.dgm, self.osm, hf.build_dom_mask(self.dom, hf.load_objects(), self.dgm, self.osm))
        res = hf.residential_road_mask(self.osm, h, 3.0)
        diffs = []
        for i in range(len(res)):
            if not res[i] or prot[i]:
                continue
            row, col = divmod(i, h['ncols'])
            e = h['origin_x'] + (col + 0.5) * cs
            n = h['origin_y'] + (row + 0.5) * cs
            a = hf.assign_height(self.dgm, self.dom, e, n, {'highway': 'residential'},
                                 self.bridges, self.deck_med, domf_grid=domf)
            if not a['on_bridge']:
                diffs.append(abs(a['height'] - a['dgm']))
            if len(diffs) >= 2000:
                break
        self.assertGreaterEqual(len(diffs), 1000, 'need ground-level residential sample cells')
        s = sorted(diffs)
        pct = lambda q: s[min(len(s) - 1, int(round(q / 100.0 * (len(s) - 1))))]
        self.assertLess(pct(50), 0.05, 'ground-level roads: median |height-dgm| must be ~0 (strict DGM)')
        self.assertLess(pct(95), 0.5, 'ground-level roads: p95 |height-dgm| must be ~0 (strict DGM)')
        self.assertEqual(max(diffs), 0.0, 'outside protected surfaces the filtered DOM is exactly the DGM')
        # protected elevated surface outside the bridge mask: height follows the DOM
        found = 0
        for i in range(len(prot)):
            if not prot[i] or mask[i] or domv[i] - dgmv[i] < 2.0:
                continue
            row, col = divmod(i, h['ncols'])
            e = h['origin_x'] + (col + 0.5) * cs
            n = h['origin_y'] + (row + 0.5) * cs
            if hf.in_bridge_mask(e, n, self.bridges):
                continue
            a = hf.assign_height(self.dgm, self.dom, e, n, {'highway': 'service'},
                                 self.bridges, self.deck_med, domf_grid=domf)
            self.assertFalse(a['on_bridge'])
            self.assertGreaterEqual(a['height'], a['dgm'] + 1.5,
                                    'elevated protected surface must keep DOM height')
            found += 1
            if found >= 20:
                break
        self.assertGreaterEqual(found, 20, 'need protected elevated sample cells')

    def way(self, osm_id):
        return next(f for f in self.osm['features'] if f['properties'].get('osm_id') == osm_id)

    def test_links_to_bridge_use_dom(self):
        for wid, expect_e, expect_h in [(4463288, 387046.8, 52.5), (59156126, 387115.3, 51.6)]:
            f = self.way(wid)
            p = f['properties']
            assert p['highway'] == 'motorway_link' and p.get('bridge') != 'yes'
            verts = [hf.wgs84_to_utm33(lat, lon) for lon, lat in f['geometry']['coordinates']]
            ramp = hf.line_is_ramp(verts, p, self.dgm, self.dom, self.bridges, dom_mask=self.mask)
            self.assertTrue(ramp, f'way {wid} should be detected as a ramp line')
            e, n = min(verts, key=lambda v: abs(v[0] - expect_e))
            a = hf.assign_height(self.dgm, self.dom, e, n, p, self.bridges, self.deck_med,
                                 dom_mask=self.mask, line_ramp=ramp)
            self.assertTrue(a['on_bridge'], f'way {wid} ramp vertex should be on structure')
            self.assertAlmostEqual(a['height'], expect_h, delta=1.0)
            self.assertGreater(a['height'], a['dgm'] + 3.0)

    def test_ramp_lines_are_continuous(self):
        checked = 0
        for f in self.osm['features']:
            p = f['properties']
            if p.get('highway') not in hf.VEHICULAR or f['geometry']['type'] != 'LineString':
                continue
            verts = [hf.wgs84_to_utm33(lat, lon) for lon, lat in f['geometry']['coordinates']]
            ramp = hf.line_is_ramp(verts, p, self.dgm, self.dom, self.bridges, dom_mask=self.mask)
            if not ramp:
                continue
            checked += 1
            hs = [hf.assign_height(self.dgm, self.dom, e, n, p, self.bridges, self.deck_med,
                                   dom_mask=self.mask, line_ramp=ramp)
                  for e, n in verts]
            for (e, n), a in zip(verts, hs):
                if hf.dist_to_bridge_outline(e, n, self.bridges) <= hf.RAMP_RADIUS:
                    self.assertTrue(a['on_bridge'],
                                    f'ramp line {p.get("osm_id")} must not flicker off inside the halo')
        self.assertGreater(checked, 0, 'expected at least one ramp line')

    def test_beckerstrasse_stays_on_ground(self):
        beck = [f for f in self.osm['features'] if f['properties'].get('name') == 'Beckerstraße']
        self.assertTrue(beck, 'expected Beckerstraße features in the extract')
        for f in beck:
            p = f['properties']
            verts = [hf.wgs84_to_utm33(lat, lon) for lon, lat in f['geometry']['coordinates']]
            ramp = hf.line_is_ramp(verts, p, self.dgm, self.dom, self.bridges, dom_mask=self.mask)
            self.assertFalse(ramp, 'Beckerstraße must not be a ramp line (halo must not apply)')
            for e, n in verts:
                a = hf.assign_height(self.dgm, self.dom, e, n, p, self.bridges, self.deck_med,
                                     dom_mask=self.mask, line_ramp=ramp)
                self.assertFalse(a['on_bridge'],
                                 f'Beckerstraße vertex must stay on the ground (osm {p.get("osm_id")})')
                self.assertAlmostEqual(a['height'], a['dgm'], places=6)

    def test_road_near_building_away_from_bridge_stays_on_dgm(self):
        # DOM/DGM tradeoff heuristic: near buildings (DOM contaminated by them)
        # and far from any bridge, roads must map to the DGM (ground truth)
        buildings = hf.building_polys()
        checked = 0
        for f in self.osm['features']:
            p = f['properties']
            if p.get('highway') not in hf.VEHICULAR or f['geometry']['type'] != 'LineString':
                continue
            for lon, lat in f['geometry']['coordinates']:
                e, n = hf.wgs84_to_utm33(lat, lon)
                if hf.dist_to_bridge_outline(e, n, self.bridges) <= hf.RAMP_RADIUS:
                    continue
                near_b = any(hf.dist_to_poly_edges(e, n, poly) <= 10.0 for poly in buildings)
                if not near_b:
                    continue
                a = hf.assign_height(self.dgm, self.dom, e, n, p, self.bridges, self.deck_med,
                                     dom_mask=self.mask)
                self.assertFalse(a['on_bridge'], 'road near building but far from bridge must stay on DGM')
                self.assertAlmostEqual(a['height'], a['dgm'], places=6)
                checked += 1
                if checked >= 20:
                    return
        self.assertGreater(checked, 0, 'expected some road vertices near buildings away from the bridge')

    def test_negative_layer_lines_never_use_ramp_rule(self):
        f = self.way(4463287)
        p = f['properties']
        self.assertEqual(str(p.get('layer')), '-1')
        verts = [hf.wgs84_to_utm33(lat, lon) for lon, lat in f['geometry']['coordinates']]
        ramp = hf.line_is_ramp(verts, p, self.dgm, self.dom, self.bridges, dom_mask=self.mask)
        self.assertFalse(ramp, 'layer<0 lines (under the bridge) must never be ramp lines')
        e, n = verts[0]
        a = hf.assign_height(self.dgm, self.dom, e, n, p, self.bridges, self.deck_med,
                             dom_mask=self.mask, line_ramp=True)
        self.assertFalse(a['on_bridge'], 'layer<0 lines must not use the DOM ramp rule')

    def test_under_bridge_motorway_stays_on_dgm(self):
        f = self.way(4472037)
        p = f['properties']
        for lon, lat in f['geometry']['coordinates']:
            e, n = hf.wgs84_to_utm33(lat, lon)
            a = hf.assign_height(self.dgm, self.dom, e, n, p, self.bridges, self.deck_med)
            self.assertFalse(a['on_bridge'])
            self.assertAlmostEqual(a['height'], a['dgm'], places=6)

    def test_building_adjacent_service_stays_on_dgm(self):
        f = self.way(1364350598)
        p = f['properties']
        for lon, lat in f['geometry']['coordinates']:
            e, n = hf.wgs84_to_utm33(lat, lon)
            a = hf.assign_height(self.dgm, self.dom, e, n, p, self.bridges, self.deck_med)
            self.assertFalse(a['on_bridge'])

    def test_layer1_inside_bridge_polygon_snaps_to_bridge(self):
        snapped = 0
        for f in self.osm['features']:
            p = f['properties']
            if str(p.get('layer')) != '1' or p.get('bridge') == 'yes' or p.get('man_made') == 'bridge':
                continue
            pts, _ = None, None
            g = f['geometry']
            if g['type'] == 'LineString':
                pts = [hf.wgs84_to_utm33(lat, lon) for lon, lat in g['coordinates']]
            else:
                pts = [hf.wgs84_to_utm33(lat, lon) for ring in hf.geojson_rings(f) for lon, lat in ring]
            for e, n in pts:
                if hf.in_bridge_mask(e, n, self.bridges):
                    a = hf.assign_height(self.dgm, self.dom, e, n, p, self.bridges, self.deck_med)
                    self.assertTrue(a['on_bridge'], f'layer=1 vertex inside bridge polygon must snap to bridge (osm {p.get("osm_id")})')
                    self.assertGreaterEqual(a['height'], a['dgm'])
                    snapped += 1
        self.assertGreater(snapped, 0, 'expected some layer=1 vertices inside the bridge polygon')

    def test_polygon_inset_sampling_margin(self):
        bridge = next(f for f in self.osm['features'] if f['properties'].get('man_made') == 'bridge' and f['properties'].get('name') == 'Friedenauer Brücke')
        poly = hf.project_ring(hf.geojson_rings(bridge)[0])
        v = poly[10]
        sx, sy = hf.inset_sample_point(v[0], v[1], poly)
        self.assertTrue(hf.point_in_poly(sx, sy, poly), 'inset sample point must stay inside the polygon')
        self.assertGreater(hf.dist_to_poly_edges(sx, sy, poly), hf.dist_to_poly_edges(v[0], v[1], poly))
        a_in = hf.assign_height(self.dgm, self.dom, v[0], v[1], bridge['properties'], self.bridges, self.deck_med, poly=poly)
        med = max(m for m in self.deck_med if m is not None)
        self.assertAlmostEqual(a_in['height'], min(max(med, a_in['dgm']), med + hf.DECK_CLAMP), places=3,
                               msg='bridge-tagged vertex snaps to the deck median, not raw DOM (lamp/tree-proof)')

    def test_ramp_rule_uses_window_median_not_raw_dom(self):
        f = self.way(4463288)
        p = f['properties']
        verts = [hf.wgs84_to_utm33(lat, lon) for lon, lat in f['geometry']['coordinates']]
        e, n = min(verts, key=lambda v: abs(v[0] - 387046.8))
        ramp = hf.line_is_ramp(verts, p, self.dgm, self.dom, self.bridges, dom_mask=self.mask)
        self.assertTrue(ramp)
        a = hf.assign_height(self.dgm, self.dom, e, n, p, self.bridges, self.deck_med,
                             dom_mask=self.mask, line_ramp=ramp)
        self.assertTrue(a['on_bridge'])
        med = max(m for m in self.deck_med if m is not None)
        wmed = hf.dom_window_median(self.dom, e, n)
        self.assertAlmostEqual(a['height'], min(max(wmed, a['dgm']), med + hf.DECK_CLAMP), places=3,
                               msg='ramp height must be the clamped 5x5 m DOM window median')

    def test_lamp_spike_does_not_trigger_ramp_rule(self):
        h = self.dom[0]
        found = 0
        for row in range(0, h['nrows'], 2):
            for col in range(0, h['ncols'], 2):
                e = h['origin_x'] + col + 0.5
                n = h['origin_y'] + row + 0.5
                if hf.dist_to_bridge_outline(e, n, self.bridges) > hf.TOUCH_RADIUS:
                    continue
                dgm = hf.sample(self.dgm, e, n)
                raw = hf.sample(self.dom, e, n)
                wmed = hf.dom_window_median(self.dom, e, n)
                if raw - dgm >= hf.STRUCT_DIFF and wmed - dgm < hf.STRUCT_DIFF:
                    ramp = hf.line_is_ramp([(e, n)], {'highway': 'motorway'}, self.dgm, self.dom,
                                           self.bridges)
                    self.assertFalse(ramp,
                                     'isolated DOM spike (lamp/tree pixel) must not trigger the ramp rule')
                    found += 1
                    if found >= 3:
                        return
        self.assertGreater(found, 0, 'expected to find isolated DOM spikes near the bridge')

    def test_motorway_areas_under_bridge_not_lifted(self):
        for f in self.osm['features']:
            p = f['properties']
            if p.get('area:highway') != 'motorway' or str(p.get('layer')) == '1':
                continue
            for ring in hf.geojson_rings(f):
                for lon, lat in ring:
                    e, n = hf.wgs84_to_utm33(lat, lon)
                    a = hf.assign_height(self.dgm, self.dom, e, n, p, self.bridges, self.deck_med,
                                         kind='area', poly=hf.project_ring(ring))
                    self.assertFalse(a['on_bridge'],
                                     f'motorway area {p.get("osm_id")} without layer=1 must stay on DGM')

    def test_deck_area_uses_inset_median_not_lamps(self):
        f = next(x for x in self.osm['features'] if x['properties'].get('osm_id') == 1117262088)
        p = f['properties']
        self.assertEqual(str(p.get('layer')), '1')
        poly = hf.project_ring(hf.geojson_rings(f)[0])
        amed = hf.area_inset_dom_median(self.dom, poly)
        self.assertIsNotNone(amed)
        self.assertLess(amed, 55.0, 'inset median should ignore lamps/outliers')
        for lon, lat in hf.geojson_rings(f)[0][:5]:
            e, n = hf.wgs84_to_utm33(lat, lon)
            a = hf.assign_height(self.dgm, self.dom, e, n, p, self.bridges, self.deck_med,
                                 kind='area', poly=poly, area_dom_med=amed)
            self.assertTrue(a['on_bridge'])
            self.assertAlmostEqual(a['height'], amed, places=3)

    def test_dom_mask_from_lamps_and_trees(self):
        objects = hf.load_objects()
        self.assertTrue(any(f['properties'].get('highway') == 'street_lamp' for f in objects['features']))
        self.assertTrue(any(f['properties'].get('natural') == 'tree' for f in objects['features']))
        mask = hf.build_dom_mask(self.dom, objects)
        h = self.dom[0]
        self.assertGreater(sum(mask), 500, 'mask should cover many cells')
        def in_window(e, n):
            return (h['origin_x'] <= e < h['origin_x'] + h['ncols'] * h['cellsize']
                    and h['origin_y'] <= n < h['origin_y'] + h['nrows'] * h['cellsize'])
        lamp = next(f for f in objects['features']
                    if f['properties'].get('highway') == 'street_lamp'
                    and in_window(*hf.wgs84_to_utm33(f['geometry']['coordinates'][1], f['geometry']['coordinates'][0])))
        e, n = hf.wgs84_to_utm33(lamp['geometry']['coordinates'][1], lamp['geometry']['coordinates'][0])
        self.assertTrue(hf.mask_at(mask, h, e, n), 'street lamp cell must be masked')

    def test_mask_excludes_lamp_spike_from_window_median(self):
        objects = hf.load_objects()
        mask = hf.build_dom_mask(self.dom, objects)
        h = self.dom[0]
        found_spike = 0
        found_checked = 0
        for row in range(0, h['nrows'], 2):
            for col in range(0, h['ncols'], 2):
                e = h['origin_x'] + col + 0.5
                n = h['origin_y'] + row + 0.5
                if hf.dist_to_bridge_outline(e, n, self.bridges) > hf.RAMP_RADIUS:
                    continue
                if not hf.mask_at(mask, h, e, n):
                    continue
                dgm = hf.sample(self.dgm, e, n)
                raw = hf.sample(self.dom, e, n)
                all_vals = sorted(hf.sample(self.dom, e + de, n + dn)
                                  for dn in range(-2, 3) for de in range(-2, 3))
                unmasked = sorted(v for dn in range(-2, 3) for de in range(-2, 3)
                                  if not hf.mask_at(mask, h, e + de, n + dn)
                                  for v in [hf.sample(self.dom, e + de, n + dn)])
                expected = unmasked[len(unmasked) // 2] if len(unmasked) >= 5 else all_vals[12]
                wmed = hf.dom_window_median(self.dom, e, n, mask=mask)
                self.assertAlmostEqual(wmed, expected, places=4,
                                       msg='masked window median must equal median of unmasked cells')
                found_checked += 1
                if raw - dgm >= hf.STRUCT_DIFF and wmed - dgm < hf.STRUCT_DIFF:
                    a = hf.assign_height(self.dgm, self.dom, e, n, {'highway': 'motorway'},
                                         self.bridges, self.deck_med, dom_mask=mask)
                    self.assertFalse(a['on_bridge'],
                                     'masked lamp/tree spike must not trigger on-structure')
                    found_spike += 1
                    if found_spike >= 3 and found_checked >= 20:
                        return
        self.assertGreater(found_checked, 0, 'expected masked lamp/tree cells near the bridge')
        self.assertGreater(found_spike, 0, 'expected masked spikes that would trigger without mask')

    def test_panel_collapsed_by_default_and_frustum_culling(self):
        # on heightfield-parametric the direct heightfield viewer lives in heightfield.html
        # (index.html redirects to the parametric viewer)
        with open(os.path.join(REPO, 'heightfield.html'), encoding='utf-8') as f:
            idx = f.read()
        self.assertIn('<details id="panel">', idx, 'top dialog must be a collapsible <details>')
        self.assertNotIn('<details id="panel" open', idx, 'top dialog must be collapsed by default')
        with open(os.path.join(REPO, 'src', 'main.js'), encoding='utf-8') as f:
            main_js = f.read()
        self.assertIn('frustum', main_js, 'viewer must frustum-cull feature meshes')
        self.assertIn('visIndex', main_js, 'visibility checks must use a spatial index over mesh bounding spheres')
        self.assertIn("controls.addEventListener('change', scheduleVisibility)", main_js,
                      'visibility must be re-evaluated on camera moves')
        self.assertNotIn('clearTimeout(visTimer)', main_js,
                         'visibility throttle must be a throttle, not a debounce - otherwise '
                         'culling only updates after the camera stops moving')
        self.assertIn('id="splash"', idx, 'viewer must have a splash screen while loading')
        self.assertIn('vibe-spin', idx, 'splash must have a spinning animation')
        self.assertIn('setSplash(', main_js, 'load phases must be reported on the splash screen')
        self.assertIn('hideSplash()', main_js, 'splash must be hidden when loading finished')

    def test_ground_layer_road_area_rule_and_building_cutout_wiring(self):
        # regression: way/344256561 (motorway_link, no ramp) and the area near
        # way/133988508 must not look like ramps - on road areas that are neither
        # on nor below a bridge the rendered ground must not be lower than the
        # dom-filtered grid; building way/118555610 (has_parts parent whose parts
        # do not tile it) must still be cut out of the ground layer
        with open(os.path.join(REPO, 'src', 'main.js'), encoding='utf-8') as f:
            main_js = f.read()
        with open(os.path.join(REPO, 'src', 'osm3d.js'), encoding='utf-8') as f:
            osm3d_js = f.read()
        with open(os.path.join(REPO, 'tools', 'smoke_viewer.mjs'), encoding='utf-8') as f:
            smoke_js = f.read()
        self.assertIn('buildFeatureHeightGrid(dom.header, renderFeatures, assign, assignOptsFn(), roadGround)',
                      main_js, 'viewer must pass the road-area ground mask to buildFeatureHeightGrid')
        self.assertIn('buildGroundMesh(grids.domf, bmask, featH, roadGround)',
                      main_js, 'viewer must pass the road-area ground mask to buildGroundMesh')
        self.assertIn('const bldRings = bldFeats.map(([, ring]) => ring);', main_js,
                      'ground cutout must cover ALL building footprints incl. has_parts parents (way/118555610)')
        self.assertIn('rasterizePolysMask(dom.header, bldRings, clearPolys)', main_js,
                      'ground cutout covers all building footprints but keeps the building-passage corridors')
        self.assertIn('roadGround[i] = 1', osm3d_js,
                      'buildFeatureHeightGrid must mark road-area cells not on/below bridges')
        self.assertIn('gMin[i] < fvals[i] + GROUND_OFFSET', osm3d_js,
                      'buildGroundMesh must not let the ground sink below domf on road-area cells')
        for wid in ('344256561', '133988508', '118555610'):
            self.assertIn(wid, smoke_js, f'smoke viewer must regression-check way/{wid}')

    def test_building_passage_wiring(self):
        # tunnel=building_passage ways (e.g. way/264721657) render at ground level
        # and cut a passage from ground level through every building they cross
        with open(os.path.join(REPO, 'src', 'main.js'), encoding='utf-8') as f:
            main_js = f.read()
        with open(os.path.join(REPO, 'src', 'osm3d.js'), encoding='utf-8') as f:
            osm3d_js = f.read()
        with open(os.path.join(REPO, 'tools', 'smoke_viewer.mjs'), encoding='utf-8') as f:
            smoke_js = f.read()
        self.assertIn("tunnel === 'building_passage'", main_js, 'viewer must collect building_passage ways')
        self.assertIn('passageCutouts(passageWays, ring)', main_js)
        self.assertIn('buildBuildingGeometry(ring, roof, base, cuts)', main_js,
                      'prisms must receive the passage cutouts')
        self.assertIn('export function passageCutouts', osm3d_js)
        self.assertIn('export function buildBuildingGeometry(ringLocal, roofH, baseH, cutouts = [])', osm3d_js)
        self.assertIn("props.tunnel !== 'no' && !passage", osm3d_js,
                      'renderable() must skip tunnels except building_passage')
        self.assertIn('!isBuildingPassage(props)', osm3d_js,
                      'passage ways must take the DGM, not the filtered DOM (the roof)')
        for wid in ('264721657', '118432715'):
            self.assertIn(wid, smoke_js, f'smoke viewer must regression-check way/{wid}')

    def test_car_drive_surface_wiring(self):
        # the arcade car must use the shared driving-surface rule: deck only
        # while already at deck level (under bridges the canyon ground wins),
        # DGM through building-passage corridors, ramps near bridges
        with open(os.path.join(REPO, 'src', 'main.js'), encoding='utf-8') as f:
            main_js = f.read()
        with open(os.path.join(REPO, 'src', 'osm3d.js'), encoding='utf-8') as f:
            osm3d_js = f.read()
        with open(os.path.join(REPO, 'tools', 'smoke_viewer.mjs'), encoding='utf-8') as f:
            smoke_js = f.read()
        self.assertIn('driveSurfaceHeight(', main_js, 'driveHeightAt must use the shared rule in osm3d.js')
        self.assertIn('passagePolys', main_js, 'the car must know the building-passage corridors')
        self.assertIn('export function driveSurfaceHeight', osm3d_js)
        self.assertIn('Math.abs(carY - o.deckMed[i]) <= 1.0', osm3d_js,
                      'deck median only while the car is at deck level - under bridges the canyon ground wins')
        self.assertIn('o.inPassage', osm3d_js, 'passage corridors force the car onto the DGM')
        self.assertIn('driveSurfaceHeight', smoke_js, 'smoke viewer must exercise the car driving surface')
        for wid in ('396510718', '4463288'):
            self.assertIn(wid, smoke_js, f'smoke viewer must regression-check way/{wid} (bridge/ramp drive surface)')

    def test_dedupe_coincident_area_polygons(self):
        deduped = hf.dedupe_areas(self.osm)
        areas = [f for f in deduped['features']
                 if 'area:highway' in f['properties'] or f['properties'].get('man_made') == 'bridge']
        self.assertEqual(len(areas), 1553, 'area:highway/bridge polygons after dedupe (whole scene incl. S Schoeneberg)')
        ids = {f['properties'].get('osm_id') for f in areas}
        self.assertNotIn(1116377512, ids, 'known duplicate area must be dropped')
        self.assertIn(1114964719, ids)
        self.assertIn(396510718, ids, 'bridge polygon must never be deduped')
        self.assertIn(1225735844, ids)
        rings = [set(map(tuple, hf.geojson_rings(f)[0])) for f in areas]
        for i in range(len(rings)):
            for j in range(i + 1, len(rings)):
                if min(len(rings[i]), len(rings[j])) < 8:
                    continue
                inter = len(rings[i] & rings[j])
                self.assertLess(inter, 0.9 * min(len(rings[i]), len(rings[j])),
                                'no two rendered area rings may be coincident')

    def test_learned_object_mask_artifact(self):
        header, learned = hf.load_learned_mask()
        self.assertEqual(header['ncols'] * header['nrows'], len(learned))
        self.assertGreater(sum(learned), 50000, 'learned mask should cover many object cells (buildings are kept by design)')
        with open(os.path.join(RAW, '..', 'dom_object_mask.json'), encoding='utf-8') as f:
            meta = json.load(f)
        self.assertGreater(meta['cv_auc'], 0.9, 'classifier should separate objects from roads well')
        combined = hf.combined_dom_mask(self.dom, hf.load_objects(), self.dgm, self.osm)
        h = self.dom[0]
        # bridge deck + layer=1 cells must never be masked
        for f in self.osm['features']:
            p = f['properties']
            if p.get('man_made') != 'bridge' and not (str(p.get('layer')) == '1' and 'area:highway' in p):
                continue
            for ring in hf.geojson_rings(f):
                poly = hf.project_ring(ring)
                cx, cy = hf.polygon_centroid(poly)
                if not (h['origin_x'] <= cx < h['origin_x'] + h['ncols'] * h['cellsize']
                        and h['origin_y'] <= cy < h['origin_y'] + h['nrows'] * h['cellsize']):
                    continue  # centroid outside the grid window: nothing to check here
                self.assertFalse(hf.mask_at(combined, h, cx, cy),
                                 'deck/layer=1 interior cell must not be masked')
        # a lamp cell must be masked (geometric guarantee)
        objects = hf.load_objects()
        def in_window(e, n):
            return (h['origin_x'] <= e < h['origin_x'] + h['ncols'] * h['cellsize']
                    and h['origin_y'] <= n < h['origin_y'] + h['nrows'] * h['cellsize'])
        lamp = next(f for f in objects['features']
                    if f['properties'].get('highway') == 'street_lamp'
                    and in_window(*hf.wgs84_to_utm33(f['geometry']['coordinates'][1], f['geometry']['coordinates'][0])))
        e, n = hf.wgs84_to_utm33(lamp['geometry']['coordinates'][1], lamp['geometry']['coordinates'][0])
        self.assertTrue(hf.mask_at(combined, h, e, n), 'lamp cell must be masked')
        # ramp-signal vertices of the links must not be masked
        for wid in (4463288, 59156126):
            f = self.way(wid)
            for lon, lat in f['geometry']['coordinates']:
                e, n = hf.wgs84_to_utm33(lat, lon)
                if hf.dist_to_bridge_outline(e, n, self.bridges) > hf.RAMP_RADIUS:
                    continue
                if hf.dom_window_median(self.dom, e, n, mask=self.mask) - hf.sample(self.dgm, e, n) < hf.STRUCT_DIFF:
                    continue
                self.assertFalse(hf.mask_at(combined, h, e, n),
                                 f'ramp-signal vertex of link {wid} must not be masked')
        # feature edges of a ramp area (way 1281760557) must not be filtered away
        f = self.way(1281760557)
        poly = hf.project_ring(hf.geojson_rings(f)[0])
        edge_tot = edge_masked = 0
        for row in range(h['nrows']):
            n = h['origin_y'] + (row + 0.5) * h['cellsize']
            for col in range(h['ncols']):
                e = h['origin_x'] + (col + 0.5) * h['cellsize']
                if not hf.point_in_poly(e, n, poly) or hf.dist_to_poly_edges(e, n, poly) > 3.0:
                    continue
                idx = row * h['ncols'] + col
                if self.dom[1][idx] - self.dgm[1][idx] < 1.0:
                    continue
                edge_tot += 1
                if hf.mask_at(combined, h, e, n):
                    edge_masked += 1
        self.assertGreater(edge_tot, 100)
        self.assertLess(edge_masked / edge_tot, 0.08,
                        f'ramp feature edges must stay unfiltered (masked {edge_masked}/{edge_tot})')
        # unmapped elevated objects OFF road areas should be learned-masked (the
        # mapped lamp on the bridge island is covered by the geometric mask)
        # kept surfaces = roads + bridges + building footprints (buildings are kept)
        road_mask = bytearray(h['ncols'] * h['nrows'])
        kept_polys = [hf.project_ring(r) for f in self.osm['features']
                      if f['properties'].get('man_made') == 'bridge' or 'area:highway' in f['properties']
                      for r in hf.geojson_rings(f)]
        kept_polys.extend(hf.building_polys())
        cs = h['cellsize']
        for poly in kept_polys:
            xs = [q[0] for q in poly]
            ys = [q[1] for q in poly]
            for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                             min(h['nrows'], int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
                n = h['origin_y'] + (row + 0.5) * cs
                for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                                 min(h['ncols'], int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                    e = h['origin_x'] + (col + 0.5) * cs
                    if hf.point_in_poly(e, n, poly):
                        road_mask[row * h['ncols'] + col] = 1
        # building interiors must be kept (never masked); for concave buildings the
        # area centroid can fall outside the ring, so test the nearest inside cell
        for poly in hf.building_polys():
            cx, cy = hf.polygon_centroid(poly)
            if not (h['origin_x'] <= cx < h['origin_x'] + h['ncols'] * cs and h['origin_y'] <= cy < h['origin_y'] + h['nrows'] * cs):
                continue
            xs = [q[0] for q in poly]
            ys = [q[1] for q in poly]
            best = None
            for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                             min(h['nrows'], int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
                n = h['origin_y'] + (row + 0.5) * cs
                for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                                 min(h['ncols'], int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                    e = h['origin_x'] + (col + 0.5) * cs
                    if hf.point_in_poly(e, n, poly):
                        d = (e - cx) ** 2 + (n - cy) ** 2
                        if best is None or d < best[0]:
                            best = (d, e, n)
            if best is None:
                continue  # sub-cell sliver building: no cell center inside the ring
            self.assertFalse(hf.mask_at(combined, h, best[1], best[2]),
                             'building interior must be kept, not masked')
        offroad = offroad_masked = 0
        for row in range(h['nrows']):
            n = h['origin_y'] + (row + 0.5) * h['cellsize']
            for col in range(h['ncols']):
                idx = row * h['ncols'] + col
                if self.dom[1][idx] - self.dgm[1][idx] < 2.0 or road_mask[idx]:
                    continue
                offroad += 1
                if learned[idx]:
                    offroad_masked += 1
        self.assertGreater(offroad, 1000)
        self.assertGreater(offroad_masked / offroad, 0.5,
                           'most elevated non-kept cells (trees/lamps/signals) should be learned-masked')

    def test_residential_filter_stress(self):
        """Stress test for the DOM filter: the filtered DOM must reproduce the
        DGM on residential roads (ground level) while buildings are kept (never
        masked, keep their DOM height). Benchmark metrics: data/raw/residential_metrics.json
        (tools/verify_residential.py)."""
        h, domv = self.dom
        _, dgmv = self.dgm
        combined = hf.combined_dom_mask(self.dom, hf.load_objects(), self.dgm, self.osm)
        res_raw = hf.residential_road_mask(self.osm, h, 3.0)
        geom = hf.build_dom_mask(self.dom, hf.load_objects(), self.dgm, self.osm)
        protected = hf.protected_surface_mask(self.dom, self.dgm, self.osm, geom)
        # ground-level residential cells only: cells on protected annotated
        # surfaces (bridges/layer=1/elevated areas) and inside buildings are
        # kept by design, not part of the DGM-reproduction benchmark
        res = bytearray(r & ~p for r, p in zip(res_raw, protected))

        def pct(vals, q):
            s = sorted(vals)
            return s[min(len(s) - 1, int(round(q / 100.0 * (len(s) - 1))))]

        res_idx = [i for i in range(len(res)) if res[i]]
        self.assertGreater(len(res_idx), 15000, 'need many residential road cells')
        unmasked = [abs(domv[i] - dgmv[i]) for i in res_idx if not combined[i]]
        self.assertLess(pct(unmasked, 50), 0.2, 'residential roads: median |dom-dgm| must be ~0')
        self.assertLess(pct(unmasked, 95), 2.5, 'residential roads: p95 |dom-dgm| must be small')
        self.assertLess(sum(1 for v in unmasked if v > 5.0) / len(unmasked), 0.03,
                        'residential roads: <3% of unmasked cells may stay object-high')
        filtered = [0.0 if combined[i] else abs(domv[i] - dgmv[i]) for i in res_idx]
        self.assertLess(pct(filtered, 95), 1.5,
                        'filtered DOM must reproduce the DGM on residential roads (p95)')
        self.assertLess(sum(1 for v in filtered if v > 5.0) / len(filtered), 0.03,
                        'filtered DOM must reproduce the DGM on residential roads (frac >5m)')

        cs = h['cellsize']
        bmask = bytearray(h['ncols'] * h['nrows'])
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
        b_idx = [i for i in range(len(bmask)) if bmask[i]]
        self.assertGreater(len(b_idx), 50000, 'need many building cells')
        self.assertLess(sum(1 for i in b_idx if combined[i]) / len(b_idx), 0.01,
                        'buildings must be kept, never masked')
        b_diff = [domv[i] - dgmv[i] for i in b_idx if not combined[i]]
        self.assertGreater(pct(b_diff, 50), 10.0, 'kept buildings must stay at DOM roof height')
        self.assertGreater(sum(1 for v in b_diff if v > 3.0) / len(b_diff), 0.9)

    def test_reported_spots(self):
        """Regression: way/1116609311 renders flat (DGM) like any ground-level
        residential area; near ways 1117926334/1115383771 no object spikes remain
        outside protected surfaces; building way/102448047 is preserved."""
        h, domv = self.dom
        _, dgmv = self.dgm
        mask = hf.combined_dom_mask(self.dom, hf.load_objects(), self.dgm, self.osm)
        geom = hf.build_dom_mask(self.dom, hf.load_objects(), self.dgm, self.osm)
        prot = hf.protected_surface_mask(self.dom, self.dgm, self.osm, geom)
        domf = hf.domf_grid(self.dom, self.dgm, self.osm, mask)
        cs = h['cellsize']

        def way_poly(wid):
            f = next(f for f in self.osm['features'] if f['properties'].get('osm_id') == wid)
            return hf.project_ring(hf.geojson_rings(f)[0]), f['properties']

        # ground-level residential areas render flat at the DGM: every vertex
        # gets exactly the DGM (reported ways 1116609311, 1115383771, 1114964719,
        # 1118165317 all have tree-canopy bumps in the raw DOM)
        for wid in (1116609311, 1115383771, 1114964719, 1118165317):
            poly, props = way_poly(wid)
            self.assertEqual(props.get('area:highway'), 'residential')
            for e, n in poly:
                a = hf.assign_height(self.dgm, self.dom, e, n, props, self.bridges,
                                     self.deck_med, poly=poly, kind='area', domf_grid=domf)
                self.assertAlmostEqual(a['height'], a['dgm'], places=3,
                                       msg=f'way/{wid} must be flat at DGM level')

        # near the reported residential areas: no unmasked spikes outside protected
        for wid in (1117926334, 1115383771):
            poly, _ = way_poly(wid)
            spikes = 0
            for i in range(len(mask)):
                if mask[i] or prot[i] or domv[i] - dgmv[i] < hf.STRUCT_DIFF:
                    continue
                row, col = divmod(i, h['ncols'])
                e = h['origin_x'] + (col + 0.5) * cs
                n = h['origin_y'] + (row + 0.5) * cs
                if min((e - x) ** 2 + (n - y) ** 2 for x, y in poly) ** 0.5 <= 20:
                    spikes += 1
            self.assertEqual(spikes, 0, f'way/{wid}: object spikes must be filtered near residential roads')

        # building way/102448047 (centroid UTM33 386865.1, 5814447.5) is preserved
        bp = hf.building_polys()
        bpoly = next(p for p in bp if hf.point_in_poly(386865.1, 5814447.5, p))
        xs = [q[0] for q in bpoly]
        ys = [q[1] for q in bpoly]
        tot = masked = 0
        for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                         min(h['nrows'], int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
            n = h['origin_y'] + (row + 0.5) * cs
            for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                             min(h['ncols'], int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                e = h['origin_x'] + (col + 0.5) * cs
                if hf.point_in_poly(e, n, bpoly):
                    idx = row * h['ncols'] + col
                    tot += 1
                    if mask[idx]:
                        masked += 1
        self.assertGreater(tot, 100)
        self.assertEqual(masked, 0, 'building way/102448047 must be preserved (never masked)')

    def test_protected_area_validation(self):
        """Validation areas on/near the bridge: way/949520998 (parking, layer=1)
        and way/1034305118 (traffic island, layer=1) must have NO spikes above
        their own deck surface in the final elevation grid, and every raw
        on-deck spike must be masked. The embankment way/1225735844 must be
        preserved (stays elevated above the DGM) while its spikes are gone."""
        h, domv = self.dom
        _, dgmv = self.dgm
        cs = h['cellsize']
        nc = h['ncols']
        mask = hf.combined_dom_mask(self.dom, hf.load_objects(), self.dgm, self.osm)
        geom = hf.build_dom_mask(self.dom, hf.load_objects(), self.dgm, self.osm)
        prot = hf.protected_surface_mask(self.dom, self.dgm, self.osm, geom)
        domf = hf.domf_grid(self.dom, self.dgm, self.osm, mask)
        cnn_path = os.path.join(REPO, 'data', 'dom_cnn_height.bin')
        final = hf.load_grid('dom_cnn_height') if os.path.exists(cnn_path) else domf

        def cells_in(poly):
            xs = [q[0] for q in poly]
            ys = [q[1] for q in poly]
            out = []
            for row in range(max(0, int((min(ys) - h['origin_y']) / cs - 0.5)),
                             min(h['nrows'], int((max(ys) - h['origin_y']) / cs - 0.5) + 2)):
                n = h['origin_y'] + (row + 0.5) * cs
                for col in range(max(0, int((min(xs) - h['origin_x']) / cs - 0.5)),
                                 min(h['ncols'], int((max(xs) - h['origin_x']) / cs - 0.5) + 2)):
                    e = h['origin_x'] + (col + 0.5) * cs
                    if hf.point_in_poly(e, n, poly):
                        out.append((row, col))
            return out

        def med(vals):
            s = sorted(vals)
            return s[len(s) // 2]

        def local_spikes(cells, vals):
            cellset = set(cells)
            bad = 0
            for row, col in cells:
                loc = [vals[(row + dr) * nc + (col + dc)]
                       for dr in (-2, -1, 0, 1, 2) for dc in (-2, -1, 0, 1, 2)
                       if (row + dr, col + dc) in cellset]
                if vals[row * nc + col] - med(loc) >= hf.STRUCT_DIFF:
                    bad += 1
            return bad

        # areas that must have no spikes above their own deck level
        for wid in (949520998, 1034305118):
            poly = hf.raw_way_poly(wid)
            self.assertIsNotNone(poly, f'way/{wid} must be in the raw bbox OSM')
            cells = cells_in(poly)
            self.assertGreater(len(cells), 50)
            idx = [r * nc + c for r, c in cells]
            raw_spikes = local_spikes(cells, domv)
            self.assertGreater(raw_spikes, 0,
                               f'way/{wid}: raw DOM must contain on-deck spikes for this validation to be meaningful')
            unmasked = [i for r, c in cells for i in [r * nc + c]
                        if domv[i] - med([domv[(r + dr) * nc + (c + dc)]
                                          for dr in (-2, -1, 0, 1, 2) for dc in (-2, -1, 0, 1, 2)
                                          if (r + dr, c + dc) in set(cells)]) >= hf.STRUCT_DIFF
                        and not mask[i]]
            self.assertEqual(unmasked, [], f'way/{wid}: every on-deck spike must be masked')
            fh, fv = final
            self.assertEqual(local_spikes(cells, fv), 0,
                             f'way/{wid}: final elevation grid must have no spikes above deck level')

        # embankment must be preserved (elevated) but spike-free
        f = next(f for f in self.osm['features'] if f['properties'].get('osm_id') == 1225735844)
        poly = hf.project_ring(hf.geojson_rings(f)[0])
        cells = cells_in(poly)
        self.assertGreater(len(cells), 100)
        idx = [r * nc + c for r, c in cells]
        fh, fv = final
        elev = med([fv[i] - dgmv[i] for i in idx])
        self.assertGreaterEqual(elev, 1.0,
                                'way/1225735844 embankment must stay elevated (preserved by the filter)')
        self.assertEqual(local_spikes(cells, fv), 0,
                         'way/1225735844: embankment surface kept, object spikes filtered')

    def test_ramp_area_polygons(self):
        """area:highway polygons of vehicular roads touching the bridge (motorway
        links/ramps/embankments) get the same ramp rule as their centerlines:
        lifted to the polygon's inset-median DOM instead of staying flat at the
        DGM. Ground-level areas far from the bridge stay exactly at the DGM."""
        mask = hf.combined_dom_mask(self.dom, hf.load_objects(), self.dgm, self.osm)
        domf = hf.domf_grid(self.dom, self.dgm, self.osm, mask)

        def area_feature(wid):
            f = next(f for f in self.osm['features'] if f['properties'].get('osm_id') == wid)
            return f, hf.project_ring(hf.geojson_rings(f)[0])

        deck_max = max(m for m in self.deck_med if m is not None)
        _, canyon = hf.load_grid('dgm_canyon_friedenauer_bruecke')
        for wid in (1225735844, 1281760557):
            f, poly = area_feature(wid)
            props = f['properties']
            self.assertIn(props.get('area:highway'), hf.VEHICULAR)
            self.assertTrue(hf.area_is_ramp(poly, props, self.dgm, self.dom, self.bridges, dom_mask=mask),
                            f'way/{wid} area polygon must be classified as ramp')
            amed = hf.area_inset_dom_median(self.dom, poly, mask=mask)
            self.assertIsNotNone(amed)
            lifts = []
            for e, n in poly:
                a = hf.assign_height(self.dgm, self.dom, e, n, props, self.bridges, self.deck_med,
                                     poly=poly, kind='area', area_dom_med=amed, dom_mask=mask,
                                     area_ramp=True, domf_grid=domf, dgm_canyon_grid=(hf.load_grid('dgm_canyon_friedenauer_bruecke')[0], canyon))
                if hf.in_bridge_mask(e, n, self.bridges):
                    # elevated areas keep the DOM elevation EXCEPT under a bridge
                    self.assertFalse(a['on_bridge'], f'way/{wid}: vertex under the bridge must stay on the ground')
                    se, sn = hf.inset_sample_point(e, n, poly)
                    self.assertAlmostEqual(a['height'], hf.sample((hf.load_grid('dgm_canyon_friedenauer_bruecke')[0], canyon), se, sn), places=3)
                    continue
                self.assertTrue(a['on_bridge'], f'way/{wid}: ramp area vertex must be on-structure')
                self.assertLessEqual(a['height'], deck_max + hf.DECK_CLAMP + 1e-6)
                lifts.append(a['height'] - a['dgm'])
            lifts.sort()
            self.assertGreaterEqual(lifts[len(lifts) // 2], 1.0,
                                    f'way/{wid}: ramp area polygon must be elevated above the DGM like its centerline')

        f, poly = area_feature(1114964719)
        props = f['properties']
        self.assertEqual(props.get('area:highway'), 'residential')
        self.assertFalse(hf.area_is_ramp(poly, props, self.dgm, self.dom, self.bridges, dom_mask=mask),
                         'residential area far from the bridge must not be a ramp')
        for e, n in poly:
            a = hf.assign_height(self.dgm, self.dom, e, n, props, self.bridges, self.deck_med,
                                 poly=poly, kind='area', dom_mask=mask, domf_grid=domf)
            self.assertAlmostEqual(a['height'], a['dgm'], places=3,
                                   msg='ground-level area polygon stays at the DGM')

    def test_shared_vertices_no_gaps(self):
        """OSM nodes shared by adjacent objects must get identical rendered
        heights via the shared-vertex cache, so adjacent polygons have no gaps
        at shared edges. Area polygons sample at an inset point (different per
        polygon), so without the cache the two sides of a shared edge differ."""
        mask = hf.combined_dom_mask(self.dom, hf.load_objects(), self.dgm, self.osm)
        domf = hf.domf_grid(self.dom, self.dgm, self.osm, mask)
        f = next(f for f in self.osm['features'] if f['properties'].get('osm_id') == 1225735844)
        props = f['properties']
        poly = hf.project_ring(hf.geojson_rings(f)[0])
        self.assertTrue(hf.area_is_ramp(poly, props, self.dgm, self.dom, self.bridges, dom_mask=mask))
        amed = hf.area_inset_dom_median(self.dom, poly, mask=mask)
        # adjacent polygon sharing the first edge (p0, p1), sticking outwards
        p0, p1 = poly[0], poly[1]
        mx, mn = (p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2
        cx, cy = hf.polygon_centroid(poly)
        adj = [p0, p1, (mx + 2 * (mx - cx), mn + 2 * (mn - cy))]
        amed_adj = hf.area_inset_dom_median(self.dom, adj, mask=mask) or amed
        cache = {}
        for e, n in (p0, p1):
            a1 = hf.assign_height(self.dgm, self.dom, e, n, props, self.bridges, self.deck_med,
                                  poly=poly, kind='area', area_dom_med=amed, dom_mask=mask,
                                  area_ramp=True, domf_grid=domf, cache=cache)
            a2 = hf.assign_height(self.dgm, self.dom, e, n, props, self.bridges, self.deck_med,
                                  poly=adj, kind='area', area_dom_med=amed_adj, dom_mask=mask,
                                  area_ramp=True, domf_grid=domf, cache=cache)
            self.assertEqual(a1['height'], a2['height'],
                             'shared vertex must get an identical height from both adjacent polygons')
            # on-structure except under the bridge footprint (canyon ground there)
            self.assertEqual(a1['on_bridge'], not hf.in_bridge_mask(e, n, self.bridges))
        # the same shared edge NOT under the bridge must be on-structure
        edge = next((poly[i], poly[i + 1]) for i in range(len(poly) - 1)
                    if not hf.in_bridge_mask(*poly[i], self.bridges)
                    and not hf.in_bridge_mask(*poly[i + 1], self.bridges))
        e, n = edge[0]
        a1 = hf.assign_height(self.dgm, self.dom, e, n, props, self.bridges, self.deck_med,
                              poly=poly, kind='area', area_dom_med=amed, dom_mask=mask,
                              area_ramp=True, domf_grid=domf, cache=cache)
        self.assertTrue(a1['on_bridge'])

        # same for a ground-level (default-branch) vertex: shared node, two
        # different sample overrides -> one cached height
        g = next(f for f in self.osm['features']
                 if f['properties'].get('area:highway') == 'residential')
        gpoly = hf.project_ring(hf.geojson_rings(g)[0])
        ge, gn = gpoly[0]
        gcache = {}
        r1 = hf.assign_height(self.dgm, self.dom, ge, gn, g['properties'], self.bridges, self.deck_med,
                              poly=gpoly, kind='area', dom_mask=mask, domf_grid=domf, cache=gcache)
        r2 = hf.assign_height(self.dgm, self.dom, ge, gn, g['properties'], self.bridges, self.deck_med,
                              poly=[(ge + 3, gn), (ge, gn + 3), (ge + 3, gn + 3)], kind='area',
                              dom_mask=mask, domf_grid=domf, cache=gcache)
        self.assertEqual(r1['height'], r2['height'])
        self.assertAlmostEqual(r1['height'], r1['dgm'], places=3)

    def test_topdown_visibility(self):
        with open(os.path.join(RAW, 'topdown_metrics.json'), encoding='utf-8') as f:
            m = json.load(f)
        self.assertEqual(m['on_structure_buried_unclamped'], 0,
                         'on-structure vertices must be visible from above (height >= DOM - tol)')

    def test_viewer_smoke_node(self):
        import shutil
        import subprocess
        if not shutil.which('node'):
            self.skipTest('node not available')
        r = subprocess.run(['node', os.path.join(REPO, 'tools', 'smoke_viewer.mjs')],
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_html_ids_match_js(self):
        # every id looked up via getElementById in the viewer JS must exist in
        # the viewer page (heightfield.html on heightfield-parametric) - a stale
        # cached page must never null-crash main.js
        with open(os.path.join(REPO, 'heightfield.html'), encoding='utf-8') as f:
            html = f.read()
        ids = set(re.findall(r'id="([^"]+)"', html))
        for js in ('main.js', 'car.js', 'osm3d.js', 'grid.js'):
            with open(os.path.join(REPO, 'src', js), encoding='utf-8') as f:
                src = f.read()
            for el_id in re.findall(r"getElementById\('([^']+)'\)", src):
                self.assertIn(el_id, ids, f'heightfield.html is missing id="{el_id}" used by src/{js}')


class TestDomRenderMatch(unittest.TestCase):
    def test_metrics_files(self):
        for name in ('dom', 'dgm'):
            with open(os.path.join(RAW, f'{name}_match_metrics.json'), encoding='utf-8') as f:
                m = json.load(f)
            self.assertEqual(m['pixels_total'], 360000)
            with open(os.path.join(RAW, f'{name}_height_lut.json'), encoding='utf-8') as f:
                lut = json.load(f)
            self.assertGreater(len(lut['lut']), 100)

    def test_dom_match_thresholds(self):
        with open(os.path.join(RAW, 'dom_match_metrics.json'), encoding='utf-8') as f:
            m = json.load(f)
        self.assertGreaterEqual(m['exact_color_match'], 0.995)
        self.assertGreaterEqual(m['color_within_32'], 0.999)
        self.assertGreaterEqual(m['height_within_1m'], 0.5)

    def test_dgm_match_thresholds(self):
        with open(os.path.join(RAW, 'dgm_match_metrics.json'), encoding='utf-8') as f:
            m = json.load(f)
        self.assertGreaterEqual(m['exact_color_match'], 0.99)
        self.assertGreaterEqual(m['color_within_32'], 0.999)


if __name__ == '__main__':
    unittest.main()
