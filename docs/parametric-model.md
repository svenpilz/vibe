# Parametric 3D model fitted to OSM + DGM/DOM (plan)

Branch `heightfield-parametric`. Motivation: the `heightfield` branch renders OSM
geometry directly onto pixel-wise elevation data. That works only because a stack
of heuristics (object masks, a learned classifier, a CNN, protected-surface rules)
keeps the noisy DOM in check. The parametric approach turns this around: **a model
with explicit 3D primitives is fitted to the OSM data, and the elevation data only
spaces/heights the primitives**. The model itself regulates the data — no CNN, no
pre-filtering of the DOM, no preprocessing pipeline. The DGM is the base layer and
is taken as-is; the DOM is only ever read through robust per-primitive statistics
(medians over inset interior cells), so lamps/trees/cars (isolated spikes) can
never move a fitted parameter.

## Data inputs (already in `data/`, no new preprocessing)

- `osm_friedenauer_bruecke.geojson` — OSM lines/areas (EPSG:4326).
- `osm_buildings_friedenauer_bruecke.geojson` — building + `building:part` footprints.
- `osm_objects_friedenauer_bruecke.geojson` — OSM point objects (lamps, trees) used
  **only** to exclude their cells from DOM medians (this is OSM data, not a filter
  on the elevation rasters).
- `dgm_osm_region.*` / `dom_osm_region.*` — DGM1/DOM1, 1 m, EPSG:25833, DHHN2016,
  same grid ⇒ per-cell `DOM − DGM` is a true height-above-ground.
- `dgm_canyon_osm_region.*` — DGM with bridge-occluded cells interpolated (used only
  for features *under* a bridge deck).

## Model: primitives and parameters

Scene coordinates: local metric frame at the bridge, x = east, z = −north,
y = up (same convention as `src/osm3d.js`), origin stored in the scene file.

| Primitive | Geometry (from OSM) | Fitted parameters (from elevation data) |
|---|---|---|
| `terrain` | — (the DGM grid itself is the base layer) | none — DGM is authoritative at ground level |
| `building` | footprint ring (incl. `building:part`) | `base` = median DGM over footprint (1 m inset); `roof` = median DOM over footprint (1 m inset, object cells excluded); `height` = roof − base, fallback `building:levels`×3 m + `height` tag when DOM−DGM < 3 m (building newer than the DOM) |
| `street` | centerline polyline of a `highway=*` way, or the outline of an `area:highway` polygon | `width` (tag, else measured), `layer`, and a **height profile** h(s): per-vertex DGM on the ground; constant deck level on bridges; smoothstep ramp profile between two levels on ramps |
| `junction` | `area:highway=junction` / `junction=*` polygon | single `height` = level shared by the incident streets at the junction boundary (DGM median, or the deck level when the junction is on a bridge) |
| `railway` | `railway=rail/light_rail/tram` line | ballast width (2–3 m), height profile like a street; viaducts get a constant plateau height |
| `bridge` | `man_made=bridge` deck ring | `deck` = median DOM over deck ≥ 2 m inside (object cells excluded, 5×5 fallback for narrow decks); `piers`: positions along the deck outline every ~15 m with `ground` = DGM there; `clearance` = deck − ground per pier |
| `ramp` | vehicular `motorway_link`/road line or area that touches a bridge (≤ 20 m) and shows DOM−DGM ≥ 2 m (5×5 median) within 120 m | profile h(s) = smoothstep between the two endpoint levels (bridge end = deck height, other end = DGM); the **DOM−DGM difference is tracked per sample** and must stay ≥ 1 m over the middle of the ramp (validation, not filtering) |
| `viaduct` | line/area *not* tagged as bridge whose masked DOM−DGM is a flat plateau (median ≥ 1 m, local 3×3 std < 0.8 m, building cells excluded) | constant `height` = DGM + plateau (median DOM−DGM along the structure) |

