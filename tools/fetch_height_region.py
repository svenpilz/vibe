"""Download DGM1/DOM1 for the whole OSM data region (not just the 600x600 m
bridge window) and write data/dgm_osm_region.{bin,json} + data/dom_osm_region.{bin,json}.

Region = the OSM bbox used by fetch_osm.py, converted to UTM33 and rounded
outward to whole meters. Tiles are the 2 km x 2 km XYZ tiles listed in the GDI
Berlin Atom feeds (cached in the temp dir, same as fetch_height.py).
"""
import json
import math
import os
import struct
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from utm import wgs84_to_utm33
import fetch_height as fh
from fetch_osm import BBOX

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, 'data')
RAW = os.path.join(DATA, 'raw')


def region_window():
    minlon, minlat, maxlon, maxlat = BBOX
    pts = [wgs84_to_utm33(lat, lon)
           for lon in (minlon, maxlon) for lat in (minlat, maxlat)]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    origin_x = math.floor(min(xs))
    origin_y = math.floor(min(ys))
    ncols = math.ceil(max(xs)) - origin_x
    nrows = math.ceil(max(ys)) - origin_y
    return origin_x, origin_y, ncols, nrows


def export_region(key, cfg, origin_x, origin_y, ncols, nrows, cache_dir):
    # reuse the locally stored Atom feed if present (provenance), else fetch it
    feed_file = os.path.join(RAW, f'atom_{key}.xml')
    if os.path.exists(feed_file):
        txt = open(feed_file, encoding='utf-8').read()
        import re
        links = [h for h in re.findall(r'href="([^"]+\.zip)"', txt)
                 if os.path.basename(h).startswith(cfg['prefix'])]
    else:
        links = fh.tile_links(cfg['feed'], cfg['prefix'])
    tiles = fh.window_tiles(origin_x, origin_y, ncols, nrows, links)
    # window_tiles only looks at the 4 corners; make sure every covered tile is present
    needed = set()
    for dx in range(0, ncols + 1, 2000):
        for dy in range(0, nrows + 1, 2000):
            te = (int(origin_x + dx) // 2000) * 2000 // 1000
            tn = (int(origin_y + dy) // 2000) * 2000 // 1000
            needed.add((te, tn))
    for te, tn in needed - set(tiles):
        suffix = f'_{te}_{tn}.zip'
        for h in links:
            if h.endswith(suffix):
                tiles[(te, tn)] = h
                break
    missing = needed - set(tiles)
    if missing:
        raise RuntimeError(f'{key}: no download link for tiles {missing}')
    print(f'{key}: region tiles', sorted(tiles), flush=True)
    grid = [fh.NODATA] * (ncols * nrows)
    for (te, tn), url in sorted(tiles.items()):
        for e, n, h in fh.load_tile_points(url, cache_dir):
            col = int(e - origin_x - 0.5)
            row = int(n - origin_y - 0.5)
            if 0 <= col < ncols and 0 <= row < nrows:
                grid[row * ncols + col] = h
    filled = sum(1 for v in grid if v != fh.NODATA)
    print(f'{key}: region coverage {filled}/{ncols * nrows}', flush=True)
    base = os.path.join(DATA, f'{key}_osm_region')
    with open(base + '.bin', 'wb') as f:
        f.write(struct.pack(f'<{len(grid)}f', *grid))
    header = {
        'label': cfg['label'] + ' - whole OSM data region',
        'crs': 'EPSG:25833 (ETRS89 / UTM zone 33N)',
        'origin_x': origin_x,
        'origin_y': origin_y,
        'cellsize': 1.0,
        'ncols': ncols,
        'nrows': nrows,
        'nodata': fh.NODATA,
        'value_convention': 'float32 little-endian, row-major, row 0 = southernmost; cell (col,row) value is the height at pixel center (origin_x + col + 0.5, origin_y + row + 0.5), meters above DHHN2016',
        'osm_bbox_wgs84': list(BBOX),
        'source_tiles': [os.path.basename(u) for u in tiles.values()],
        'source_feed': cfg['feed'],
        'license': cfg['license'],
    }
    with open(base + '.json', 'w', encoding='utf-8') as f:
        json.dump(header, f, ensure_ascii=False, indent=2)
    vals = [v for v in grid if v != fh.NODATA]
    print(f'{key}: wrote {base}.bin/.json ncols={ncols} nrows={nrows} '
          f'coverage={filled}/{ncols*nrows} min={min(vals):.2f} max={max(vals):.2f}', flush=True)


def main():
    os.makedirs(RAW, exist_ok=True)
    origin_x, origin_y, ncols, nrows = region_window()
    print(f'OSM region window: origin ({origin_x}, {origin_y}), size {ncols}x{nrows}', flush=True)
    cache = os.path.join(tempfile.gettempdir(), 'heightfield_tiles')
    for key, cfg in fh.DATASETS.items():
        export_region(key, cfg, origin_x, origin_y, ncols, nrows, cache)


if __name__ == '__main__':
    main()
