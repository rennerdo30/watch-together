# Client-side video enhancement (beta)

Open **Quality and sync settings → Video enhancement** in the player. The
feature is off by default. Auto, Animation, and General / live action are saved
locally for this viewer; they are never broadcast to the room.

All processing and classification run on the viewer's device. The backend
continues delivering the original stream and static scripts/models. There is
no inference endpoint, frame upload, runtime CDN or vendor-specific SDK.

## Capabilities

Runtime checks apply equally to AMD, NVIDIA, Intel, Apple Silicon and mobile GPUs:

- WebGPU plus transferable OffscreenCanvas: an Anime4K CNN, with Anime4K's
  animation or WebSR's live-action weights, at 2× source resolution. The size of
  the network follows what the device can afford; see below.
- Otherwise, or after neural failure/overload: WebGL 2 bicubic scaling with
  restrained sharpening. This is a spatial filter, not FSR or neural reconstruction.
- No usable GPU, inaccessible frames, or sustained spatial overload: original
  video. Turning Off and back on retries after failure.

One frame is processed at a time. Actual completion times govern fallback, not
GPU vendor or user-agent guesses. Output is capped at 2×, 4096 pixels per axis,
and roughly 4K total pixels. Neural input is limited to 1080p within GPU limits.
Processing is skipped when the display does not need enlargement. Fullscreen
on the player container preserves enhancement; native video fullscreen and
picture-in-picture use the original picture.

Decoded frames must be accessible regardless of provider. Same-origin proxied
streams work without changing the player's CORS mode. Direct external streams
may remain playable while rejecting processing; original playback continues.
Protected media and native captions bypass enhancement. Recognized HDR transfer
functions also bypass the 8-bit pipeline; browsers vary in exposing this metadata,
so HDR fidelity is not certified by the beta.

## Which network

Every viewer starts on the small network. After 30 steady frames the median
frame time decides whether the next one would stay inside 75% of the time limit
(65% of the frame interval, at most 40 ms); if so it is loaded and measured in
turn. One that proves too slow is taken back and not tried again until the
picture size changes. Animation goes small, medium, large (large up to 720p
only); General stops at medium.

Measured on an Apple M6, 720p input, and scored against the 1080p original after
shrinking to 540p and compressing (H.264, CRF 25). VMAF NEG does not reward
sharpening, plain VMAF does. Eight clips, six frames each: three drawn, two
computer-generated, three live action.

| Network | ms per frame | Drawn NEG / VMAF | CG NEG / VMAF | Live NEG / VMAF |
|---|---|---|---|---|
| bicubic scaling | – | 81.9 / 84.1 | 77.5 / 79.8 | 79.6 / 81.8 |
| small, animation | 1.6 | 85.6 / 88.8 | 80.9 / 83.8 | 82.2 / 85.0 |
| medium, animation | 5.3 | 85.8 / 93.4 | 81.7 / 89.0 | 82.7 / 88.3 |
| large, animation | 14 | 86.3 / 93.0 | 82.8 / 88.7 | 83.7 / 88.6 |
| small, live action | 1.6 | 85.1 / 88.7 | 79.9 / 83.6 | 82.1 / 85.5 |
| medium, live action | 5.3 | 85.4 / 92.6 | 81.2 / 87.8 | 82.6 / 88.3 |
| large, live action | 14 | 85.7 / 93.2 | 81.6 / 88.7 | 82.8 / 88.6 |
| `websr/cnn-m` | 42 | 82.0 / 97.5 | 78.4 / 93.5 | 78.7 / 90.6 |
| `websr/cnn-l` | 112 | 82.0 / 97.6 | 77.8 / 94.3 | 77.7 / 90.7 |

WebSR's own larger networks (and `websr/gan-s`) are too slow for playback, and
score below the small network on NEG: much of their gain is added sharpness.

## Automatic selection

Auto samples a 224×224 center crop every five seconds during playback. WebSR's
MobileNetV3 classifier executes in a separate, single-threaded LiteRT WASM worker.
Its logits are normalized with a stable two-class softmax. Switching requires
three consecutive results with at least 80% confidence and at least 20 seconds
since the previous switch. Uncertain results keep the current mode, initially
General. Gaming and mixed content are not separate classes. Manual selection
always wins; classifier failure keeps General and explains the limitation.

Auto downloads approximately 13 MB of classifier/runtime files before compression
on first use. Manual modes do not load these files. Model accuracy and perceived
quality vary, particularly on mixed content and compressed live-action footage.

## Playback isolation

The hook depends only on the actual media element, source identity and local mode.
It does not depend on heartbeats, playback position or play state. The controller
never writes source/time/rate/volume or calls play/pause. It hides stale output
during seeks, releases render resources in hidden tabs, and cleans up workers on
unmount or mode changes. Deadlines and generation checks reject late asynchronous
work. Spatial GPU fences yield instead of blocking playback with gl.finish().

One neural worker owns one WebSR global context. It rebuilds model resources on
dimension/content changes, releases owned textures and buffers, and retains the
GPU device. Validation errors and device loss trigger fallback.

## Asset build and upstream fixes

`npm run build:upscaling` runs before dev and production builds. It generates
`public/upscaling/v2/` from lockfile-pinned npm dependencies and the model files
in `models/`, without downloading anything. WebSR's npm package has carried no
weights since 0.1; those here come from its v0.2.0 tag, and the build checks
them against `models/SHA256SUMS`. Docker already copies these public assets. Generated files
are ignored in Git. Keep THIRD_PARTY_NOTICES.txt with distributed assets.

`scripts/websr-patches.mjs` fixes the picture's edges in WebSR's published bundle:
convolutions repeat the edge pixel instead of reading the neighbouring row or
black, and display sampling is clamped. A bundle the patches do not fit fails the
build, so dependency upgrades cannot silently discard them. The worker also asks
for a buffer budget that never splits a picture into tiles, because a tile at the
picture's edge reads black beyond it.

Classic workers are intentional: LiteRT uses importScripts and resolves WASM
relative to the worker URL. Runtime files must live alongside the worker. Bump
ASSET_ROOT and the build output path together when changing the worker protocol.

## Sharing the GPU (a game on another screen)

A page cannot see other programs or the GPU's load. It can see its own work:
`lib/gpu-contention.ts` compares each frame's cost with the cost on an idle GPU
(motion smoothing: the first-use measurement; upscaling: the median of its first
30 frames). Work sustained at twice that, and at least 4 ms more, means the GPU
is shared, typically with a game. Processing then steps aside, the original
picture shows, and a notice over the player says why. A probe every three
seconds times the same work; two normal probes bring processing back. Slowness
from contention does not lower the size or drop the neural model for good.

## Verification and beta limits

```
npm run test:e2e -- e2e/enhancement-policy.spec.ts e2e/video-enhancement.spec.ts e2e/playback-stability.spec.ts
npm run build
```

Actual-worker tests run the shipped models, test neural output color/orientation,
and change models and dimensions. Neural tests use full Chromium's new headless
mode and skip only if no adapter exists; headless-shell may expose an unusable
adapter. Other tests exercise fallback, lifecycle, local mode selection, phone
layout and unchanged media identity/manifest requests.

Automated tests cannot certify every driver/device. Before promoting the beta
to a default feature, validate sustained playback, perceptual quality, battery
and thermal behavior on physical AMD, NVIDIA, Intel, Apple, Android and iOS
devices with representative real streams.
