import json
import os
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from utm import wgs84_to_utm33

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')
RAW = os.path.join(DATA, 'raw')

BRIDGE_LAT = 52.467178
BRIDGE_LON = 13.337387
BRIDGE_OSM_WAY = '396510718'

# covers the 600x600 m raster window around the bridge plus S Schoeneberg and
# Innsbrucker Platz to the north/east (scene extent = the region height grids)
BBOX = (13.331, 52.4625, 13.381, 52.4805)

UA = {'User-Agent': 'vibe-heightfield-osm3d/1.0 (OSM 3D visualizer; local research project)'}


def http_get(url, timeout=300):
    req = urllib.request.Request(url, headers=UA)
    return urllib.request.urlopen(req, timeout=timeout).read()


def wanted(tags):
    return 'area:highway' in tags or tags.get('man_made') == 'bridge' or 'highway' in tags or 'railway' in tags


def wanted_object(tags):
    return tags.get('highway') == 'street_lamp' or tags.get('natural') in ('tree', 'tree_row')


def fetch_bbox(bbox, depth=0):
    minlon, minlat, maxlon, maxlat = bbox
    url = f'https://api.openstreetmap.org/api/0.6/map?bbox={minlon},{minlat},{maxlon},{maxlat}'
    try:
        return http_get(url)
    except urllib.error.HTTPError as e:
        # the map endpoint caps at 50000 nodes per bbox: split into 4 sub-bboxes
        if e.code == 400 and depth < 5:
            midlon = (minlon + maxlon) / 2
            midlat = (minlat + maxlat) / 2
            parts = [fetch_bbox(b, depth + 1) for b in (
                (minlon, minlat, midlon, midlat), (midlon, minlat, maxlon, midlat),
                (minlon, midlat, midlon, maxlat), (midlon, midlat, maxlon, maxlat))]
            return merge_osm_xml(parts)
        raise


def merge_osm_xml(parts):
    import xml.etree.ElementTree as ET
    nodes, ways, rels = {}, {}, {}
    for p in parts:
        r = ET.fromstring(p)
        for el in r:
            if el.tag == 'node':
                nodes[el.get('id')] = el
            elif el.tag == 'way':
                ways[el.get('id')] = el
            elif el.tag == 'relation':
                rels[el.get('id')] = el
    root = ET.Element('osm', {'version': '0.6', 'generator': 'tiled fetch'})
    for el in list(nodes.values()) + list(ways.values()) + list(rels.values()):
        root.append(el)
    return ET.tostring(root)


def tags_of(el):
    return {t.get('k'): t.get('v') for t in el.findall('tag')}


def filter_elements(root):
    nodes = {n.get('id'): n for n in root.findall('node')}
    all_ways = {w.get('id'): w for w in root.findall('way')}
    ways = [w for w in all_ways.values() if wanted(tags_of(w))]
    relations = [r for r in root.findall('relation') if wanted(tags_of(r))]
    used_nodes = set()
    for w in ways:
        used_nodes.update(nd.get('ref') for nd in w.findall('nd'))
    for r in relations:
        for m in r.findall('member'):
            if m.get('type') == 'way' and m.get('ref') in all_ways:
                used_nodes.update(nd.get('ref') for nd in all_ways[m.get('ref')].findall('nd'))
    kept_nodes = [nodes[nid] for nid in used_nodes if nid in nodes]
    return kept_nodes, ways, relations, all_ways


def write_osm_xml(path, nodes, ways, relations):
    out = ET.Element('osm', {'version': '0.6', 'generator': 'fetch_osm.py'})
    for n in nodes:
        ET.SubElement(out, 'node', {'id': n.get('id'), 'lat': n.get('lat'), 'lon': n.get('lon'),
                                    'version': n.get('version', '1'), 'visible': 'true'})
    for w in ways:
        el = ET.SubElement(out, 'way', {'id': w.get('id'), 'version': w.get('version', '1'), 'visible': 'true'})
        for nd in w.findall('nd'):
            ET.SubElement(el, 'nd', {'ref': nd.get('ref')})
        for t in w.findall('tag'):
            ET.SubElement(el, 'tag', {'k': t.get('k'), 'v': t.get('v')})
    for r in relations:
        el = ET.SubElement(out, 'relation', {'id': r.get('id'), 'version': r.get('version', '1'), 'visible': 'true'})
        for m in r.findall('member'):
            ET.SubElement(el, 'member', {'type': m.get('type'), 'ref': m.get('ref'), 'role': m.get('role', '')})
        for t in r.findall('tag'):
            ET.SubElement(el, 'tag', {'k': t.get('k'), 'v': t.get('v')})
    ET.ElementTree(out).write(path, encoding='UTF-8', xml_declaration=True)


def way_coords(way, nodes):
    coords = []
    for nd in way.findall('nd'):
        n = nodes.get(nd.get('ref'))
        if n is not None:
            coords.append([float(n.get('lon')), float(n.get('lat'))])
    return coords


