/// <reference types="@webgpu/types" />
import WebSR from '@websr/websr';
import { ASSET_ROOT, neuralFits, neuralModel, type ContentMode, type NetworkSize } from './policy';

// Bundled with the fixes in scripts/websr-patches.mjs.
// One worker owns one instance: WebSR's global context cannot cross players.
let canvas: OffscreenCanvas;
let device: GPUDevice | undefined;
// Retain the GPU and adapter alongside the device for the worker lifetime.
const gpu = navigator.gpu;
let adapter: GPUAdapter | null = null;
let model: WebSR | undefined;
let key = '';
const weights = new Map<string, unknown>();
/**
 * WebSR's largest buffer allowance, so that it never splits a picture into
 * tiles: a tile at the picture's edge reads black beyond it. `neuralFits` and
 * the network ladder keep the actual use under 400 MB.
 */
const UNTILED = { tier: 3, isMobile: false, type: 'ASSUMED', fps: 0, gpu: '' };
let busy = false;

async function reset() {
  // Keep the device alive across content and resolution changes: upstream's
  // destroy() ends the device, and its cleanup() leaves the layers' own buffers.
  if (model?.context) {
    model.context.cleanup();
    for (const layer of model.network?.layers ?? []) for (const buffer of Object.values(layer.buffers)) buffer.destroy();
    model.context.context.unconfigure();
  }
  model = undefined;
  key = '';
}

async function initialize(width: number, height: number, mode: ContentMode, size: NetworkSize) {
  if (!neuralFits(width, height)) throw new Error('Source exceeds neural processing budget');
  await reset();
  if (!gpu) throw new Error('WebGPU unavailable');
  // The fast GPU: on a machine with integrated and discrete graphics,
  // 'low-power' picked the integrated one for a full-rate neural workload.
  adapter ??= await gpu.requestAdapter({ powerPreference: 'high-performance' });
  if (!adapter || adapter.limits.maxStorageBufferBindingSize < width * height * 16 ||
      adapter.limits.maxTextureDimension2D < Math.max(width, height) * 2) throw new Error('GPU limits exceeded');
  if (!device) {
    device = await adapter.requestDevice();
    const ownedDevice = device;
    void device.lost.then(info => {
      if (device === ownedDevice && info.reason !== 'destroyed') self.postMessage({ type: 'fatal', error: `GPU connection lost: ${info.message}` });
    });
    device.addEventListener('uncapturederror', () => {
      if (device === ownedDevice) self.postMessage({ type: 'fatal', error: 'GPU rendering failed' });
    });
  }
  const { network, file } = neuralModel(size, mode);
  if (!weights.has(file)) {
    const response = await fetch(`${ASSET_ROOT}/${file}`, { signal: AbortSignal.timeout(15_000) });
    if (!response.ok) throw new Error('Enhancement model could not be loaded');
    weights.set(file, await response.json());
  }
  device.pushErrorScope('validation');
  let scopeError: GPUError | null;
  try {
    model = new WebSR({ canvas, gpu: device, weights: weights.get(file), network_name: network,
      resolution: { width, height }, tier: UNTILED });
  } finally {
    scopeError = await device.popErrorScope();
  }
  if (scopeError) throw new Error(scopeError.message);
  key = `${width}:${height}:${mode}:${size}`;
}

self.onmessage = async (event: MessageEvent) => {
  const { id, type, frame, mode, size } = event.data as {
    id: number; type: string; frame?: VideoFrame | ImageBitmap; mode: ContentMode; size: NetworkSize; canvas?: OffscreenCanvas;
  };
  if (type === 'dispose') { await reset(); device?.destroy(); self.close(); return; }
  if (type === 'init') { canvas = event.data.canvas; self.postMessage({ id }); return; }
  if (!frame) return;
  if (busy) { frame.close(); self.postMessage({ id, error: 'Renderer busy' }); return; }
  busy = true;
  try {
    // A VideoFrame is sampled in place (importExternalTexture); a bitmap is copied.
    const width = frame instanceof VideoFrame ? frame.displayWidth : frame.width;
    const height = frame instanceof VideoFrame ? frame.displayHeight : frame.height;
    const nextKey = `${width}:${height}:${mode}:${size}`;
    const changed = nextKey !== key;
    if (changed) await initialize(width, height, mode, size);
    const start = performance.now();
    await model!.render(frame);
    // render() only submits commands. Wait for actual GPU completion, bounding
    // in-flight frames and measuring execution rather than submission time.
    await device!.queue.onSubmittedWorkDone();
    self.postMessage({ id, ms: performance.now() - start, changed });
  } catch (error) {
    self.postMessage({ id, error: error instanceof Error ? error.message : 'Neural rendering failed' });
  } finally { frame.close(); busy = false; }
};