The key structural idea: **height levels, not per-pixel heights**. Every connected
road/rail feature is assigned one of a small set of levels — ground (DGM), a bridge
deck level, a viaduct plateau, or a ramp interpolating between two levels.
Features under a bridge (inside the deck footprint, `layer` ≤ 0, not ramp-connected)
are pinned to the canyon-filled DGM. This is what makes ramps and viaducts tractable:
they are the primitives where DOM−DGM spans multiple levels, and the model tracks
that difference explicitly as `height − dgm` per primitive instead of trusting
individual DOM pixels.

## Fitting procedure (`tools/parametric_model.py`, stdlib only)

1. Load OSM + DGM/DOM region grids (as `array('f')`, 28 MB each) and the OSM
   lamp/tree point objects → object-exclusion mask (OSM-derived only).
2. Extract primitives from OSM: buildings (with parts), bridge decks, junction
   areas, other `area:highway` areas, highway lines, railway lines (same
   renderability filter as the viewer: no tunnels/private, rail classes only).
3. Fit deck levels: per bridge polygon, median DOM over interior cells ≥ 2 m
   inside, excluding object cells.
4. Classify every line/area into ground / bridge / ramp / viaduct with the rules
   above and fit its height profile (per-vertex DGM, constant level, or smoothstep
   ramp). Junction areas take the level of their incident streets.
5. Fit buildings: base/roof medians as above.
6. Emit `data/parametric_scene.json` (primitives with fitted parameters, local
   coords, rounded to 0.1 m) and `data/parametric_metrics.json` (fit residuals:
   deck vs DOM on decks, roof vs DOM on footprints, ramp endpoint errors, ramp
   DOM−DGM coverage, under-bridge motorway deviation from DGM, viaduct plateaus).

## Rendering (`parametric.html` + `src/parametric.js`)

Static three.js page (deployed next to the app at
`…/vibe-heightfield-parametric/parametric.html`): terrain mesh from the DGM region
grid (stride 3, official height-color LUT), buildings as prisms (base→roof),
streets/railways as ribbons with the fitted per-vertex heights, junctions/areas as
slabs at their fitted level with skirts down to the DGM when elevated, bridges as
deck slabs with side walls and piers down to the DGM, ramps as ribbons with the
smoothstep profile. Panel toggles per primitive class + link back to the direct
heightfield viewer.

## Verification

### Numeric fit tests (`tests/test_parametric.py`)

Runs the fitter on the 600×600 bridge window in-process and asserts on real data:
bridge deck height ≈ 7.8 m above the DGM at the bridge center; ramp endpoints land
on deck and ground levels and the profile is monotone; the A100 motorway under the
bridge stays within 1 m of the DGM; ≥ 80 % of buildings get roof−base > 3 m from the
DOM; at least one viaduct with a ≥ 3 m plateau is found; junction heights match the
DGM. Plus a schema check of the shipped region scene file.

### Optical verification (`tools/verify_parametric.py`) — "looks like OSM from above"

The result should look like OSM seen from above, with correct heights:

1. **Top-down reconstruction vs. OSM** — rasterize both at 1 m over the grid window:
   reference masks from the raw OSM GeoJSON (buildings, road areas, junctions,
   bridge decks, road lines buffered by their width, railways), model masks from
   the scene primitives, same classes. Per-class and overall precision / recall /
   IoU, plus an overlay PNG (`data/raw/parametric_topdown_overlay.png`: green =
   model ∩ OSM, red = model only, blue = OSM only).
2. **Height-colored top-down render** (`data/raw/parametric_topdown_heights.png`):
   every primitive's fitted top (roof / deck / profile height) colored with the
   official height LUT over the DGM background — comparable to the DOM-from-above
   view of the direct viewer. Plus an oblique painter render
   (`data/raw/parametric_oblique.png`) for eyeballing the 3D (bridge deck, piers,
   building walls).
3. **Visibility from above against the DOM**: every bridge / viaduct / building
   top must be visible from above, i.e. fitted top ≥ robust DOM (5×5 median,
   object cells excluded) − 1 m; ground features must sit on the DGM
   (median |height − DGM| per feature). Metrics →
   `data/raw/parametric_verify_metrics.json`.

Run: `python3 tools/verify_parametric.py [window|region]` (window = fast, used by
the tests; region = full scene, stride 2). The optical test asserts the IoU
thresholds and visibility fractions on the window.