def to_geojson(nodes, ways, relations, all_ways_by_id):
    features = []
    for w in ways:
        coords = way_coords(w, nodes)
        if len(coords) < 2:
            continue
        tags = tags_of(w)
        closed = coords[0] == coords[-1] and len(coords) > 3
        is_area = closed and ('area:highway' in tags or tags.get('man_made') == 'bridge' or tags.get('area') == 'yes')
        geom = {'type': 'Polygon', 'coordinates': [coords]} if is_area else {'type': 'LineString', 'coordinates': coords}
        features.append({'type': 'Feature', 'properties': dict(tags, osm_type='way', osm_id=int(w.get('id'))), 'geometry': geom})
    for r in relations:
        tags = tags_of(r)
        geoms = []
        for m in r.findall('member'):
            if m.get('type') != 'way':
                continue
            w = all_ways_by_id.get(m.get('ref'))
            if w is None:
                continue
            coords = way_coords(w, nodes)
            if len(coords) >= 2:
                geoms.append({'type': 'LineString', 'coordinates': coords} if coords[0] != coords[-1] or len(coords) <= 3
                             else {'type': 'Polygon', 'coordinates': [coords]})
        if not geoms:
            continue
        features.append({'type': 'Feature', 'properties': dict(tags, osm_type='relation', osm_id=int(r.get('id'))),
                         'geometry': {'type': 'GeometryCollection', 'geometries': geoms}})
    return {'type': 'FeatureCollection', 'features': features}


def extract_objects(root):
    nodes = {n.get('id'): n for n in root.findall('node')}
    features = []
    for n in root.findall('node'):
        tags = tags_of(n)
        if not wanted_object(tags):
            continue
        features.append({'type': 'Feature',
                         'properties': dict(tags, osm_type='node', osm_id=int(n.get('id'))),
                         'geometry': {'type': 'Point', 'coordinates': [float(n.get('lon')), float(n.get('lat'))]}})
    for w in root.findall('way'):
        tags = tags_of(w)
        if not wanted_object(tags):
            continue
        coords = way_coords(w, nodes)
        if len(coords) < 2:
            continue
        features.append({'type': 'Feature',
                         'properties': dict(tags, osm_type='way', osm_id=int(w.get('id'))),
                         'geometry': {'type': 'LineString', 'coordinates': coords}})
    return {'type': 'FeatureCollection', 'features': features}


def main():
    os.makedirs(RAW, exist_ok=True)
    os.makedirs(DATA, exist_ok=True)
    osm_path = os.path.join(RAW, 'osm_friedenauer_bruecke_bbox.osm')
    if os.path.exists(osm_path) and '--refresh' not in sys.argv:
        raw = open(osm_path, 'rb').read()  # reuse cached raw bbox (offline re-run)
        print('reusing cached raw bbox:', osm_path, len(raw), 'bytes')
    else:
        print('downloading OSM bbox', BBOX)
        raw = fetch_bbox(BBOX)
        open(osm_path, 'wb').write(raw)
        print('raw bbox saved:', osm_path, len(raw), 'bytes')
    root = ET.fromstring(raw)
    nodes_list, ways, relations, all_ways = filter_elements(root)
    nodes = {n.get('id'): n for n in nodes_list}
    filtered_path = os.path.join(RAW, 'osm_friedenauer_bruecke.osm')
    write_osm_xml(filtered_path, nodes_list, ways, relations)
    print('filtered:', len(nodes_list), 'nodes,', len(ways), 'ways,', len(relations), 'relations ->', filtered_path)
    gj = to_geojson(nodes, ways, relations, all_ways)
    gj_path = os.path.join(DATA, 'osm_friedenauer_bruecke.geojson')
    with open(gj_path, 'w', encoding='utf-8') as f:
        json.dump(gj, f, ensure_ascii=False)
    bridge_e, bridge_n = wgs84_to_utm33(BRIDGE_LAT, BRIDGE_LON)
    meta = {
        'name': 'OSM extract around Friedenauer Bruecke, Berlin',
        'bridge': {'osm_type': 'way', 'osm_id': int(BRIDGE_OSM_WAY), 'lat': BRIDGE_LAT, 'lon': BRIDGE_LON,
                   'utm33': [round(bridge_e, 3), round(bridge_n, 3)]},
        'bbox_wgs84': list(BBOX),
        'filter': {'area:highway': True, 'man_made=bridge': True, 'highway=* (incl. road under the bridge and links)': True, 'railway=* (train/light-rail tracks)': True},
        'source': 'https://api.openstreetmap.org/api/0.6/map?bbox=... (ODbL, (c) OpenStreetMap contributors)',
        'counts': {'features': len(gj['features']), 'ways': len(ways), 'relations': len(relations), 'nodes': len(nodes_list)},
    }
    with open(os.path.join(DATA, 'osm_friedenauer_bruecke.meta.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print('geojson ->', gj_path, len(gj['features']), 'features')
    obj = extract_objects(root)
    obj_path = os.path.join(DATA, 'osm_objects_friedenauer_bruecke.geojson')
    with open(obj_path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False)
    meta['objects_filter'] = {'highway=street_lamp': True, 'natural=tree': True, 'natural=tree_row': True}
    meta['counts']['object_features'] = len(obj['features'])
    with open(os.path.join(DATA, 'osm_friedenauer_bruecke.meta.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    print('objects geojson ->', obj_path, len(obj['features']), 'features')


if __name__ == '__main__':
    main()
