"""Extract OSM building polygons from the stored raw bbox XML into
data/osm_buildings_friedenauer_bruecke.geojson (offline; no network).

The viewer uses this to cut building holes out of the virtual ground layer and
to extrude buildings (roof height from the DOM elevation data on the footprint).
"""
import json
import os
import sys
import xml.etree.ElementTree as ET

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')
RAW = os.path.join(DATA, 'raw')


def main():
    root = ET.parse(os.path.join(RAW, 'osm_friedenauer_bruecke_bbox.osm')).getroot()
    nodes = {n.get('id'): n for n in root.findall('node')}
    features = []
    for w in root.findall('way'):
        tags = {t.get('k'): t.get('v') for t in w.findall('tag')}
        if 'building' not in tags:
            continue
        coords = []
        for nd in w.findall('nd'):
            nn = nodes.get(nd.get('ref'))
            if nn is not None:
                coords.append([float(nn.get('lon')), float(nn.get('lat'))])
        if len(coords) >= 4 and coords[0] == coords[-1]:
            props = {'osm_id': int(w.get('id')), 'osm_type': 'way', 'building': tags.get('building', 'yes')}
            for k in ('height', 'min_level', 'building:levels', 'roof:shape', 'addr:street'):
                if k in tags:
                    props[k] = tags[k]
            features.append({'type': 'Feature', 'properties': props,
                             'geometry': {'type': 'Polygon', 'coordinates': [coords]}})
    gj = {'type': 'FeatureCollection', 'features': features}
    out = os.path.join(DATA, 'osm_buildings_friedenauer_bruecke.geojson')
    with open(out, 'w', encoding='utf-8') as f:
        json.dump(gj, f)
    print(f'buildings geojson -> {out} ({len(features)} features)')


if __name__ == '__main__':
    main()
