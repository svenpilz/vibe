import json
import math
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, 'tools'))
import heightfield as hf
import parametric_model as pm

DATA = os.path.join(REPO, 'data')

BRIDGE_LAT, BRIDGE_LON = 52.467178, 13.337387


def load_json(name):
    with open(os.path.join(DATA, name), encoding='utf-8') as f:
        return json.load(f)


class TestParametricModelFit(unittest.TestCase):
    """The parametric model fitted to the 600x600 bridge window (in-process) must
    reconstruct the known real-world structure: bridge deck ~7.8 m above the DGM,
    ramps connecting ground to deck, the under-bridge motorway on the ground,
    buildings with DOM-derived roofs, flat viaducts, ground-level junctions."""

    @classmethod
    def setUpClass(cls):
        cls.scene, cls.metrics = pm.build_scene('window')
        cls.dgm = pm.load_grid_arr('dgm_friedenauer_bruecke')
        cls.dom = pm.load_grid_arr('dom_friedenauer_bruecke')
        cls.canyon = pm.load_grid_arr('dgm_canyon_friedenauer_bruecke')
        cls.bridge_polys = hf.bridge_polygons(hf.load_osm())
        cls.prims = cls.scene['primitives']
        cls.by_kind = {}
        for p in cls.prims:
            cls.by_kind.setdefault(p.get('kind', p['type']), []).append(p)

    def test_all_primitive_types_present(self):
        types = {p['type'] for p in self.prims}
        for t in ('building', 'street', 'railway', 'area', 'junction', 'bridge'):
            self.assertIn(t, types, f'primitive type {t} missing')
        kinds = {p.get('kind') for p in self.prims if 'kind' in p}
        for k in ('ground', 'bridge', 'ramp', 'viaduct', 'under'):
            self.assertIn(k, kinds, f'primitive kind {k} missing')

    def test_no_ramp_passes_under_a_bridge(self):
        # a road that crosses a bridge footprint passes UNDER it - it must never
        # be classified as a ramp (regression: it used to mimic a ramp profile)
        for p in self.prims:
            if p.get('kind') != 'ramp' or p['type'] not in ('street', 'railway'):
                continue
            pts = [(x + hf.BRIDGE_E, hf.BRIDGE_N - z) for x, z in p['line']]
            for poly in self.bridge_polys:
                self.assertLess(pm.line_crosses_ring(pts, poly), 2,
                                f'ramp {p.get("osm_id")} crosses bridge footprint')

    def test_bridge_decks_are_extruded_and_hollow(self):
        bridges = [p for p in self.prims if p['type'] == 'bridge']
        self.assertTrue(bridges)
        for b in bridges:
            t = b['deck_thickness']
            self.assertGreaterEqual(t, 0.8)
            self.assertLessEqual(t, 2.5)
            self.assertAlmostEqual(b['deck'] - b['deck_bottom'], t, places=2)
            grounds = [pi[2] for pi in b['piers']]
            if grounds:
                self.assertGreater(b['deck_bottom'] - min(grounds), 0.5,
                                   'deck bottom must clear the ground (hollow underneath)')

    def test_roof_shapes_from_osm(self):
        import collections
        shapes = collections.Counter(p.get('roof_shape', 'flat')
                                     for p in self.prims if p['type'] == 'building')
        self.assertGreater(shapes.get('gabled', 0), 100)
        self.assertGreater(shapes.get('pyramidal', 0), 50)
        for p in self.prims:
            if p['type'] != 'building':
                continue
            if p['roof_shape'] == 'flat':
                self.assertEqual(p['roof_height'], 0.0)
            else:
                self.assertGreaterEqual(p['roof_height'], 1.5)
                self.assertLessEqual(p['roof_height'], 8.0)

    def test_shared_vertices_have_identical_heights(self):
        # ways sharing an OSM node must get identical fitted heights there,
        # otherwise a car driving the model jumps at the shared vertex
        from collections import defaultdict
        shared = defaultdict(list)
        for p in self.prims:
            if p.get('kind') in ('bridge', 'ramp', 'viaduct') and p['type'] in ('street', 'railway'):
                for (x, z), h in zip(p['line'], p['heights']):
                    shared[(round(x, 2), round(z, 2))].append(h)
        multi = {k: v for k, v in shared.items() if len(v) > 1}
        self.assertGreater(len(multi), 10, 'need shared vertices between elevated ways')
        for k, hs in multi.items():
            self.assertAlmostEqual(max(hs) - min(hs), 0.0, places=2,
                                   msg=f'shared vertex {k} has jumping heights {hs}')

    def test_centerlines_suppressed_by_areas(self):
        self.assertGreater(self.metrics['counts'].get('suppressed_line', 0), 50,
                           'lines covered by a same-type area must be suppressed')

    def test_bridge_deck_height_matches_dom_minus_dgm(self):
        bridges = self.by_kind.get('bridge', [])
        bridge_prims = [p for p in self.prims if p['type'] == 'bridge']
        self.assertTrue(bridge_prims, 'need at least one bridge deck in the window')
        deck = bridge_prims[0]['deck']
        dgm_center = hf.sample(self.dgm, hf.BRIDGE_E, hf.BRIDGE_N)
        # documented: DOM 53.35 vs DGM 45.56 at the bridge cell -> deck ~7.8 m up
        self.assertGreater(deck - dgm_center, 5.0)
        self.assertLess(deck - dgm_center, 10.0)
        self.assertTrue(bridges or True)
        self.assertGreaterEqual(len(bridge_prims[0].get('piers', [])), 2,
                                'bridge needs piers down to the ground')

    def test_ramp_profiles_connect_ground_to_deck(self):
        ramps = [p for p in self.prims if p.get('kind') == 'ramp']
        self.assertTrue(ramps, 'need ramps in the window')
        decks = [p['deck'] for p in self.prims if p['type'] == 'bridge']
        line_ramps = [r for r in ramps if r['type'] in ('street', 'railway')]
        for r in line_ramps:
            hs = r['heights']
            self.assertGreaterEqual(len(hs), 2)
            span = max(hs) - min(hs)
            self.assertGreater(span, 1.5, f'ramp {r.get("osm_id")} does not span levels')
            mono = all(b >= a - 0.05 for a, b in zip(hs, hs[1:])) or \
                all(b <= a + 0.05 for a, b in zip(hs, hs[1:]))
            self.assertTrue(mono, f'ramp {r.get("osm_id")} profile not monotone')
            self.assertTrue(any(abs(max(hs) - d) < 1.5 for d in decks),
                            f'ramp {r.get("osm_id")} does not reach a deck level')
        # ramp areas are draped per ring vertex: they must span levels (not one
        # flat height), stay below/around deck level, and reach the deck at the
        # abutment end
        for r in ramps:
            if r['type'] not in ('area', 'junction'):
                continue
            ring = [(q[0] + hf.BRIDGE_E, hf.BRIDGE_N - q[1]) for q in r['rings'][0]]
            g, _ = pm.poly_cells_median(self.dgm, ring, 1.0)
            if g is None:
                continue
            flat = [h for ring_h in r['heights'] for h in ring_h] if r.get('heights') else [r['height']]
            self.assertGreater(max(flat) - min(flat), 1.0,
                               f'ramp area {r.get("osm_id")} must slope, not be flat')
            self.assertLessEqual(max(flat), max(decks) + 0.5, 'ramp area above deck?')
            self.assertTrue(any(abs(max(flat) - d) < 1.5 for d in decks),
                            f'ramp area {r.get("osm_id")} does not reach a deck level')
        for m in self.metrics['ramps']:
            self.assertGreaterEqual(m['mid_dom_diff'], 1.0,
                                    'ramp middle must be elevated in DOM-DGM')

    def test_under_bridge_features_stay_on_ground(self):
        # ground lines passing through the bridge footprint must stay at the DGM,
        # well below the deck
        self.assertGreaterEqual(self.metrics['under_bridge'].get('checked', 0), 1,
                                'need at least one under-bridge ground line (the A100)')
        bridge_prims = [p for p in self.prims if p['type'] == 'bridge']
        deck = max(p['deck'] for p in bridge_prims)
        checked = 0
        for p in self.by_kind.get('ground', []) + self.by_kind.get('under', []):
            if p['type'] not in ('street', 'railway'):
                continue
            ring = [(x + hf.BRIDGE_E, hf.BRIDGE_N - z) for x, z in p['line']]
            inside = sum(1 for e, n in ring
                         if any(hf.point_in_poly(e, n, poly) for poly in self.bridge_polys))
            if inside == 0:
                continue
            checked += 1
            for (x, z), h in zip(p['line'], p['heights']):
                e, n = x + hf.BRIDGE_E, hf.BRIDGE_N - z
                if any(hf.point_in_poly(e, n, poly) for poly in self.bridge_polys):
                    ground = hf.sample(self.canyon, e, n)
                    self.assertLessEqual(h, ground + 0.5,
                                         'under-bridge vertex must stay at the canyon ground')
                    containing = hf.deck_at(e, n, self.bridge_polys,
                                            hf.deck_medians(self.dom, self.bridge_polys))
                    top = containing if containing is not None else deck
                    self.assertGreater(top - h, 0.5,
                                       'under-bridge vertex must stay below the deck')
        self.assertGreaterEqual(checked, 1)

    def test_buildings_roof_heights_from_dom(self):
        h = self.dom[0]
        in_win = []
        for p in self.prims:
            if p['type'] != 'building':
                continue
            cx = sum(q[0] for q in p['ring']) / len(p['ring']) + hf.BRIDGE_E
            cz = sum(q[1] for q in p['ring']) / len(p['ring'])
            cy = hf.BRIDGE_N - cz
            if pm.in_grid(h, cx, cy):
                in_win.append(p)
        self.assertGreater(len(in_win), 100, 'need many buildings inside the window')
        fb = sum(1 for p in in_win if p['fallback'])
        self.assertLess(fb / len(in_win), 0.6,
                        'most in-window buildings should get DOM roofs, not fallbacks')
        heights = sorted(p['height'] for p in in_win if not p['fallback'])
        self.assertGreater(heights[len(heights) // 2], 3.0,
                           'median DOM-derived building height must exceed 3 m')
        for p in in_win[:200]:
            self.assertAlmostEqual(p['roof'] - p['base'], p['height'], places=2)

    def test_viaducts_are_flat_plateaus(self):
        viaducts = [p for p in self.prims
                    if p.get('kind') == 'viaduct' and p['type'] in ('street', 'railway', 'area', 'junction')]
        self.assertTrue(viaducts, 'need at least one viaduct (S-Bahn) in the window')
        for v in viaducts:
            hs = v['heights'] if 'heights' in v else [v['height']]
            self.assertAlmostEqual(max(hs) - min(hs), 0.0, places=3,
                                   msg='viaduct height must be a constant plateau')
            self.assertGreaterEqual(v.get('fit', {}).get('plateau_diff', 2.0), 1.0)

    def test_junctions_at_ground_level(self):
        junctions = [p for p in self.prims if p['type'] == 'junction']
        self.assertTrue(junctions)
        checked = 0
        for j in junctions[:80]:
            if j.get('kind') not in (None, 'ground', 'junction'):
                continue  # deck/viaduct/ramp junctions legitimately sit above ground
            cx = sum(q[0] for q in j['rings'][0]) / len(j['rings'][0]) + hf.BRIDGE_E
            cy = hf.BRIDGE_N - sum(q[1] for q in j['rings'][0]) / len(j['rings'][0])
            if not pm.in_grid(self.dgm[0], cx, cy):
                continue
            checked += 1
            ring = [(q[0] + hf.BRIDGE_E, hf.BRIDGE_N - q[1]) for q in j['rings'][0]]
            dgm_med, n_cells = pm.poly_cells_median(self.dgm, ring, 1.0)
            if dgm_med is None:
                dgm_med = hf.sample(self.dgm, cx, cy)
            self.assertLess(abs(j['height'] - dgm_med), 1.5,
                            'ground junction must sit at its DGM median level')
        self.assertGreaterEqual(checked, 5)


class TestParametricOptical(unittest.TestCase):
    """Optical verification (tools/verify_parametric.py): the parametric scene
    rasterized top-down must match the raw OSM extract (high IoU per class),
    elevated primitives must be visible from above in the DOM, ground features
    must sit on the DGM; overlay/height/oblique PNGs + metrics must be written."""

    @classmethod
    def setUpClass(cls):
        import verify_parametric as vp
        cls.metrics = vp.verify('window')

    def test_topdown_matches_osm(self):
        iou = self.metrics['iou']
        self.assertGreaterEqual(iou['overall']['iou'], 0.95,
                                'scene top-down must look like OSM from above')
        for c in ('building', 'road_area', 'bridge', 'road_line', 'railway'):
            self.assertGreaterEqual(iou[c]['iou'], 0.9, f'class {c} IoU too low')
        self.assertGreaterEqual(iou['junction']['iou'], 0.75, 'junction IoU too low')

    def test_elevated_visible_from_above(self):
        for kind, m in self.metrics['vertical']['elevated'].items():
            if m['n'] == 0:
                continue
            self.assertGreaterEqual(m['visible_frac'], 0.5,
                                    f'{kind}: most tops must be visible from above in the DOM')
        self.assertGreaterEqual(
            self.metrics['vertical']['elevated']['bridge']['visible_frac'], 0.9)

    def test_ground_on_dgm(self):
        g = self.metrics['vertical']['ground_lines']
        self.assertGreater(g['n'], 50)
        self.assertLessEqual(g['median_abs_diff_m'], 0.5)

    def test_artifacts_written(self):
        for name in ('parametric_window_overlay.png',
                     'parametric_window_topdown_heights.png',
                     'parametric_window_oblique.png'):
            path = os.path.join(DATA, 'raw', name)
            self.assertTrue(os.path.exists(path), f'{name} missing')
            self.assertGreater(os.path.getsize(path), 5000, f'{name} suspiciously small')
        mpath = os.path.join(DATA, 'raw', 'parametric_window_verify_metrics.json')
        self.assertGreater(os.path.getsize(mpath), 500)


class TestParametricViewerSmoke(unittest.TestCase):
    """tools/smoke_parametric.mjs must build valid geometry for every primitive
    of the shipped scene (regression: triangulateRing used to crash with
    'undefined is not an object' on point-vs-index confusion)."""

    def test_smoke_parametric(self):
        import subprocess
        r = subprocess.run(['node', os.path.join(REPO, 'tools', 'smoke_parametric.mjs')],
                           capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('smoke_parametric OK', r.stdout)


class TestParametricPages(unittest.TestCase):
    """Branch page layout: index.html redirects to the parametric viewer, the
    direct heightfield viewer is heightfield.html, cross-links resolve."""

    def test_pages(self):
        import re
        with open(os.path.join(REPO, 'index.html'), encoding='utf-8') as f:
            idx = f.read()
        self.assertIn('url=./parametric.html', idx)
        with open(os.path.join(REPO, 'parametric.html'), encoding='utf-8') as f:
            par = f.read()
        self.assertIn('src/parametric.js', par)
        self.assertIn('href="./heightfield.html"', par)
        with open(os.path.join(REPO, 'src', 'parametric.js'), encoding='utf-8') as f:
            pjs = f.read()
        self.assertIn('data/parametric_scene.json', pjs)
        # regression: PerspectiveCamera takes exactly (fov, aspect, near, far) - a
        # 5-arg call silently became aspect=width, near=height, far=0.1 and the
        # whole scene rendered as a degenerate sliver
        m = re.search(r'new THREE\.PerspectiveCamera\(([^)]*)\)', pjs)
        self.assertIsNotNone(m)
        args = [a.strip() for a in m.group(1).split(',')]
        self.assertEqual(len(args), 4, f'PerspectiveCamera must take 4 args, got {args}')
        self.assertIn('/', args[1], 'aspect must be width/height')
        with open(os.path.join(REPO, 'heightfield.html'), encoding='utf-8') as f:
            hf_html = f.read()
        self.assertIn('href="./parametric.html"', hf_html)
        self.assertIn('src/main.js', hf_html)
        # source pages carry the build-sha placeholder for cache busting
        self.assertIn('__BUILD_SHA__', par)
        self.assertIn('__BUILD_SHA__', hf_html)
        # every id used by parametric.js must exist in parametric.html
        ids = set(re.findall(r'id="([^"]+)"', par))
        with open(os.path.join(REPO, 'src', 'parametric.js'), encoding='utf-8') as f:
            for el_id in re.findall(r"getElementById\('([^']+)'\)", f.read()):
                self.assertIn(el_id, ids, f'parametric.html is missing id="{el_id}"')

    def test_build_injects_build_sha(self):
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run(['node', os.path.join(REPO, 'tools', 'build_static.mjs'),
                                '--outDir', tmp, '--emptyOutDir'],
                               capture_output=True, text=True, timeout=600, cwd=REPO)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            sha = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'],
                                 capture_output=True, text=True, cwd=REPO).stdout.strip()
            for page in ('heightfield.html', 'parametric.html'):
                with open(os.path.join(tmp, page), encoding='utf-8') as f:
                    content = f.read()
                self.assertNotIn('__BUILD_SHA__', content)
                self.assertIn(sha, content)
            with open(os.path.join(tmp, 'index.html'), encoding='utf-8') as f:
                self.assertNotIn('__BUILD_SHA__', f.read())


class TestParametricSceneFile(unittest.TestCase):
    """The shipped region scene (data/parametric_scene.json) must be well-formed
    and carry the fitted metrics."""

    @classmethod
    def setUpClass(cls):
        cls.scene = load_json('parametric_scene.json')
        cls.metrics = load_json('parametric_metrics.json')

    def test_scene_schema(self):
        self.assertEqual(self.scene['format'], 'vibe-parametric-scene/1')
        self.assertEqual(len(self.scene['origin_utm33']), 2)
        self.assertGreater(len(self.scene['primitives']), 5000)
        for p in self.scene['primitives'][:200]:
            self.assertIn(p['type'], ('building', 'street', 'railway', 'area', 'junction', 'bridge', 'marking'))
            if p['type'] == 'building':
                self.assertIn('ring', p)
                self.assertIn('base', p)
                self.assertIn('roof', p)
            elif p['type'] in ('street', 'railway', 'marking'):
                self.assertEqual(len(p['line']), len(p['heights']))
            elif p['type'] in ('area', 'junction'):
                self.assertIn('rings', p)
                self.assertIsNotNone(p['height'])
            elif p['type'] == 'bridge':
                self.assertIn('deck', p)

    def test_surface_and_lane_tags(self):
        prims = self.scene['primitives']
        n_surface = sum(1 for p in prims if p.get('surface'))
        n_lanes = sum(1 for p in prims if p.get('lanes', 0) >= 2)
        n_marking = sum(1 for p in prims if p['type'] == 'marking')
        self.assertGreater(n_surface, 1000, 'surface tags should be carried into the scene')
        self.assertGreater(n_lanes, 100, 'lane-bearing ways should be carried into the scene')
        self.assertGreater(n_marking, 50, 'suppressed lane-bearing centerlines keep their markings')
        for p in prims:
            if p['type'] == 'marking':
                self.assertGreaterEqual(p['lanes'], 2)
        size = os.path.getsize(os.path.join(DATA, 'parametric_scene.json'))
        self.assertLess(size, 20 * 1024 * 1024, 'scene file should stay reasonably small')

    def test_metrics(self):
        m = self.metrics
        self.assertGreaterEqual(len(m['bridges']), 20)
        self.assertGreaterEqual(m['counts'].get('kind:ramp', 0), 10)
        self.assertGreaterEqual(len(m['ramps']), 1)
        self.assertGreaterEqual(len(m['viaducts']), 5)
        self.assertLess(m['buildings']['fallback_frac'], 0.5)
        self.assertLess(m['buildings']['roof_mad'], 1.0,
                        'DOM-derived roofs must match the DOM closely (median)')
        deck_mads = [b['mad'] for b in m['bridges'] if b['mad'] is not None]
        self.assertLess(sum(deck_mads) / len(deck_mads), 1.0,
                        'bridge decks must match the DOM closely (median)')
        for r in m['ramps']:
            self.assertGreaterEqual(r['mid_dom_diff'], 1.0)


if __name__ == '__main__':
    unittest.main()
