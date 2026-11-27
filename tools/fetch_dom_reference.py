import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import geotiff
import heightfield as hf

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(REPO, 'data', 'raw')

UA = {'User-Agent': 'vibe-heightfield/1.0 (OSM 3D visualizer verification)'}


def get(url, timeout=300):
    req = urllib.request.Request(url, headers=UA)
    return urllib.request.urlopen(req, timeout=timeout).read()


def main():
    os.makedirs(RAW, exist_ok=True)
    h, _ = hf.load_grid('dgm_friedenauer_bruecke')
    x0, y0, nc, nr = h['origin_x'], h['origin_y'], h['ncols'], h['nrows']
    bbox = f'{x0},{y0},{x0 + nc},{y0 + nr}'
    for svc, layer, tag in [('dom', 'c_dom', 'dom'), ('dgm1', 'c_dgm1', 'dgm')]:
        base = f'https://gdi.berlin.de/services/wms/{svc}?service=WMS&version=1.3.0&request=GetMap&layers={layer}&styles=&crs=EPSG:25833&width={nc}&height={nr}&bbox={bbox}'
        png = get(base + '&format=image/png')
        open(os.path.join(RAW, f'{tag}_wms_reference.png'), 'wb').write(png)
        print(f'{tag}: reference PNG {len(png)} bytes')
        tif = get(base + '&format=image/geotiff')
        tif_path = os.path.join(RAW, f'{tag}_wms_palette.tif')
        open(tif_path, 'wb').write(tif)
        r = geotiff.read_raster(tif_path)
        pal = geotiff.colormap(r['tags'])
        meta = {'width': r['width'], 'height': r['height'], 'bps': r['bps'], 'sample_format': r['sample_format'],
                'palette': pal, 'nodata_tag': r['tags'].get(42113), 'source': base + '&format=image/geotiff'}
        with open(os.path.join(RAW, f'{tag}_wms_palette.json'), 'w', encoding='utf-8') as f:
            json.dump(meta, f)
        print(f'{tag}: palette tif {len(tif)} bytes, palette entries: {len(pal) if pal else None}, bps={r["bps"]} sfmt={r["sample_format"]}')


if __name__ == '__main__':
    main()
