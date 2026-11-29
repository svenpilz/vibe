# OSM 3D Heightfield — Friedenauer Brücke, Berlin

Combines OpenStreetMap polygons/lines (`area:highway`, `man_made=bridge`,
`highway=*`, `railway=*`) for the **Friedenauer Brücke** area in
Berlin-Schöneberg — extended to include **S Schöneberg** and **Innsbrucker
Platz** to the north/east (OSM bbox 13.331, 52.4625 – 13.381, 52.4805) — with
Berlin's official 1 m height rasters **DGM1** and **DOM1**, to render the OSM
polygons in a 3D viewer with orbit/pan/zoom mouse controls.

Status: **implemented** — 3D viewer combining OSM polygons/lines with the DGM/DOM
grids, mouse controls, height-color mode, and an offline
verification of the rendering against the official DOM (see “Verification”).

## Parametric model (this branch: `heightfield-parametric`)

The direct per-pixel approach above needs object masks, a learned classifier and
a CNN to keep the noisy DOM in check. This branch takes the opposite route
(**plan: [docs/parametric-model.md](docs/parametric-model.md)**): a **parametric
model of 3D primitives is fitted to the OSM data, and the elevation data only
spaces/heights the primitives** — no preprocessing of the elevation rasters, no
CNN; the model itself regulates the data.

- **Primitives**: `terrain` (the DGM grid itself, the base layer), `building`
  (footprint, `base` = median DGM, `roof` = median DOM over the footprint, fallback
  `building:levels`×3 m), `street` / `railway` (centerline + width + fitted height
  profile), `junction` (single level shared with the incident streets), `bridge`
  (deck ring + deck height = median DOM + piers down to the DGM), `ramp`
  (smoothstep profile between the ground and deck levels, validated against the
  tracked DOM−DGM difference along the ramp), `viaduct` (flat elevated plateau:
  median masked DOM−DGM ≥ 1 m **and** median 3×3 DOM std < 0.8 m — tree canopy,
  lamps and masts are bumpy and never qualify).
- **Fitting** (`tools/parametric_model.py`, stdlib only): robust per-primitive
  medians over inset interior cells, with OSM lamp/tree/building cells excluded
  from DOM medians. Output: `data/parametric_scene.json` (11 300 primitives) +
  `data/parametric_metrics.json` (fit residuals). Rebuild:
  `python3 tools/parametric_model.py [region|window]`.
