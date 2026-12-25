import { build } from 'esbuild';
import { createHash } from 'node:crypto';
import { mkdir, copyFile, readFile, rm, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { patchWebSR } from './websr-patches.mjs';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const output = path.join(root, 'public/upscaling/v2');
const websr = path.join(root, 'node_modules/@websr/websr');
const models = path.join(root, 'lib/upscaling/models');
const litert = path.join(root, 'node_modules/@litertjs/core');
// Generated in full below; an earlier version's assets would ship along with it.
await rm(path.dirname(output), { recursive: true, force: true });
await mkdir(output, { recursive: true });
await build({
  absWorkingDir: root,
  entryPoints: ['lib/upscaling/neural.worker.ts', 'lib/upscaling/classifier.worker.ts'],
  // LiteRT's Emscripten loader uses importScripts in workers; emit classic
  // self-contained workers rather than module workers.
  outdir: output, bundle: true, minify: true, format: 'iife', platform: 'browser', target: 'es2022',
  legalComments: 'linked',
  pure: ['console.log'],
  plugins: [{ name: 'websr-edges', setup(builder) {
    builder.onLoad({ filter: /[\\/]@websr[\\/]websr[\\/]dist[\\/]websr\.js$/ }, async ({ path: file }) =>
      ({ contents: patchWebSR(await readFile(file, 'utf8')), loader: 'js' }));
  } }],
});
// WebSR's package carries no weights; lib/upscaling/models holds the ones used
// here, taken from the release tag of the pinned version.
for (const line of (await readFile(path.join(models, 'SHA256SUMS'), 'utf8')).trim().split('\n')) {
  const [expected, file] = line.split(/\s+/);
  const contents = await readFile(path.join(models, file));
  if (createHash('sha256').update(contents).digest('hex') !== expected) throw new Error(`Model does not match its checksum: ${file}`);
  await writeFile(path.join(output, file), contents);
}
for (const variant of ['internal', 'compat_internal']) {
  for (const extension of ['js', 'wasm']) {
    const file = `litert_wasm_${variant}.${extension}`;
    // Emscripten in a classic worker resolves its .wasm relative to the worker
    // URL, so place the runtime beside the worker rather than in a subfolder.
    await copyFile(path.join(litert, 'wasm', file), path.join(output, file));
  }
}
await writeFile(path.join(output, 'LICENSE-WebSR.txt'), await readFile(path.join(websr, 'LICENSE')));
await copyFile(path.join(root, 'lib/upscaling/THIRD_PARTY_NOTICES.txt'), path.join(output, 'THIRD_PARTY_NOTICES.txt'));
console.log('Built local upscaling workers, models, and WASM runtime.');

// Frame interpolation is opt-in; package and models are version-pinned and self-hosted.
const framegenOutput = path.join(root, 'public/framegen/v1');
await mkdir(framegenOutput, { recursive: true });
await build({ absWorkingDir: root, entryPoints: ['lib/framegen/interpolation.worker.ts'],
  outdir: framegenOutput, bundle: true, minify: true, format: 'iife', platform: 'browser', target: 'es2022', legalComments: 'linked' });
for (const file of ['rt_v7s.bin', 'rt_v7s.json']) {
  await copyFile(path.join(root, 'node_modules/framegen/weights', file), path.join(framegenOutput, file));
}
await copyFile(path.join(root, 'node_modules/framegen/LICENSE'), path.join(framegenOutput, 'LICENSE.txt'));
await copyFile(path.join(root, 'lib/framegen/WEIGHTS_LICENSE.md'), path.join(framegenOutput, 'WEIGHTS_LICENSE.md'));
console.log('Built local frame interpolation worker and model.');

const audioOutput = path.join(root, 'public/audio/v1');
await mkdir(audioOutput, { recursive: true });
await build({ absWorkingDir: root, entryPoints: ['lib/audio/normalizer.worklet.ts'],
  outdir: audioOutput, bundle: true, minify: true, format: 'iife', platform: 'browser', target: 'es2022' });
console.log('Built local loudness normalization worklet.');
