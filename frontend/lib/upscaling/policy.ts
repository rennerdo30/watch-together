export type UpscaleMode = 'off' | 'auto' | 'animation' | 'general';
export type ContentMode = 'animation' | 'general';
export const ASSET_ROOT = '/upscaling/v2';

export function parseUpscaleMode(value: string | null): UpscaleMode {
  return value === 'auto' || value === 'animation' || value === 'general' ? value : 'off';
}

/** Keep allocations bounded even on large, high-DPI displays. */
export function outputSize(width: number, height: number, displayWidth: number, displayHeight: number, dpr: number) {
  if (![width, height, displayWidth, displayHeight, dpr].every(n => Number.isFinite(n) && n > 0)) return null;
  const scale = Math.min(2, Math.min(displayWidth / width, displayHeight / height) * Math.min(dpr, 2),
    4096 / Math.max(width, height), Math.sqrt(3840 * 2160 / (width * height)));
  if (scale <= 1.05) return null;
  return { width: Math.round(width * scale), height: Math.round(height * scale) };
}

export function neuralFits(width: number, height: number) {
  return width > 0 && height > 0 && width * height <= 1920 * 1080 && Math.max(width, height) <= 2048;
}

/** The networks, cheapest first. A bigger one draws cleaner lines and texture. */
export type NetworkSize = 's' | 'm' | 'l';

/**
 * The networks worth climbing to for each kind of content. For live action the
 * large one measured no better than the medium at almost three times the cost.
 */
const NETWORK_LADDER: Record<ContentMode, readonly NetworkSize[]> = {
  animation: ['s', 'm', 'l'],
  general: ['s', 'm'],
};
/** What the next network costs, relative to the one before it (measured, rounded up). */
const NEXT_NETWORK_COST: Record<NetworkSize, number> = { s: 3.7, m: 3, l: Infinity };
/** The large network's buffers pass 300 MB above 720p. */
const LARGE_NETWORK_MAX_PIXELS = 1280 * 720;
/** Climb only when the next network is expected to stay this far inside the time limit. */
const CLIMB_HEADROOM = 0.75;
const CLIMB_SAMPLES = 30;

/** The model file and network for a size and kind of content. */
export function neuralModel(size: NetworkSize, mode: ContentMode) {
  return { network: `anime4k/cnn-2x-${size}` as const, file: `cnn-2x-${size}-${mode === 'animation' ? 'an' : 'rl'}.json` };
}

/** How long one frame may take before processing counts as too slow for this video. */
export function frameTimeLimit(frameIntervalMs: number) {
  return Math.min(40, Math.max(8, frameIntervalMs * 0.65));
}

/**
 * Which network this device can afford, found by measuring rather than guessing.
 *
 * Starts on the smallest, which every GPU that passes the capability check
 * handles, and climbs one step at a time while the measured frame time leaves
 * room for the next. A step that turns out too slow is taken back and not tried
 * again at this picture size.
 */
export class NetworkLadder {
  size: NetworkSize = 's';
  private samples: number[] = [];
  private refused = new Set<NetworkSize>();

  /** A new picture size changes every cost. */
  reset() { this.size = 's'; this.samples = []; this.refused.clear(); }

  /** One steady frame's cost. Returns true when `size` moved up. */
  observe(renderMs: number, frameIntervalMs: number, pixels: number, mode: ContentMode): boolean {
    const ladder = NETWORK_LADDER[mode];
    const next = ladder[ladder.indexOf(this.size) + 1];
    if (!next || this.refused.has(next) || (next === 'l' && pixels > LARGE_NETWORK_MAX_PIXELS)) return false;
    this.samples.push(renderMs);
    if (this.samples.length < CLIMB_SAMPLES) return false;
    const median = this.samples.sort((a, b) => a - b)[CLIMB_SAMPLES >> 1];
    this.samples = [];
    if (median * NEXT_NETWORK_COST[this.size] > frameTimeLimit(frameIntervalMs) * CLIMB_HEADROOM) return false;
    this.size = next;
    return true;
  }

  /** The current network is too slow. Returns false when there is no smaller one. */
  stepDown(): boolean {
    if (this.size === 's') return false;
    this.refused.add(this.size);
    this.size = this.size === 'l' ? 'm' : 's';
    this.samples = [];
    return true;
  }

  /** The kind of content changed; keep to the networks it uses. */
  fit(mode: ContentMode) {
    const ladder = NETWORK_LADDER[mode];
    if (!ladder.includes(this.size)) { this.size = ladder[ladder.length - 1]; this.samples = []; }
  }
}

/** The bundled MobileNet emits logits, not normalized probabilities. */
export function animationProbability(realLogit: number, animationLogit: number) {
  if (!Number.isFinite(realLogit) || !Number.isFinite(animationLogit)) throw new Error('Invalid classifier logits');
  return 1 / (1 + Math.exp(realLogit - animationLogit));
}

/** Model outputs are [real life, animation]. Uncertainty always favors general. */
export class ContentSelection {
  mode: ContentMode = 'general';
  private candidate: ContentMode = 'general';
  private votes = 0;
  private switchedAt = -Infinity;

  observe(animationProbability: number, now: number): ContentMode {
    const confident = animationProbability >= 0.8 ? 'animation' : animationProbability <= 0.2 ? 'general' : null;
    if (!Number.isFinite(animationProbability) || animationProbability < 0 || animationProbability > 1 || !confident) {
      this.votes = 0;
      return this.mode;
    }
    this.votes = confident === this.candidate ? this.votes + 1 : 1;
    this.candidate = confident;
    if (this.votes >= 3 && confident !== this.mode && now - this.switchedAt >= 20_000) {
      this.mode = confident;
      this.switchedAt = now;
      this.votes = 0;
    }
    return this.mode;
  }
}

/** Sustained slowness, not a single compilation spike, triggers degradation. */
export class RenderBudget {
  private samples = 0;
  private slow = 0;
  observe(renderMs: number, frameIntervalMs: number) {
    this.samples++;
    if (renderMs > frameTimeLimit(frameIntervalMs)) this.slow++;
    if (this.samples < 45) return false;
    const overloaded = this.slow / this.samples > 0.3;
    this.samples = this.slow = 0;
    return overloaded;
  }
}
