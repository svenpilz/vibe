// GitHub Pages answers 503/502 while a redeploy swaps the site - retry those
// (and network hiccups) with backoff; 4xx other than 429 are permanent
async function fetchRetry(url, attempts = 4) {
  let lastErr = null;
  for (let i = 0; i < attempts; i++) {
    try {
      const r = await fetch(url);
      if (r.ok) return r;
      lastErr = new Error(`${url}: HTTP ${r.status}`);
      if (r.status < 500 && r.status !== 429) throw lastErr;
    } catch (e) {
      if (!(e instanceof TypeError)) throw e; // permanent errors: do not retry
      lastErr = e;
    }
    await new Promise((res) => setTimeout(res, 1000 * (i + 1)));
  }
  throw lastErr;
}

// cache-buster injected by tools/build_static.mjs into the html pages
// (window.__BUILD_ID__ = git sha), appended to every asset URL so a new deploy
// is never served from a stale browser cache
function withBuildV(url) {
  const v = (typeof window !== 'undefined' && window.__BUILD_ID__) || '';
  return v ? `${url}?v=${v}` : url;
}

export async function loadJson(url) {
  const r = await fetchRetry(withBuildV(url));
  return r.json();
}

export async function loadGrid(base) {
  const [header, buf] = await Promise.all([
    loadJson(`${base}.json`),
    fetchRetry(withBuildV(`${base}.bin`)).then((r) => r.arrayBuffer()),
  ]);
  const n = header.ncols * header.nrows;
  if (buf.byteLength !== n * 4) throw new Error(`${base}.bin: expected ${n * 4} bytes, got ${buf.byteLength}`);
  return { header, values: new Float32Array(buf) };
}

export async function loadU8(base) {
  const [header, buf] = await Promise.all([
    loadJson(`${base}.json`),
    fetchRetry(withBuildV(`${base}.bin`)).then((r) => r.arrayBuffer()),
  ]);
  const n = header.ncols * header.nrows;
  if (buf.byteLength !== n) throw new Error(`${base}.bin: expected ${n} bytes, got ${buf.byteLength}`);
  return { header, values: new Uint8Array(buf) };
}

export function makeSampler(grid) {
  const h = grid.header;
  const vals = grid.values;
  const nc = h.ncols;
  const nr = h.nrows;
  const nodata = h.nodata;
  const cs = h.cellsize;
  let minVal = Infinity;
  for (const v of vals) if (v !== nodata && v < minVal) minVal = v;

  function nearestValid(e, n) {
    const col = Math.floor((e - h.origin_x) / cs - 0.5);
    const row = Math.floor((n - h.origin_y) / cs - 0.5);
    for (let rad = 1; rad <= 100; rad++) {
      let best = null;
      for (let dr = -rad; dr <= rad; dr++) {
        for (let dc = -rad; dc <= rad; dc++) {
          if (Math.max(Math.abs(dr), Math.abs(dc)) !== rad) continue;
          const c = col + dc;
          const r = row + dr;
          if (c >= 0 && c < nc && r >= 0 && r < nr) {
            const v = vals[r * nc + c];
            if (v !== nodata && (best === null || rad < best[0])) best = [rad, v];
          }
        }
      }
      if (best) return best[1];
    }
    return minVal;
  }

  return function sample(e, n) {
    let col = (e - h.origin_x) / cs - 0.5;
    let row = (n - h.origin_y) / cs - 0.5;
    col = Math.min(Math.max(col, 0), nc - 1 - 1e-9);
    row = Math.min(Math.max(row, 0), nr - 1 - 1e-9);
    const c0 = Math.floor(col);
    const r0 = Math.floor(row);
    const c1 = Math.min(c0 + 1, nc - 1);
    const r1 = Math.min(r0 + 1, nr - 1);
    const fx = col - c0;
    const fy = row - r0;
    const cells = [vals[r0 * nc + c0], vals[r0 * nc + c1], vals[r1 * nc + c0], vals[r1 * nc + c1]];
    const wts = [(1 - fx) * (1 - fy), fx * (1 - fy), (1 - fx) * fy, fx * fy];
    const valid = cells.map((v, i) => (v !== nodata ? i : -1)).filter((i) => i >= 0);
    if (valid.length === 0) return nearestValid(e, n);
    if (valid.length < 4) return cells[valid[0]];
    return cells[0] * wts[0] + cells[1] * wts[1] + cells[2] * wts[2] + cells[3] * wts[3];
  };
}

export function makeLut(lutJson) {
  const hs = lutJson.lut.map((e) => e[0]);
  const cols = lutJson.lut.map((e) => e[1]);
  return function colorForHeight(hv) {
    if (hv <= hs[0]) return cols[0];
    if (hv >= hs[hs.length - 1]) return cols[cols.length - 1];
    let lo = 0;
    let hi = hs.length - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (hs[mid] <= hv) lo = mid;
      else hi = mid;
    }
    const t = (hv - hs[lo]) / (hs[hi] - hs[lo]);
    const a = cols[lo];
    const b = cols[hi];
    return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
  };
}
