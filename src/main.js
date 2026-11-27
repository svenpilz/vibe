const status = document.getElementById('status');

async function loadJson(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`);
  return r.json();
}

async function loadGrid(base) {
  const [header, buf] = await Promise.all([
    loadJson(`${base}.json`),
    fetch(`${base}.bin`).then((r) => {
      if (!r.ok) throw new Error(`${base}.bin: HTTP ${r.status}`);
      return r.arrayBuffer();
    }),
  ]);
  const n = header.ncols * header.nrows;
  if (buf.byteLength !== n * 4) throw new Error(`${base}.bin: expected ${n * 4} bytes, got ${buf.byteLength}`);
  return { header, values: new Float32Array(buf) };
}

function stats(values, nodata) {
  let min = Infinity, max = -Infinity, sum = 0, count = 0;
  for (const v of values) {
    if (v === nodata) continue;
    if (v < min) min = v;
    if (v > max) max = v;
    sum += v;
    count++;
  }
  return { min, max, mean: sum / count, count };
}

(async () => {
  try {
    const [osm, meta, dgm, dom] = await Promise.all([
      loadJson('data/osm_friedenauer_bruecke.geojson'),
      loadJson('data/osm_friedenauer_bruecke.meta.json'),
      loadGrid('data/dgm_friedenauer_bruecke'),
      loadGrid('data/dom_friedenauer_bruecke'),
    ]);
    const bridges = osm.features.filter((f) => f.properties['man_made'] === 'bridge');
    const areas = osm.features.filter((f) => 'area:highway' in f.properties);
    const ds = stats(dgm.values, dgm.header.nodata);
    const ss = stats(dom.values, dom.header.nodata);
    status.textContent = [
      `OSM features: ${osm.features.length} (area:highway=${areas.length}, man_made=bridge=${bridges.length})`,
      `bridge: way ${meta.bridge.osm_id} "Friedenauer Brücke" at UTM33 ${meta.bridge.utm33.join(' / ')}`,
      `DGM ${dgm.header.ncols}x${dgm.header.nrows} @ ${dgm.header.cellsize} m: ${ds.min.toFixed(2)} … ${ds.max.toFixed(2)} m (mean ${ds.mean.toFixed(2)})`,
      `DOM ${dom.header.ncols}x${dom.header.nrows} @ ${dom.header.cellsize} m: ${ss.min.toFixed(2)} … ${ss.max.toFixed(2)} m (mean ${ss.mean.toFixed(2)})`,
      '3D viewer: pending plan confirmation (see README.md)',
    ].join('\n');
    status.className = 'ok';
  } catch (err) {
    status.textContent = `failed to load data: ${err.message}\nserve the repo root, e.g.: python3 -m http.server`;
    status.className = 'warn';
  }
})();
