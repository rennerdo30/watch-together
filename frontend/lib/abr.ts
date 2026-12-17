/**
 * Latency-aware bandwidth sampling for Shaka's adaptive bitrate logic.
 *
 * Every segment travels viewer -> Cloudflare -> tunnel -> origin -> CDN, so
 * a request waits several hundred milliseconds before its first byte
 * arrives. Shaka hands the ABR manager one sample per progress event, and
 * the first event of each request is timed from the moment the request was
 * sent, so the whole wait is charged against the handful of bytes that
 * event carried. Small segments — exactly what a low rendition produces —
 * are dominated by that wait, so the estimate stays low and the player
 * never learns that a higher rendition would stream comfortably. Manual
 * 1080p playing fine while auto sits at 360p is this trap.
 *
 * The correction subtracts the time to first byte from the first sample of
 * each request, leaving the time the bytes actually took to arrive. dash.js
 * does the same by default ("dead time" removal). Only subtract latency
 * when the remaining transfer interval is measurable: otherwise an origin
 * that delivers a buffered body with its headers looks arbitrarily fast.
 */

import {
    ABR_CACHE_LOAD_THRESHOLD_MS,
    DROPPED_FRAMES_FLOOR_HEIGHT,
    OPENING_PLAN_AUDIO_BPS,
    SHAKA_ABR_MIN_SAMPLE_BYTES,
    SHAKA_ABR_MIN_TOTAL_BYTES,
    SHAKA_BANDWIDTH_DOWNGRADE_TARGET,
    SHAKA_PREFERRED_VIDEO_CODECS,
} from './constants';

/** The fields of a Shaka request the sampler reads. */
export interface SampledRequest {
    /** 1-based progress-event counter within one request attempt. */
    packetNumber?: number | null;
    /** Milliseconds from sending the request until its headers arrived. */
    timeToFirstByte?: number | null;
}

/**
 * The time a sample should be charged with, in milliseconds.
 *
 * Only the first progress event of a request includes the wait for headers;
 * later events measure pure transfer and pass through unchanged. A sample
 * already under the cache threshold passes through so Shaka can drop it as
 * a cache hit. If the body arrived with its headers, retain the original
 * elapsed time: a synthetic minimum would fabricate a fast transfer.
 */
export function sampleTimeMs(deltaTimeMs: number, request: SampledRequest | undefined): number {
    if (!Number.isFinite(deltaTimeMs) || deltaTimeMs < ABR_CACHE_LOAD_THRESHOLD_MS) return deltaTimeMs;
    const timeToFirstByte = request?.timeToFirstByte;
    if (timeToFirstByte == null || !Number.isFinite(timeToFirstByte) || timeToFirstByte <= 0) {
        return deltaTimeMs;
    }
    const packetNumber = request?.packetNumber;
    if (packetNumber != null && packetNumber > 1) return deltaTimeMs;
    const transferTimeMs = deltaTimeMs - timeToFirstByte;
    return transferTimeMs >= ABR_CACHE_LOAD_THRESHOLD_MS ? transferTimeMs : deltaTimeMs;
}

/**
 * Whether Shaka may ban the playing rung because it dropped too many frames.
 *
 * A ban only goes ahead when it leaves another rung at or above `floor` and
 * below the one playing, so a series of bans stops at `floor`. A rung at or
 * under `floor` is never banned for dropped frames. If the playing height is
 * unknown, nothing is banned: skipping a ban costs a few dropped frames,
 * while a wrong ban can cost the picture.
 */
export function mayBanForDroppedFrames(
    currentHeight: number,
    availableHeights: readonly number[],
    floor: number = DROPPED_FRAMES_FLOOR_HEIGHT,
): boolean {
    if (!Number.isFinite(currentHeight) || currentHeight <= 0) return false;
    if (currentHeight <= floor) return false;
    return availableHeights.some((h) => Number.isFinite(h) && h >= floor && h < currentHeight);
}

/** The fields of a Shaka variant the dropped-frames floor reads. */
interface FloorVariant {
    video?: { height?: number | null } | null;
}

type DisableStreamCallback = (type: string, banDuration: number) => void;

