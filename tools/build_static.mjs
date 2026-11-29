import { cp, mkdir, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { execSync } from 'node:child_process';

const args = process.argv.slice(2);
let outDir = 'dist';
for (let i = 0; i < args.length; i++) {
  if (args[i] === '--outDir' && args[i + 1]) outDir = args[i + 1];
}
const emptyOutDir = args.includes('--emptyOutDir');

// cache-buster for the html entry points and (via window.__BUILD_ID__, appended
// by src/grid.js) all data asset URLs: a new deploy is never served stale
let buildId = 'dev';
try {
  buildId = execSync('git rev-parse --short HEAD', { encoding: 'utf8' }).trim();
} catch { /* not a git checkout (should not happen in CI) */ }

async function cpVersioned(src, dest) {
  const content = await readFile(src, 'utf8');
  await writeFile(dest, content.replaceAll('__BUILD_SHA__', buildId));
}

if (emptyOutDir) await rm(outDir, { recursive: true, force: true });
await mkdir(outDir, { recursive: true });

await cpVersioned('index.html', `${outDir}/index.html`);
await cpVersioned('heightfield.html', `${outDir}/heightfield.html`);
await cpVersioned('parametric.html', `${outDir}/parametric.html`);
await cp('src', `${outDir}/src`, { recursive: true });
await cp('vendor', `${outDir}/vendor`, { recursive: true });

await mkdir(`${outDir}/data/raw`, { recursive: true });
for (const f of await readdir('data')) {
  if (/\.(json|bin|geojson)$/.test(f)) await cp(`data/${f}`, `${outDir}/data/${f}`);
}
for (const f of await readdir('data/raw')) {
  if (f.endsWith('_height_lut.json')) await cp(`data/raw/${f}`, `${outDir}/data/raw/${f}`);
}
console.log(`built static site -> ${outDir} (build ${buildId}: index.html redirect, heightfield.html, parametric.html, src, vendor, data grids/geojson + height LUTs)`);
