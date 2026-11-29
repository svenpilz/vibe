import { cp, mkdir, readdir, rm } from 'node:fs/promises';

const args = process.argv.slice(2);
let outDir = 'dist';
for (let i = 0; i < args.length; i++) {
  if (args[i] === '--outDir' && args[i + 1]) outDir = args[i + 1];
}
const emptyOutDir = args.includes('--emptyOutDir');

if (emptyOutDir) await rm(outDir, { recursive: true, force: true });
await mkdir(outDir, { recursive: true });

await cp('index.html', `${outDir}/index.html`);
await cp('heightfield.html', `${outDir}/heightfield.html`);
await cp('parametric.html', `${outDir}/parametric.html`);
await cp('src', `${outDir}/src`, { recursive: true });
await cp('vendor', `${outDir}/vendor`, { recursive: true });

await mkdir(`${outDir}/data/raw`, { recursive: true });
for (const f of await readdir('data')) {
  if (/\.(json|bin|geojson)$/.test(f)) await cp(`data/${f}`, `${outDir}/data/${f}`);
}
for (const f of await readdir('data/raw')) {
  if (f.endsWith('_height_lut.json')) await cp(`data/raw/${f}`, `${outDir}/data/raw/${f}`);
}
console.log(`built static site -> ${outDir} (index.html redirect, heightfield.html, parametric.html, src, vendor, data grids/geojson + height LUTs)`);