/** The methods used to sample and read Shaka's bandwidth estimator. */
export interface AbrManagerLike {
    init(switchCallback: (...args: never[]) => unknown, disableStreamCallback: DisableStreamCallback): void;
    chooseVariant(preferFastSwitching?: boolean): FloorVariant | null;
    setVariants(variants: FloorVariant[], isLowLatency?: boolean): boolean;
    setMediaElement(mediaElement: HTMLMediaElement): void;
    getBandwidthEstimate(): number;
    segmentDownloaded(
        deltaTimeMs: number,
        numBytes: number,
        allowSwitch: boolean,
        request?: SampledRequest,
        context?: unknown,
    ): void;
}

/** The slice of the Shaka module the factory needs. */
export interface ShakaAbrModule {
    abr: { SimpleAbrManager: new () => AbrManagerLike };
}

/**
 * An `abrFactory` producing Shaka's default manager with latency-aware
 * sampling, and dropped-frame bans that stop at DROPPED_FRAMES_FLOOR_HEIGHT
 * (see `mayBanForDroppedFrames`). Everything else (variant choice, switch
 * timing, restrictions) is the stock implementation.
 */
export function latencyAwareAbrFactory(shaka: ShakaAbrModule, onEstimate: (bps: number) => void): () => AbrManagerLike {
    class LatencyAwareAbrManager extends shaka.abr.SimpleAbrManager {
        private measuredBytes = 0;
        private floorVariants: FloorVariant[] = [];
        private floorChosen: FloorVariant | null = null;
        private floorElement: HTMLMediaElement | null = null;

        // In SimpleAbrManager, disableStreamCallback is only called by the
        // dropped-frames check; failed segments are banned by the player
        // directly. So filtering here leaves network bans alone.
        init(switchCallback: (...args: never[]) => unknown, disableStreamCallback: DisableStreamCallback): void {
            super.init(switchCallback, (type, banDuration) => {
                if (type === 'video' && !mayBanForDroppedFrames(this.playingHeight(), this.availableHeights())) {
                    return;
                }
                disableStreamCallback(type, banDuration);
            });
        }

        chooseVariant(preferFastSwitching?: boolean): FloorVariant | null {
            const chosen = super.chooseVariant(preferFastSwitching);
            this.floorChosen = chosen;
            return chosen;
        }

        setVariants(variants: FloorVariant[], isLowLatency?: boolean): boolean {
            this.floorVariants = variants;
            return super.setVariants(variants, isLowLatency);
        }

        setMediaElement(mediaElement: HTMLMediaElement): void {
            this.floorElement = mediaElement;
            super.setMediaElement(mediaElement);
        }

        private playingHeight(): number {
            const chosen = this.floorChosen?.video?.height;
            if (typeof chosen === 'number' && chosen > 0) return chosen;
            const element = this.floorElement as HTMLVideoElement | null;
            return element?.videoHeight ?? 0;
        }

        private availableHeights(): number[] {
            return this.floorVariants.map((variant) => variant.video?.height ?? 0);
        }

        segmentDownloaded(
            deltaTimeMs: number,
            numBytes: number,
            allowSwitch: boolean,
            request?: SampledRequest,
            context?: unknown,
        ): void {
            const sampleMs = sampleTimeMs(deltaTimeMs, request);
            super.segmentDownloaded(sampleMs, numBytes, allowSwitch, request, context);
            // Until these thresholds are met, Shaka returns the opening guess.
            // Saving it would repeatedly discount memory without new evidence.
            if (Number.isFinite(sampleMs) && sampleMs >= ABR_CACHE_LOAD_THRESHOLD_MS &&
                Number.isFinite(numBytes) && numBytes >= SHAKA_ABR_MIN_SAMPLE_BYTES) {
                this.measuredBytes += numBytes;
                if (this.measuredBytes >= SHAKA_ABR_MIN_TOTAL_BYTES) {
                    onEstimate(this.getBandwidthEstimate());
                }
            }
        }
    }
    return () => new LatencyAwareAbrManager();
}


/**
 * The tallest rendition auto quality may pick for a drawing surface.
 *
 * `heights` are the ladder's rung heights (duplicates and zeros ignored);
 * `surfacePx` is the element height in device pixels. The floor is the
 * smallest rung that covers the surface — or the top rung when none does —
 * and `levelsAbove` rungs beyond it stay allowed for their bitrate.
 *
 * Returns null for an empty ladder, and for a surface that has not been
 * measured yet. A surface of zero is not a very small player: it is an
 * element the browser has not laid out — a tab that was never painted, for
 * instance. Treating it as a size would cap auto at the second-lowest rung
 * of the ladder, and that cap then survives until the element's CSS box
 * changes, which for a viewer who never resizes their window is the rest of
 * the session.
 */