- **Viewer**: [parametric.html](parametric.html) renders the fitted scene —
  terrain from the DGM, building prisms, street/railway ribbons with their fitted
  profiles, area/junction slabs, bridge decks with piers. The branch root
  (**https://svenpilz.github.io/vibe/vibe-heightfield-parametric/**) redirects to
  it; the direct heightfield viewer stays available at
  `…/vibe-heightfield-parametric/heightfield.html`. Tests: `tests/test_parametric.py` checks the
  fit against the real data (deck ≈ 7.8 m above the DGM, ramps connect ground to
  deck, the A100 under the bridge stays on the ground, DOM-derived roofs,
  flat-plateau viaducts, ground-level junctions).
- **Optical verification** — `python3 tools/verify_parametric.py [window|region]`
  rasterizes the fitted scene top-down against the raw OSM extract and writes
  overlay / height-colored / oblique PNGs + IoU and DOM-visibility metrics to
  `data/raw/parametric_*_*` (window: overall IoU 0.998, buildings 0.9996, bridge
  1.0 — i.e. the scene looks like OSM from above; ground lines sit on the DGM with
  median |Δ| = 0.0 m).

## Run

```bash
python3 -m http.server 8000     # then open http://localhost:8000/
```

## Deploy (GitHub Pages)

The repo's Pages site (`build_type: workflow`, public) is served by
`.github/workflows/pages.yml` (same file as on `main`): on push to `heightfield`
it runs `npm install` + `npm run build -- --outDir ../dist/vibe-heightfield
--emptyOutDir` in a `heightfield` checkout. Our `npm run build`
(`tools/build_static.mjs`) copies the static app (`index.html`, `src/`, `data/`,
`vendor/`) into that outDir, so the app is deployed as-is at:

**https://svenpilz.github.io/vibe/vibe-heightfield/**

(All asset paths in `index.html` are relative, so the subfolder deployment works
unchanged.)

On push to `heightfield-parametric` the same workflow additionally builds that
branch into `dist/vibe-heightfield-parametric`, so this branch is published at
**https://svenpilz.github.io/vibe/vibe-heightfield-parametric/**
(root redirects to the parametric viewer `parametric.html`; the direct heightfield
viewer of this branch is `heightfield.html`).

## Top-down visibility check (DOM from above)

`tools/verify_topdown.py` checks, from above against the DOM surface, that every
on-structure OSM vertex is visible (`height ≥ robust DOM − 1 m`, where the robust
DOM is the 5×5 m window median, so lamp/tree pixels don't cause false alarms):
result in `data/raw/topdown_metrics.json` — 5142 on-structure vertices, **0
unclamped buried** (the 1 flagged vertex is an intentional flat-deck snap of a
bridge area inside its own bridge polygon). Overlay
image: `data/raw/topdown_dom_overlay.png` (DOM height colors + all OSM elements;
flagged vertices in red).

Controls (three.js `OrbitControls` with the MapControls
button mapping): **wheel zooms at the cursor, left-drag pans in the ground
plane, right-drag rotates around the point under the cursor**. Press **C**
(or tick "drive car" in the panel) to switch to a small arcade **car**
(GTA/Midtown-Madness style: W/S or ↑/↓ throttle & brake, A/D or ←/→ steer,
Space handbrake drift, wheel = chase-camera distance, chase cam with
speed-based FOV); the car follows the driving surface (deck on bridges while
already at deck level — otherwise canyon ground **under** bridges, plain DGM
**through building passages**, ramps near bridges). **C** or **Esc** switches
back to the mouse controls, which are the default. Panel: terrain toggle (off by default —
light-gray background; optional DGM / DOM / DOM-filtered / CNN-target
terrain mesh), height-color mode (official palette), area/line toggles; hover
shows DGM/DOM at the cursor when the terrain is visible.

Tests (run before every push):

```bash
python3 -m unittest discover -s tests -v
```

## Verification — how well does the rendering match the DOM?

`tools/fetch_dom_reference.py` downloads the official WMS render of the same
600×600 m window (`image/png` + paletted `image/geotiff` for the height palette)
into `data/raw/`. `tools/verify_dom_render.py` then renders **our** DOM/DGM grids
with the official palette and diffs against the reference, masked to the rendered
window (all 360 000 pixels). Current metrics (`data/raw/dom_match_metrics.json`):

| metric (DOM, masked to window) | value |
| --- | --- |
| pixels with **exact** color match vs official DOM render | **99.96 %** |
| within channel distance ≤ 32 | 99.999 % |
| mean max-channel distance | 0.005 |
| height diff vs palette-inverted reference: mean / p95 / max | 0.98 m / 1.88 m / 15.4 m |

DGM: 99.74 % exact color match, 99.92 % within 32. (Raw-value spot checks via WMS
GetFeatureInfo: DGM matches the official service to 0.000 m at sampled cells; DOM
to cm level, except a few object pixels where the Atom tile and the current WMS
layer differ in vintage.) The remaining <0.04 % DOM pixels are those vintage
differences; in the 3D view the same palette drives the height-color mode, and the
hover readout lets you compare DGM/DOM per point.

## Data (`data/`)

| File | Content |
| --- | --- |
| `osm_friedenauer_bruecke.geojson` | OSM extract, EPSG:4326, 10 093 features: 1589 `area:highway` polygons, 33 `man_made=bridge` polygons (incl. way 396510718 “Friedenauer Brücke” and the S-Bahn/road bridges around S Schöneberg), 7996 `highway=*` lines — including the motorway (A100) passing **under** the bridge in the rail cutting and the `motorway_link` ramps connecting ground level to the bridge deck — plus 453 `railway=*` features — only `rail`/`light_rail`/`tram` are rendered (dark ballast ribbons, 2–3 m wide; `platform_edge`/`disused`/… are skipped) |
| `osm_friedenauer_bruecke.meta.json` | Extract metadata; bridge center in WGS84 and UTM33 (387056.77 E / 5814300.79 N) |
| `osm_objects_friedenauer_bruecke.geojson` | 8186 OSM point/line objects that appear in the DOM: 2397 `highway=street_lamp`, 5784 `natural=tree`, 5 `natural=tree_row` — used to **mask DOM cells** (see below) |
| `osm_buildings_friedenauer_bruecke.geojson` | 4742 OSM building polygons from the raw bbox XML (`tools/extract_buildings.py`): plain `building` ways **plus 478 `building:part` ways** spatially linked to their parent building (136 parents marked `has_parts`) — ground-layer cutouts + extruded buildings with DOM-derived roof heights (incl. `tunnel=building_passage` cutouts); buildings with parts render as one prism per part |
| `dgm_friedenauer_bruecke.json` + `.bin` | DGM1 grid, 600×600 cells @ 1 m, EPSG:25833, window origin (386757, 5814001), float32 LE row-major (row 0 = south), heights in m (DHHN2016) |
| `dom_friedenauer_bruecke.json` + `.bin` | DOM1 grid, same window/format |
| `dgm_canyon_friedenauer_bruecke.json` + `.bin` | DGM1 with the bridge-occluded hole masked and interpolated along the covered-features (motorway) tangent (`tools/harmonize_ground.py`; the raw DGM has dune artifacts under bridges) — used for the ground layer and under-bridge features |
| `dgm_osm_region.json` + `.bin`, `dom_osm_region.json` + `.bin` | DGM1/DOM1 for the **whole OSM data region** (3443×2080 cells @ 1 m, origin 386610/5813713, covering the OSM bbox incl. S Schöneberg + Innsbrucker Platz, `tools/fetch_height_region.py`), 100% tile coverage — the viewer renders from these region grids |
| `dgm_canyon_osm_region.*`, `protected_mask_osm_region.*`, `vegetation_mask_osm_region.*`, `dom_object_mask_osm_region.*`, `dom_cnn_height_osm_region.*`, `dom_train_target_osm_region.*` | the **whole filter/CNN pipeline run on the region grids** (tools called with the `region` arg): canyon-filled DGM, protected/vegetation/learned masks, CNN filtered-DOM grid and training-target grid, all region-sized — so the filtered DOM (not the raw DGM) drives elevations over the whole scene |
| `dgm_canyon_friedenauer_bruecke.*`, `protected_mask.*`, `vegetation_mask.*`, `dom_object_mask.*`, `dom_cnn_height.*`, `dom_train_target.*` | same pipeline on the 600×600 bridge window (kept for the offline tests/stress checks) |
| `raw/` | Unfiltered OSM bbox XML, filtered OSM XML, Atom feed snapshots (provenance) |

Sources and licenses:

- OSM: `https://api.openstreetmap.org/api/0.6/map?bbox=13.331,52.4625,13.381,52.4805` (fetched as 4 sub-bboxes and merged — the map endpoint caps at 50 000 nodes per request; `tools/fetch_osm.py --refresh`) — © OpenStreetMap contributors, [ODbL](https://opendatacommons.org/licenses/odbl/1-0/).
- DGM1/DOM1: Geoportal Berlin (GDI) INSPIRE download service (Atom), tiles `DGM1_386_5814.zip` / `DOM1_386_5814.zip` from `https://gdi.berlin.de/data/dgm1/atom/0.atom` and `https://gdi.berlin.de/data/dom/atom/0.atom`, distributed as 2 km × 2 km XYZ tiles (`Rechtswert Hochwert Höhe`, 1 m grid, pixel centers at .5 offsets, EPSG:25833, DHHN2016) — [dl-de/by-2.0](https://www.govdata.de/dl-de/by-2-0), © Geoportal Berlin.

Re-fetch everything (stdlib only):

```bash
python3 tools/fetch_osm.py --refresh  # OSM API (tiled on the 50k-node cap) -> data/raw + data/*.geojson
python3 tools/fetch_height.py         # GDI Atom feeds -> 2 km tiles -> cropped 600x600 grids -> data/*.bin/.json
python3 tools/fetch_height_region.py  # same tiles, whole OSM region -> data/*_osm_region.{bin,json}
python3 tools/harmonize_ground.py dgm_osm_region dgm_canyon_osm_region  # mask bridge areas + orthogonal-interp under-bridge fill -> data/dgm_canyon_osm_region_*
python3 tools/extract_buildings.py    # raw bbox XML -> data/osm_buildings_*.geojson (incl. building:part)
# filter/CNN pipeline: default = 600x600 window, "region" = whole OSM region (what the viewer loads)
python3 tools/build_protected_mask.py region && python3 tools/learn_dom_mask.py region \
  && python3 tools/learn_cnn_height.py region
```

## DGM vs DOM

- **DGM (Digitales Geländemodell, terrain model)**: height of the *bare earth* —
  ground surface **without** vegetation, buildings and other objects. Under the
  Friedenauer Brücke it shows the terrain/canal bed below the deck.
- **DOM (Digitales Oberflächenmodell, surface model)**: height of the *topmost
  surface* — terrain **plus** all natural and man-made objects (trees, buildings,
  and here the **bridge deck**). Berlin also publishes a bDOM (image-based DOM);
  we use the ALS-based DOM1.
- Consequently `DOM − DGM` = object height above ground. In our window the mean
  difference is ≈ +7.6 m (buildings/vegetation), and at the bridge cell
  (col 299, row 299) DOM = 53.35 m vs DGM = 45.56 m → the deck sits ≈ 7.8 m above
  the ground. That difference is exactly what the 3D rendering exploits: bridge
  polygons are lifted to the DOM surface, everything else lies on the DGM terrain.

## Plan (implemented): combining OSM polygons with the pixel-wise elevation data

1. **Common metric CRS.** Project the WGS84 GeoJSON coordinates to EPSG:25833
   (UTM 33N) — the CRS of the DGM/DOM grids — with the same formulas as
   `tools/utm.py` (ported to JS), then rebase all coordinates to a local origin at
   the bridge (≈ 387057 / 5814301) so float32 rendering stays precise. Scene axes
   follow the right-handed GIS convention **x = east, y = up, z = −north**, so a
   top-down view with north up shows east to the right (not mirrored); the hover
   readout converts back to UTM.
2. **Pixel-wise sampling.** The rasters are 1 m grids stored as float32
   (`value[row * ncols + col]`, cell center at `origin + (col+0.5, row+0.5)`).
   For every polygon vertex — and edge points densified to ≈ 2 m spacing — sample
   the grids **bilinearly**.
3. **Height assignment rule — per vertex. The DOM is noisy (street lamps, trees),
   so it is used as little as possible — only where a bridge/structure actually is,
   and always through medians, never raw pixels.** A vertex is *on a structure* if:
   - the feature is `man_made=bridge` or tagged `bridge=yes`, **or**
   - it lies within the 2D `man_made=bridge` polygon (+2 m buffer) **and** has
     `layer=1` — everything on the bridge snaps to the **deck median** of the
     containing bridge polygon, **or**
   - it is a **line** of a vehicular road (`motorway`…`unclassified`, incl. links)
     that **actually touches the bridge** (some vertex within 20 m of a bridge
     outline; negative `layer` excluded) **and** lies within 120 m of a bridge
     outline **and** the **5×5 m window-median DOM** minus DGM ≥ 2 m — this lifts
     the `motorway_link` ramps connecting to the bridge. The touch requirement keeps
     the halo robust: ground streets merely *near* the bridge (e.g. Beckerstraße,
     ≥ 48 m away) are never lifted by buildings/embankment pixels in the DOM.
   - it is an **area polygon** that is visibly elevated in the masked DOM
     **anywhere in the scene** — not just ramps near the bridge: viaducts that
     are not tagged as bridges (e.g. way/1281699603, median DOM−DGM ≈ 6.4 m),
     embankments (way/1225735844), motorway-link areas. The test is
     `area_on_dom` / `areaOnDom` (= `area_elevated`: median masked DOM−DGM ≥ 1 m
     AND median 3×3 local DOM std < 0.8 m, i.e. a flat plateau, not tree canopy;
     building-footprint cells excluded so a building overlapping the road cannot
     lift it; vehicular `area:highway` or railway areas). **EXCEPT under a
     bridge**: if most of the polygon lies inside a bridge footprint the DOM
     there shows the deck, so the area stays on the canyon-filled ground — and
     per vertex, any area vertex inside the bridge footprint (that is not the
     bridge/`layer=1` itself) is not lifted either. Such areas get their
     **inset-median DOM** (computed excluding object cells and under-bridge
     cells), so the polygons match their centerlines/viaduct instead of staying
     flat at the DGM.
   Heights: on-structure **areas** get the **inset-median DOM** of their own polygon
   (computed only for bridge/`layer=1` areas), bridge/`layer=1` vertices get the
   containing bridge's **deck median** (median DOM over cell centers ≥ 2 m inside the
   bridge polygon; falls back to the local 5×5 m window median for very narrow
   bridges), ramp **lines** get the clamped **5×5 m window median** at the vertex —
   a 25-cell median ignores isolated lamp/tree pixels. On top of the medians, DOM
   cells covered by OSM **street lamps** (2 m radius) and **trees** (crown diameter
   from `diameter`/`width` tags, else 3 m, capped at 8 m; `tree_row` lines masked
   along the line) are **excluded entirely** from all DOM aggregations
   (`buildDomMask` over `osm_objects_friedenauer_bruecke.geojson`, 10,703 cells
   masked), so objects known to OSM can never lift a surface. On top of that, a
   **learned object mask** (`tools/learn_dom_mask.py`, needs numpy+sklearn):
   a random forest over 7×7 m DOM-window features (DOM−DGM, Laplacian, window
   std/range, radial height correlation, structure-tensor anisotropy, max
   gradient) trained on **residential areas, where the DGM is the ground truth**:
   cells on residential roads (areas + 3 m-buffered lines) with DOM−DGM ≥ 2 m
   are positive "object spike" (trees/lamps/cars overhanging the road), cells
   with DOM−DGM < 1 m are negative "kept ground"; building footprints are added
   as negatives (kept flat-topped plateaus with sharp feature edges, like
   embankments); protected surfaces (bridges/ramps) are excluded from training
   so the model must keep them by generalization. The **best model is chosen by
   5-fold CV AUC** among logistic regression, random forest (7×7 m window
   features) and a small **numpy CNN** (conv3x3(8)→maxpool→conv3x3(8)→MLP on raw
   9×9×2 patches of DOM−DGM and local std): logreg 1.0000, rf 1.0000, cnn 0.9944
   → logreg shipped. It predicts an object mask for all elevated cells
   (`data/dom_object_mask.bin`, 113k cells). **Protected surfaces are never
   masked** (`protected_surface_mask` in `tools/heightfield.py`): bridge decks,
   `layer=1` areas, elevated road areas (median of masked DOM−DGM ≥ 1 m **and**
   median 3×3 local std < 0.8 m — real ramps/embankments are flat plateaus,
   tree canopy is bumpy), buildings, and 7 m buffers around ramp lines — there
   the DOM is the annotation we keep. Ramp-line buffer cells are only protected
   where the local surface is genuinely elevated AND flat (3×3 median of
   DOM−DGM ≥ 1 m and local std < 0.8 m), so a buffer reaching onto neighboring
   ground (e.g. residential way/1116382306) does not protect parked-car spikes
   there — the CNN target and the DOM-filtered grid stay at the DGM on it. Exception: **object spikes standing ON a
   protected surface** (lamps/trees/masts on a deck or embankment) are detected
   by `protected_surface_spikes` (cell ≥ 2 m above the local 9×9 m median of the
   protected surface, buildings excluded) and flattened to that median, so
   e.g. the parking way/949520998 and the traffic island way/1034305118 on the
   deck render spike-free while the deck/embankment itself (way/1225735844)
   stays elevated. The viewer ORs all masks **plus a
   catch-all**: any cell ≥ 2 m above the DGM outside protected surfaces is an
   object spike and masked. The geometric mask also grows **DOM-derived tree
   crowns** (elevated cells within 14 m of a mapped tree, cap) and **vegetation
   landuse polygons** (gardens/scrub/parks from the raw OSM XML,
   `data/vegetation_mask.bin`), never touching protected surfaces. Open
   pretrained alternatives researched: nDSM raster segmentation models exist
   (e.g. Hugging Face `mvdelibas/ndsm-building-vegetation-seg-yolo11s`,
   YOLO11-seg on height-above-ground rasters — closest fit for 1 m DOM rasters),
   plus DeepDEM (DSM→DTM), OpenPointClass / IGN FRACTAL-Myria3D (point clouds).
   Our small tabular classifier was preferred: labels come from our own OSM
   extract, it runs offline, and ships as a plain bitmap.
   **Goal & stress test.** The filtered DOM should look like *DGM + buildings +
   ramps/embankments/bridges* — i.e. DOM minus trees/lamps/masts (and cars), so
   in residential areas it looks as if you just added buildings. Verified on
   **residential roads** (`tools/verify_residential.py` →
   `data/raw/residential_metrics.json`, guarded by `test_residential_filter_stress`
   in the test suite): on 24,548 ground-level residential cells (annotated
   surfaces already excluded) the unmasked DOM matches the DGM with median
   0.02 m, p95 1.27 m; after filtering, |filtered DOM−DGM| median 0.00 m,
   p95 = 1.02 m, max 2.76 m (the 45.4 % masked cells are the object spikes,
   median 9.98 m above the DGM).
   **Buildings are kept**: 0.03 % of 89,461 building cells masked, unmasked
   building cells sit at median 18.4 m DOM−DGM (98.1 % > 3 m).
   **Validation areas** (`test_protected_area_validation`): way/949520998
   (parking, layer=1) and way/1034305118 (traffic island, layer=1) on the deck
   must have **no spikes** above their own surface in the final elevation grid
   (every raw on-deck spike is masked); the embankment way/1225735844 must stay
   elevated (median 2.49 m above the DGM) and spike-free.
   **DOM → CNN → filtered elevations.** `tools/learn_cnn_height.py` trains a **deep
   numpy CNN regressor** — conv3x3(8)→conv3x3(8)→maxpool2→conv3x3(8)→dense16→dense8→dense1
   on 11×11 m patches of (DOM−DGM, local std), target = height above DGM (0 on ground,
   spike-cleaned DOM−DGM on protected surfaces, roof height on buildings); it is
   trained **only on residential areas + building footprints** (24k cells) —
   ramps/bridges are held out and kept by the protected-surface rule at write time.
   **Hyperparameter search** (3-fold CV, validation on residential ground *excluding
   the bridge area*): lr {0.01, 0.02, 0.05}, batch {128, 256}, epochs {8…28},
   wider nets (16/16/16, 32/32), larger first conv (k1=5, win 13/15), 48k samples —
   **lr 0.01, 28 epochs, batch 256 won**: CV RMSE 1.74 m (baseline lr 0.02: 2.04 m;
   lr 0.05 and 48k samples diverged). At write time the combined object mask is
   applied off protected surfaces (masked cells fall back to the DGM), on protected
   surfaces the spike-cleaned DOM is used, and off protected surfaces the CNN
   prediction is clamped to ±1 m around the DGM (the target there is exactly 0 —
   this removes structure bleed at protected-area edges). Ships
   `data/dom_cnn_height.bin` (float32 grid, CV RMSE 1.74 m; on residential ground
   RMSE 0.12 m, max 1.0 m; buildings RMSE 0.0; held-out ramps/bridges raw CNN
   RMSE 1.26 m) plus
   `data/dom_train_target.bin` (the absolute training-target grid, shown by the
   `domt` terrain radio). The same pipeline is run **region-wide**
   (`*_osm_region.*` outputs, tools called with the `region` arg), and the viewer
   loads those: the `domf` terrain and the OSM default elevations use the
   **region-wide CNN filtered-DOM grid** (`dom_cnn_height_osm_region`) over the
   whole scene — not the raw DGM outside the bridge window. For the region run the
   CNN is **trained only on the original 600×600 window** (the labeled detail
   area; rows 288..888, cols 147..747 of the region grid) and then applied to all
   7.1 M region cells **tile-wise in overlapping 256×256 tiles with a 5-cell halo**
   (patches gathered from sliding-window views, so tile edges see full context —
   no quality trade, bounded memory). Region metrics: CV RMSE 1.91 m, residential
   ground RMSE 0.20 m (region-wide, i.e. generalized outside the training window),
   buildings RMSE 0.0, held-out ramps/bridges raw CNN RMSE 2.13 m. The 7×7 m
   tabular features are computed with O(N) scipy filters instead of sliding-window
   temporaries (a full-grid window temporary would be GBs on the region grid;
   verified numerically identical on the window).
   DGM and DOM have **zero offset**: identical grid (600×600 @ 1 m, origin
   386757/5814001, EPSG:25833) and identical vertical datum (DHHN2016), so per-cell
   DOM−DGM is a true height difference. All heights are clamped to
   `[DGM, maxDeckMedian + 3 m]`. The rendered mesh keeps the **original OSM
   vertices, unmodified and in order** (vertex→height 1:1). All other vertices get the
   **filtered DOM** (`domf`: strictly the DGM everywhere except protected surfaces,
   where it is the spike-cleaned DOM — i.e. a DGM annotated by the DOM for
   structures only, without lamps/trees standing on them)
   sampled at the vertex (2 m inset for polygons) — so residential roads render
   exactly flat at the DGM, while embankments/bridges follow the DOM. Exception:
   inside the bridge footprint (without `layer=1`) and for negative `layer` the
   **DGM** stays authoritative, so the motorway passing *under* the bridge renders
   at ground level.
   **Safety margin against height jumps**: for polygon vertices the elevation is
   sampled at a point pulled ~2 m toward the polygon interior (verified inside,
   halving fallback) instead of exactly at the boundary vertex, so neighboring
   objects' cells can't bleed in through bilinear sampling. Line vertices sample
   at their original position.
   **Shared vertices stay shared**: heights are cached per true vertex position +
   structure class (in the viewer's assigner and in `assign_height(cache=...)`),
   so OSM nodes shared by adjacent polygons/lines render at identical positions —
   adjacent road areas have no gaps/cracks along shared edges even though each
   polygon samples at its own inset point. Ground and on-structure vertices are
   cached separately (a deck edge is a real step, not a gap).
   Bridge polygons additionally get side walls extruded from the deck (DOM) down
   to local **DGM** → a real 3D bridge over the cutting.
   **Virtual ground layer + extruded buildings** (checkbox *ground layer +
   extruded buildings*, on by default; hidden when a terrain radio view is
   active): a grass-green placeholder mesh over the whole region built **from the
   DOM-filtered (CNN) grid itself** (not a min with the DGM), with a 3×3 minimum
   filter, minus 0.15 m. The ground level therefore uses the **DOM-filtered
   elevation everywhere — including elevated surfaces, so viaducts/ramps/
   embankments are visible in the ground layer — except under bridge
   footprints**, where the **canyon-filled (interpolated) DGM** is used instead
   of the deck (the viewer overwrites the bridge-footprint cells of the `domf`
   grid with the canyon DGM before building the ground mesh). On cells of
   **road areas that are neither on nor below a bridge** the ground is pinned
   to the DOM-filtered level (the per-feature clamp and the 3\u00d73 min filter
   may not pull it lower): a ground-level road area on a slope — e.g. the
   `motorway_link` way/344256561 or the area by way/133988508 — must never look
   like a ramp; only ramps connected to bridges (and viaducts) are elevated in
   the ground layer. The
   **canyon-filled DGM** (`data/dgm_canyon_*.` window + region variant,
   `tools/harmonize_ground.py`) — a 2D masked interpolation: the **bridge area
   is masked** in the elevation field (polygon + 2 m buffer, the same mask the
   viewer uses for under-bridge features and for the ground-layer overwrite;
   the raw DGM there carries dune artifacts) and the hole is **interpolated
   along the motorway/cut direction** (see above). The bridge polygon
   **only defines the mask**; the hole is interpolated **along the motorway/cut direction** —
   the representative tangent of all rails/highways covered by the bridge polygon (line points
   inside the polygon, any layer; `bridge_tangent`: length-weighted mean of the per-line covered
   directions, fallback: extreme covered points on the polygon's PCA axis, then the PCA axis)
   **or its perpendicular, whichever has the lower bank median at the hole ends** (the cut floor,
   not the deck/ramp) — so the stencil is 1D along the motorway tangent (TWIN=0); diagonal for L-shaped/rectangular polygons); per 1 m bin across the bridge, occluded cells are linearly
   interpolated along the motorway-tangent axis between the valid non-occluded cells
   (`np.interp` uses only the nearest bank cells per side, so distant low ground
   like the Teltow canal ~1.3 km away cannot cut a trench). Boundary values:
   by default the bank value is the **ground (minimum) within an EPS = 6 m
   advance window beyond the hole edge along the integration direction**, so
   cells aligned with the bridge edge (dune artifacts) are skipped without
   overshooting sloped rims (which would recreate a dune under the bridge);
   where the hole edge touches a **ramp area** (OSM ramp detection), the value
   **on the bridge boundary** is used instead so the ramp stays connected to
   the bridge. Then 60 diffusion
   iterations inside the mask only (rim fixed) smooth the fill along the bin
   axis. Under bridges the ground is therefore the smooth continuation of the
   terrain on both sides — following the cut the road/tracks below run in — not
   the deck and not a filled trench (guarded by `test_no_trench_under_bridge` and
   `test_region_under_bridge_orthogonal_interp`).
   OSM features under the bridge footprint also sample the canyon-filled DGM. The
   ground layer is always the lowest surface (OSM features sit ≥ 0.3 m above their
   assigned height), so it never occludes features and never z-fights. OSM building footprints
   (`data/osm_buildings_friedenauer_bruecke.geojson`, 4742 ways from the raw bbox
   XML via `tools/extract_buildings.py`, incl. `building:part` ways) are **cut out**
   of the ground mesh (cell centers inside a footprint are dropped) and rendered
   as **extruded prisms**: roof at the median DOM over the footprint (inset 2 m,
   object mask applied) — i.e. building heights come **from the elevation data,
   not from levels** — walls down to the local DGM. Buildings crossed by a
   `tunnel=building_passage` way get an additional **passage cutout**: the
   footprint is split along the way tangent, the walls on the cut edges stop at
   the passage height, and a lintel over the corridor carries the roof (its
   underside is the passage ceiling) — so the way visibly passes through the
   building at ground level (e.g. way/264721657 "Ceciliengärten" through
   building 118432715). Buildings that have
   `building:part` ways render as **one prism per part** (each with its own DOM
   roof height); the cutout covers **all** building footprints — including
   `has_parts` parents, whose parts need not tile the whole parent (e.g.
   way/118555610), otherwise the ground slab at the DOM roof height would
   cover the building. If a
   footprint maps to **ground level in the DOM** (< 3 m above the DGM base), the
   building was built after the DOM was captured — then a heuristic height from
   OSM `building:levels` (`levels×3 m`, else the `height` tag, else 3 levels =
   9 m) is used instead (`roofHeightWithFallback` in `src/osm3d.js`).
   Height-limited outbuildings are handled like **one-level buildings** with
   researched typical heights instead of the 9 m default: `building=garage(s)`
   ≈ **3 m** (prefab garages 2.46–3.5 m; permitted-development overall max 3 m
   flat roof / eaves ≤ 2.5 m), `building=shed` ≈ **2.5 m** (typical garden-shed
   ridge 2–2.5 m, 2.5 m planning cap), bus shelters (`amenity=shelter` /
   `shelter_type=public_transport`) ≈ **2.5 m** (regulatory minimum headroom
   2.2 m under the eaves, roof ≈ 2.4–2.5 m). Validated
   against OSM `building:levels` (`levels×3 m` underestimates by ~5 m median
   since it misses roofs/attics; the DOM height is the measured value — see
   `test_building_heights_from_elevation_data`).
4. **Meshing (three.js).** Polygons → `THREE.Shape` → triangulated top face with
   per-vertex z + wall quads for bridges. `highway=*` lines → thin ribbons along
   the line at the per-vertex sampled height. The DGM grid becomes a displaced
   terrain mesh (600×600 cells) with simple hillshade vertex colors; hidden by
   default (generic background), a toggle switches it between DGM and DOM. Draw
   order by OSM `layer` tag
   (bridge `layer=1` last/on top); ground surfaces get a +0.1 m offset to avoid
   z-fighting with the terrain.
5. **Window/edge robustness.** The region raster grids (3443×2080 m around the
   OSM bbox) are authoritative: sample coordinates are clamped into the grid (no
   out-of-bounds), sampling is bilinear with the pixel-center convention, and nodata
   falls back nearest-valid-corner → spiral nearest-valid → the other model → grid
   min. Features fully outside the grids are kept in the data but not rendered.
   The 600×600 m bridge window grids (`*_friedenauer_bruecke.*`) remain for the
   offline mask/CNN pipeline and tests.
6. **Deduplication.** Some OSM ways map the *same* polygon twice (e.g. a residential
   area as two ways sharing 87/88 nodes, or a traffic island with the exact ring of the
   road). `dedupeAreas` drops an area polygon whose outer ring shares ≥ 90 % of its
   points (min 8) with an already-kept ring — 69 of 1622 area polygons in the whole
   scene — so coincident polygons no longer z-fight/double at ground level. Bridge
   polygons are never dropped.
7. **Viewer.** Static page (no build step), three.js vendored locally.
   **Mouse controls**: three.js `OrbitControls` with the
   MapControls button mapping (`LEFT: PAN, RIGHT: ROTATE`,
   `screenSpacePanning = false`, `zoomToCursor = true`) — the wheel zooms at
   the cursor, left-drag pans in the ground plane, right-drag orbits around
   the point under the cursor (a raycast on right-button-down sets the orbit
   target); middle-drag dollies. **Car mode (default off, toggle with C)**:
   `src/car.js` builds a primitive car and runs an arcade `CarSim`
   (velocity-vector model with grip/handbrake drift); the chase camera
   follows behind the car, wheels spin/steer, and the car's height, pitch and
   roll come from the same driving-surface rule the renderer uses
   (`driveSurfaceHeight` in `src/osm3d.js`, called by `driveHeightAt` in
   `src/main.js`): deck median inside bridge polygons only while the car is
   already at deck level (at ground level under a bridge it drives on the
   canyon-filled DGM), plain DGM inside `tunnel=building_passage` corridors
   (the filtered DOM there is the roof), filtered DOM elsewhere, and elevated
   masked DOM on ramps within 120 m of a bridge outline (never under bridges,
   through passages or over buildings). Terrain radio: off /
   DGM / DOM / **DOM filtered (CNN elevations)** / **CNN training target** —
   the filtered views show the cleaned surface in height colors (filtered cells
   are filled with the ground-level elevation, not black): `domf` is the
   region-wide CNN output grid `data/dom_cnn_height_osm_region.bin`
   (DOM → CNN → filtered elevations, see below), `domt` is the
   region-wide regression target grid `data/dom_train_target_osm_region.bin`
   (DGM + spike-cleaned DOM on protected surfaces).
   **Only potentially visible features are rendered** (`renderable()` in
   `src/osm3d.js`): skip `tunnel=*` except `no` and `building_passage`, skip
   `access=private` (225 tunnel features in the current extract, 157 of them
   `building_passage`), skip `railway` values other than
   `rail`/`light_rail`/`tram`, skip `highway=service`, and skip `highway=footway`
   without a `footway=*` tag (`building_passage` ways bypass the service/footway
   skips). `tunnel=building_passage` ways pass **through a building at ground
   level**: they render on the DGM (the filtered DOM on the footprint is the
   roof, so they always take the ground), and every building they cross gets a
   **passage cutout** starting at ground level, running along the way tangent,
   up to the passage height (`height` tag, else a numeric `maxheight` + 0.5 m,
   else 3.5 m) with the way's width (`width` tag, else its road-class width) —
   see `passageCutouts`/`buildBuildingGeometry` in `src/osm3d.js`; the ground
   layer keeps the corridor at ground level so the passage floor is solid.
   Feature meshes are additionally **frustum-culled**
   on camera moves (bounding-sphere test, throttled). The top dialog is a
   collapsible `<details>` panel, **collapsed by default**. OSM surfaces use an
   **unlit** material (`MeshBasicMaterial`, so bridge walls don't shade into a
   fake "shadow") with a procedural **asphalt texture** (world-anchored UVs,
   4 m repeat, high-contrast noise, multiplied with the per-class vertex
   colors) so height differences read by perspective.
8. **Data flow.** `index.html` fetches `data/*.geojson`, `data/*.json` + `.bin` at
   runtime; polygons/lines and rasters are combined in the browser.
9. **Performance.** Elevation scans that aggregate grid cells per polygon
   (bridge deck medians, per-area inset DOM medians) are limited to the
   polygon's bounding box instead of the full grid: ~35 s → ~0.6 s
   for all areas in the browser (measured with node). The terrain and ground
   meshes are decimated to every 2nd cell when the grid exceeds 1 M cells
   (the 3443×2080 region grids), keeping the meshes at ~1.8 M vertices.

## Layout

```
index.html            app entry (static)
src/main.js           data loading / viewer / car-mode chase camera
src/car.js            drivable car mesh + arcade driving simulation
src/osm3d.js          OSM geometry building + height assignment (JS mirror of tools/heightfield.py)
src/grid.js           grid loading / bilinear sampling / height-color LUT
src/utm.js            WGS84 -> UTM33 (JS port of tools/utm.py)
vendor/               vendored three.js + OrbitControls addon
tools/                offline pipeline + verification scripts (fetch_* need network;
                      learn_* need numpy/scipy/sklearn); heightfield.py is the shared
                      geometry/height library, smoke_viewer.mjs smoke-tests src/ in node
tests/                test_data.py + test_render.py (unittest; run before every push)
data/                 staged datasets (+ raw/ provenance)
```
