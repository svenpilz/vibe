import json
import os
import re
import struct
import sys
import tempfile
import urllib.request
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from utm import wgs84_to_utm33

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')
RAW = os.path.join(DATA, 'raw')

BRIDGE_LAT = 52.467178
BRIDGE_LON = 13.337387
HALF = 300
NODATA = -9999.0

UA = {'User-Agent': 'vibe-heightfield-osm3d/1.0 (OSM 3D visualizer; local research project)'}

DATASETS = {
    'dgm': {
        'feed': 'https://gdi.berlin.de/data/dgm1/atom/0.atom',
        'prefix': 'DGM1_',
        'label': 'ATKIS DGM1 (Digitales Gelaendemodell, 1 m)',
        'license': 'Datenlizenz Deutschland - Namensnennung - Version 2.0 (dl-de/by-2.0), (c) Geoportal Berlin',
    },
    'dom': {
        'feed': 'https://gdi.berlin.de/data/dom/atom/0.atom',
        'prefix': 'DOM1_',
        'label': 'DOM1 (Digitales Oberflaechenmodell, 1 m)',
        'license': 'Datenlizenz Deutschland - Namensnennung - Version 2.0 (dl-de/by-2.0), (c) Geoportal Berlin',
    },
}


def http_get(url, timeout=600):
    req = urllib.request.Request(url, headers=UA)
    return urllib.request.urlopen(req, timeout=timeout).read()


def tile_links(feed_url, prefix):
    raw = http_get(feed_url, timeout=120)
    txt = raw.decode('utf-8', 'replace')
    links = re.findall(r'href="([^"]+\.zip)"', txt)
    return [h for h in links if os.path.basename(h).startswith(prefix)]


def window_tiles(origin_x, origin_y, ncols, nrows, links):
    needed = set()
    for dx in (0, ncols):
        for dy in (0, nrows):
            ex = origin_x + dx
            ny = origin_y + dy
            tile_e = (int(ex) // 2000) * 2000 // 1000
            tile_n = (int(ny) // 2000) * 2000 // 1000
            needed.add((tile_e, tile_n))
    out = {}
    for te, tn in needed:
        suffix = f'_{te}_{tn}.zip'
        for h in links:
            if h.endswith(suffix):
                out[(te, tn)] = h
    missing = needed - set(out)
    if missing:
        raise RuntimeError(f'no download link found for tiles {missing}')
    return out


def load_tile_points(zip_url, cache_dir):
    os.makedirs(cache_dir, exist_ok=True)
    zpath = os.path.join(cache_dir, os.path.basename(zip_url))
    if not os.path.exists(zpath):
        print('  downloading', zip_url, flush=True)
        open(zpath, 'wb').write(http_get(zip_url))
    with zipfile.ZipFile(zpath) as z:
        name = z.namelist()[0]
        with z.open(name) as f:
            for line in f:
                parts = line.decode('ascii').split()
                if len(parts) >= 3:
                    yield float(parts[0]), float(parts[1]), float(parts[2])


def crop_window(points, origin_x, origin_y, ncols, nrows):
    grid = [NODATA] * (ncols * nrows)
    filled = 0
    for e, n, h in points:
        col = int(e - origin_x - 0.5)
        row = int(n - origin_y - 0.5)
        if 0 <= col < ncols and 0 <= row < nrows:
            grid[row * ncols + col] = h
            filled += 1
    if filled != ncols * nrows:
        raise RuntimeError(f'window not fully covered: {filled}/{ncols * nrows} cells filled')
    return grid


def export_dataset(key, cfg, origin_x, origin_y, ncols, nrows, cache_dir):
    links = tile_links(cfg['feed'], cfg['prefix'])
    tiles = window_tiles(origin_x, origin_y, ncols, nrows, links)
    print(f'{key}: tiles', sorted(tiles))
    grid = [NODATA] * (ncols * nrows)
    for (te, tn), url in tiles.items():
        for e, n, h in load_tile_points(url, cache_dir):
            col = int(e - origin_x - 0.5)
            row = int(n - origin_y - 0.5)
            if 0 <= col < ncols and 0 <= row < nrows:
                grid[row * ncols + col] = h
    filled = sum(1 for v in grid if v != NODATA)
    if filled != ncols * nrows:
        raise RuntimeError(f'{key}: window not fully covered: {filled}/{ncols * nrows}')
    base = os.path.join(DATA, f'{key}_friedenauer_bruecke')
    with open(base + '.bin', 'wb') as f:
        f.write(struct.pack(f'<{len(grid)}f', *grid))
    header = {
        'label': cfg['label'],
        'crs': 'EPSG:25833 (ETRS89 / UTM zone 33N)',
        'origin_x': origin_x,
        'origin_y': origin_y,
        'cellsize': 1.0,
        'ncols': ncols,
        'nrows': nrows,
        'nodata': NODATA,
        'value_convention': 'float32 little-endian, row-major, row 0 = southernmost; cell (col,row) value is the height at pixel center (origin_x + col + 0.5, origin_y + row + 0.5), meters above DHHN2016',
        'source_tiles': [os.path.basename(u) for u in tiles.values()],
        'source_feed': cfg['feed'],
        'license': cfg['license'],
    }
    with open(base + '.json', 'w', encoding='utf-8') as f:
        json.dump(header, f, ensure_ascii=False, indent=2)
    vals = [v for v in grid if v != NODATA]
    print(f'{key}: wrote {base}.bin/.json ncols={ncols} nrows={nrows} min={min(vals):.2f} max={max(vals):.2f} mean={sum(vals)/len(vals):.2f}')
    return header, grid


def main():
    os.makedirs(RAW, exist_ok=True)
    os.makedirs(DATA, exist_ok=True)
    ce, cn = wgs84_to_utm33(BRIDGE_LAT, BRIDGE_LON)
    origin_x = round(ce - HALF)
    origin_y = round(cn - HALF)
    ncols = nrows = 2 * HALF
    print(f'bridge UTM33 center: {ce:.1f} {cn:.1f}; window origin: {origin_x} {origin_y}; size: {ncols}x{nrows}')
    cache = os.path.join(tempfile.gettempdir(), 'heightfield_tiles')
    headers = {}
    for key, cfg in DATASETS.items():
        feed_raw = http_get(cfg['feed'], timeout=120)
        open(os.path.join(RAW, f'atom_{key}.xml'), 'wb').write(feed_raw)
        headers[key] = export_dataset(key, cfg, origin_x, origin_y, ncols, nrows, cache)
    bridge_col = int(ce - origin_x - 0.5)
    bridge_row = int(cn - origin_y - 0.5)
    print(f'bridge cell: col={bridge_col} row={bridge_row}')


if __name__ == '__main__':
    main()
