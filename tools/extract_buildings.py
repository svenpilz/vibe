"""Extract OSM building polygons from the stored raw bbox XML into
data/osm_buildings_friedenauer_bruecke.geojson (offline; no network).

Includes plain building ways AND building:part ways (with their parent relation
id when available). The viewer cuts building holes out of the virtual ground
layer from all of them and extrudes buildings as prisms with the roof height
from the DOM elevation data on the footprint; buildings that have parts are
rendered as one prism per part (each with its own DOM roof height).
"""
import json
import os
import xml.etree.ElementTree as ET

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')
RAW = os.path.join(DATA, 'raw')

KEEP_TAGS = ('height', 'min_level', 'building:levels', 'roof:shape', 'addr:street', 'building',
             'amenity', 'shelter_type')  # amenity/shelter_type: detect bus shelters (building=yes + amenity=shelter) for the height-limited type fallback in the viewer


def main():
    root = ET.parse(os.path.join(RAW, 'osm_friedenauer_bruecke_bbox.osm')).getroot()
    nodes = {n.get('id'): n for n in root.findall('node')}
    # building relations -> their way members; building:part ways -> parent relation
    part_to_parent = {}
    rel_members = {}
    for r in root.findall('relation'):
        tags = {t.get('k'): t.get('v') for t in r.findall('tag')}
        if 'building' not in tags and 'building:part' not in tags:
            continue
        ways = [m.get('ref') for m in r.findall('member') if m.get('type') == 'way']
        rel_members[r.get('id')] = ways
        for m in r.findall('member'):
            if m.get('type') == 'way' and m.get('role') == 'part':
                part_to_parent[m.get('ref')] = r.get('id')
    part_way_ids = set(part_to_parent)
    way_to_rel = {}
    for rid, ways in rel_members.items():
        for wid in ways:
            way_to_rel.setdefault(wid, []).append(rid)
    features = []
    rings = []  # (feature, ring lon/lat) for spatial part->parent linking
    for w in root.findall('way'):
        tags = {t.get('k'): t.get('v') for t in w.findall('tag')}
        is_part = 'building:part' in tags
        is_bld = 'building' in tags
        if not (is_part or is_bld):
            continue
        coords = []
        for nd in w.findall('nd'):
            nn = nodes.get(nd.get('ref'))
            if nn is not None:
                coords.append([float(nn.get('lon')), float(nn.get('lat'))])
        if len(coords) < 4 or coords[0] != coords[-1]:
            continue
        props = {'osm_id': int(w.get('id')), 'osm_type': 'way'}
        for k in KEEP_TAGS:
            if k in tags:
                props[k] = tags[k]
        if is_part:
            props['building_part'] = tags['building:part']
            parent = part_to_parent.get(w.get('id'))
            if parent is not None:
                props['parent'] = int(parent)
        f = {'type': 'Feature', 'properties': props,
             'geometry': {'type': 'Polygon', 'coordinates': [coords]}}
        features.append(f)
        rings.append((f, coords))
    # spatial linking: a building:part belongs to the plain building polygon that
    # contains its centroid (bbox-prefiltered)
    def ring_bbox(c):
        xs = [p[0] for p in c]; ys = [p[1] for p in c]
        return min(xs), min(ys), max(xs), max(ys)
    def pip(x, y, poly):
        inside = False
        j = len(poly) - 1
        for i in range(len(poly)):
            xi, yi = poly[i]; xj, yj = poly[j]
            if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
                inside = not inside
            j = i
        return inside
    blds = [(f, c) for f, c in rings if 'building_part' not in f['properties']]
    bboxes = [(f, c, ring_bbox(c)) for f, c in blds]
    for f, c in rings:
        if 'building_part' not in f['properties'] or 'parent' in f['properties']:
            continue
        cx = sum(p[0] for p in c) / len(c)
        cy = sum(p[1] for p in c) / len(c)
        for bf, bc, (x0, y0, x1, y1) in bboxes:
            if x0 <= cx <= x1 and y0 <= cy <= y1 and pip(cx, cy, bc):
                f['properties']['parent'] = bf['properties']['osm_id']
                bf['properties']['has_parts'] = True
                break
    gj = {'type': 'FeatureCollection', 'features': features}
    out = os.path.join(DATA, 'osm_buildings_friedenauer_bruecke.geojson')
    with open(out, 'w', encoding='utf-8') as f:
        json.dump(gj, f)
    n_parts = sum(1 for f in features if 'building_part' in f['properties'])
    n_parents = sum(1 for f in features if f['properties'].get('has_parts'))
    print(f'buildings geojson -> {out} ({len(features)} features, {n_parts} parts, {n_parents} parents with parts)')


if __name__ == '__main__':
    main()