export function autoQualityCap(heights: readonly number[], surfacePx: number, levelsAbove: number): number | null {
    if (!Number.isFinite(surfacePx) || surfacePx <= 0) return null;
    const rungs = Array.from(new Set(heights.filter((h) => Number.isFinite(h) && h > 0))).sort((a, b) => a - b);
    if (rungs.length === 0) return null;
    const covering = rungs.findIndex((h) => h >= surfacePx);
    const floor = covering === -1 ? rungs.length - 1 : covering;
    return rungs[Math.min(rungs.length - 1, floor + Math.max(0, levelsAbove))];
}

/** One rung of a quality ladder, as the resolve response describes it. */
export interface LadderRung {
    height: number;
    vcodec?: string | null;
    /** Declared bitrate in kbit/s, the unit yt-dlp reports. */
    tbr?: number | null;
}

/** A codec family Shaka may commit to; see SHAKA_PREFERRED_VIDEO_CODECS. */
export type CodecFamily = (typeof SHAKA_PREFERRED_VIDEO_CODECS)[number];

/**
 * The codec family the player will adapt within: the first preferred family
 * the ladder offers that this browser can decode. Undefined when none can be
 * determined — the ladder names no codecs, or the page cannot ask.
 */
export function preferredCodecFamily(
    ladder: readonly LadderRung[],
    isSupported: (vcodec: string) => boolean,
): CodecFamily | undefined {
    for (const family of SHAKA_PREFERRED_VIDEO_CODECS) {
        if (ladder.some((rung) => !!rung.vcodec && rung.vcodec.startsWith(family) && isSupported(rung.vcodec))) {
            return family;
        }
    }
    return undefined;
}

/** Whether this browser's Media Source Extensions can decode a video codec. */
export function mseSupportsVideoCodec(vcodec: string): boolean {
    if (typeof MediaSource === 'undefined') return false;
    try {
        return MediaSource.isTypeSupported(`video/mp4; codecs="${vcodec}"`);
    } catch {
        return false;
    }
}

export interface OpeningPlan {
    /** The rung the player is expected to open on. */
    height: number;
    codec?: CodecFamily;
}

/**
 * The rung a load is expected to open on, so the server can warm exactly its
 * bytes before the player asks for them.
 *
 * This mirrors Shaka's own opening choice closely enough to be useful, not
 * exactly: within the codec family the player will commit to, the tallest
 * rung at or below `cap` whose declared bitrate, plus a typical audio track,
 * fits the opening estimate with Shaka's downgrade margin — or the smallest
 * allowed rung when none fits. A rung with no declared bitrate is assumed to
 * fit. A wrong guess costs one warmed segment nobody fetches.
 */
export function openingPlan(
    ladder: readonly LadderRung[],
    cap: number | null,
    estimateBps: number,
    isSupported: (vcodec: string) => boolean = mseSupportsVideoCodec,
): OpeningPlan | null {
    const codec = preferredCodecFamily(ladder, isSupported);
    const rungs = ladder
        .filter((rung) => Number.isFinite(rung.height) && rung.height > 0)
        .filter((rung) => !codec || (!!rung.vcodec && rung.vcodec.startsWith(codec)))
        .sort((a, b) => a.height - b.height);
    if (rungs.length === 0) return null;
    const allowed = cap === null ? rungs : rungs.filter((rung) => rung.height <= cap);
    const candidates = allowed.length > 0 ? allowed : rungs.slice(0, 1);
    const fits = (rung: LadderRung) => {
        if (typeof rung.tbr !== 'number' || !Number.isFinite(rung.tbr) || rung.tbr <= 0) return true;
        const variantBps = rung.tbr * 1000 + OPENING_PLAN_AUDIO_BPS;
        return variantBps / SHAKA_BANDWIDTH_DOWNGRADE_TARGET <= estimateBps;
    };
    const affordable = candidates.filter(fits);
    const chosen = affordable.length > 0 ? affordable[affordable.length - 1] : candidates[0];
    return codec ? { height: chosen.height, codec } : { height: chosen.height };
}
