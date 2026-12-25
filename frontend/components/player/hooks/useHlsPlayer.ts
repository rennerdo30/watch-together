import { reportClientError, reportPlayerError } from '@/lib/client-errors';

import { useRef, useEffect, useCallback, useState, useMemo } from 'react';
import type { default as HlsEngine, LevelDetails } from 'hls.js';

import { startPlayback, type PlaybackStart } from '@/lib/playback';
import { liveSyncTargetSeconds } from '@/lib/live-latency';
import { edgeWaitingStreamController, mediaIsWaitingAtLiveEdge } from '@/lib/live-edge';
import { RetryBudget } from '@/lib/retry-budget';
import {
    HLS_BACK_BUFFER_SECONDS,
    HLS_BUFFER_LENGTH_SECONDS,
    HLS_BUFFER_SIZE_BYTES,
    HLS_MAX_BUFFER_LENGTH_SECONDS,
    HLS_RETRY_BUDGET_REFILL_MS,
    LIVE_EDGE_STALL_RELOAD_MS,
    LIVE_STALL_RELOAD_MS,
    LIVE_SYNC_MAX_PLAYBACK_RATE,
} from '@/lib/constants';

export interface UseHlsPlayerOptions {
    videoRef: React.RefObject<HTMLVideoElement | null>;
    src: string;
    enabled: boolean;
    autoPlay?: boolean;
    initialTime?: number;
    isLive?: boolean;
    onManifestParsed?: (levels: HlsQualityLevel[]) => void;
    onError?: (error: string) => void;
    /**
     * The CDN rejected the source outright (403/410). Retrying the same URL
     * cannot succeed — the signed token in it has expired, which is routine
     * for long-running live streams. The owner should re-resolve and hand
     * this hook a fresh src.
     */
    onSourceExpired?: () => Promise<void>;
    onLoadingChange?: (isLoading: boolean) => void;
    onBufferingChange?: (isBuffering: boolean) => void;
    /** How autoplay actually went; see `lib/playback`. */
    onPlaybackStart?: (outcome: PlaybackStart) => void;
}

export interface HlsQualityLevel {
    height: number;
    bitrate: number;
    index: number;
}

export interface HlsStats {
    bandwidth: number;
    videoCodec: string;
    audioCodec: string;
    totalBytes: number;
}

export interface UseHlsPlayerReturn {
    isLoading: boolean;
    isBuffering: boolean;
    qualities: HlsQualityLevel[];
    /** Selected level, or -1 while adaptive quality is enabled. */
    currentLevel: number;
    stats: HlsStats;
    setLevel: (index: number) => void;
}

/**
 * Custom hook for HLS.js playback.
 * 
 * Handles:
 * - HLS.js initialization and lifecycle
 * - Quality level management
 * - Stats tracking
 * - Native HLS fallback (Safari)
 */
export function useHlsPlayer(options: UseHlsPlayerOptions): UseHlsPlayerReturn {
    const {
        videoRef,
        src,
        enabled,
        autoPlay = false,
        initialTime = 0,
        isLive = false,
        onManifestParsed,
        onError,
        onSourceExpired,
        onLoadingChange,
        onBufferingChange,
        onPlaybackStart,
    } = options;

    // HLS instance ref
    const hlsRef = useRef<HlsEngine | null>(null);
    const isAutoPlayingRef = useRef(false);
    const recoveryTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
    const recoverStalledLiveRef = useRef<(() => void) | null>(null);
    const lastSrcRef = useRef<string>('');
    // One expiry report per source: the re-resolve it triggers swaps the src,
    // which resets this. Without the guard a burst of segment 403s would
    // spam the owner with refresh requests.
    const sourceExpiredRef = useRef(false);
    const MAX_RETRIES = 3;
    // Created once, not on every render; the instance itself is mutable.
    const [retryBudget] = useState(() => new RetryBudget(MAX_RETRIES, HLS_RETRY_BUDGET_REFILL_MS));
    const RETRY_COOLDOWN_MS = 2000;
    // Upstream verdicts that a retry of the same URL can never change: the
    // signed token in the URL is dead (403) or the resource is gone (410).
    const EXPIRED_SOURCE_HTTP_CODES = [403, 410];

    // Use refs for callbacks to avoid recreating initHls on every render
    const callbackRefs = useRef({
        onManifestParsed,
        onError,
        onSourceExpired,
        onLoadingChange,
        onBufferingChange,
        onPlaybackStart,
    });
    useEffect(() => {
        callbackRefs.current = {
            onManifestParsed,
            onError,
            onSourceExpired,
            onLoadingChange,
            onBufferingChange,
            onPlaybackStart,
        };
    }, [onManifestParsed, onError, onSourceExpired, onLoadingChange,
        onBufferingChange, onPlaybackStart]);

    // State
    const [isLoading, setIsLoading] = useState(true);
    const [isBuffering, setIsBuffering] = useState(false);
    const [qualities, setQualities] = useState<HlsQualityLevel[]>([]);
    const [currentLevel, setCurrentLevel] = useState(-1);
    // The viewer's own quality pick, as a picture height, for as long as they
    // watch this video. Level indices belong to one parsed playlist; the
    // player is rebuilt or reloaded whenever a live stream's link is
    // refreshed or a playlist fails, and each time it used to start on Auto
    // again — a manual pick quietly undone. Null means Auto.
    const manualHeightRef = useRef<number | null>(null);
    const [stats, setStats] = useState<HlsStats>({
        bandwidth: 0,
        videoCodec: '',
        audioCodec: '',
        totalBytes: 0,
    });

    const isNativeHls = useMemo(() => {
        if (typeof window === 'undefined') return false;
        const testVideo = document.createElement('video');
        return testVideo.canPlayType('application/vnd.apple.mpegurl') === 'probably';
    }, []);

    /**
     * Check if source is HLS
     */
    const isHlsSource = useCallback((url: string): boolean => {
        return url.includes('.m3u8') || url.includes('.m3u') || url.includes('manifest');
    }, []);

    /**
     * Set quality level
     */
    const setLevel = useCallback((index: number) => {
        if (hlsRef.current) {
            // Returning to Auto only changes selection for future requests.
            // currentLevel flushes the buffer, including when assigned -1.
            if (index === -1) hlsRef.current.loadLevel = -1;
            else hlsRef.current.currentLevel = index;
            manualHeightRef.current = index === -1 ? null : (hlsRef.current.levels[index]?.height || null);
            setCurrentLevel(index);
        }
    }, []);

    /**
     * Initialize HLS.js player or direct video playback. `Hls` is the loaded
     * engine, or null for a source that does not need it.
     */
    const initHls = useCallback((Hls: typeof HlsEngine | null) => {
        const video = videoRef.current;
        if (!video || !src || !enabled) return;

        // Prevent re-initialization with the same source
        if (lastSrcRef.current === src) {
            return;
        }
        lastSrcRef.current = src;

        if (recoveryTimerRef.current !== null) {
            clearTimeout(recoveryTimerRef.current);
            recoveryTimerRef.current = null;
        }

        // Destroy existing HLS instance
        if (hlsRef.current) {
            hlsRef.current.destroy();
            hlsRef.current = null;
        }

        setCurrentLevel(-1);
        setIsLoading(true);
        callbackRefs.current.onLoadingChange?.(true);

        // For non-HLS sources (direct MP4, etc.), use native video element
        if (!isHlsSource(src)) {
            console.log('[Player] Using native playback for:', src.slice(0, 80));
            video.src = src;
            video.load();

            const onLoadedMetadata = () => {
                setIsLoading(false);
                callbackRefs.current.onLoadingChange?.(false);

                if (initialTime > 0 && Number.isFinite(initialTime)) {
                    video.currentTime = initialTime;
                }

                if (autoPlay) {
                    const savedMuted = localStorage.getItem('w2g-player-muted') === 'true';
                    video.muted = savedMuted;

                    isAutoPlayingRef.current = true;
                    // Reported rather than logged: a browser that refuses to
                    // autoplay leaves this viewer behind the rest of the room,
                    // and only the UI can ask for the gesture it wants.
                    startPlayback(video)
                        .then((outcome) => callbackRefs.current.onPlaybackStart?.(outcome))
                        .finally(() => {
                            setTimeout(() => { isAutoPlayingRef.current = false; }, 1000);
                        });
                }
            };

            const handleError = () => {
                reportClientError({ source: 'media', message: video.error?.message || 'Native playback error', code: video.error?.code });
                console.error('[Player] Native playback error');
                callbackRefs.current.onError?.('Failed to load video');
                setIsLoading(false);
                callbackRefs.current.onLoadingChange?.(false);
            };

            video.addEventListener('loadedmetadata', onLoadedMetadata, { once: true });
            video.addEventListener('error', handleError, { once: true });
            return;
        }

        if (Hls?.isSupported()) {
            const hls = new Hls({
                enableWorker: true,
                lowLatencyMode: isLive,
                // Nothing this player is handed carries HLS interstitials —
                // yt-dlp resolves a plain media playlist — and hls.js's
                // interstitial controller answers `startLoad(position)` by
                // restarting the primary stream at the position *it* last
                // resolved, which silently undoes the live alignment below.
                enableInterstitialPlayback: false,
                // A live playhead that catches up with a late playlist waits
                // for the next segment instead of being sent back to replay
                // the last few seconds; see lib/live-edge.
                streamController: edgeWaitingStreamController(Hls),
                // How far ahead playback is carried without the network;
                // see the constants for what bounds it.
                backBufferLength: HLS_BACK_BUFFER_SECONDS,
                maxBufferLength: HLS_BUFFER_LENGTH_SECONDS,
                maxMaxBufferLength: HLS_MAX_BUFFER_LENGTH_SECONDS,
                maxBufferSize: HLS_BUFFER_SIZE_BYTES,
                // How far behind the edge to play is not configured here: it
                // is derived from the playlist once one has been read, below.
                // hls.js only trims latency by playing slightly fast while
                // low-latency mode is on — its latency controller ignores the
                // rate outright when it is off — so the flag earns its place
                // even on playlists without LL-HLS parts.
                maxLiveSyncPlaybackRate: LIVE_SYNC_MAX_PLAYBACK_RATE,
                // Quality selection
                startLevel: -1,                 // Auto-select initial quality
                abrBandWidthFactor: 0.9,        // Conservative quality selection
                abrBandWidthUpFactor: 0.7,      // Cautious quality upgrades
                // Retry configuration
                fragLoadingRetryDelay: 1000,
                manifestLoadingRetryDelay: 1000,
                levelLoadingRetryDelay: 1000,
                manifestLoadingTimeOut: 20000,
                fragLoadingTimeOut: 20000,
            });

            const stopWithError = (message = 'Playback failed after multiple retries. Please try refreshing.') => {
                if (hlsRef.current && hlsRef.current !== hls) return;
                if (recoveryTimerRef.current !== null) clearTimeout(recoveryTimerRef.current);
                recoveryTimerRef.current = null;
                recoverStalledLiveRef.current = null;
                setIsLoading(false);
                setIsBuffering(false);
                callbackRefs.current.onLoadingChange?.(false);
                callbackRefs.current.onBufferingChange?.(false);
                callbackRefs.current.onError?.(message);
                if (hlsRef.current === hls) hls.destroy();
                hlsRef.current = null;
            };
            const scheduleRecovery = (recover: () => void) => {
                if (hlsRef.current !== hls || recoveryTimerRef.current !== null) return;
                if (!retryBudget.spend()) {
                    stopWithError();
                    return;
                }
                recoveryTimerRef.current = setTimeout(() => {
                    recoveryTimerRef.current = null;
                    if (hlsRef.current === hls) recover();
                }, RETRY_COOLDOWN_MS);
            };
            recoverStalledLiveRef.current = () => scheduleRecovery(() => hls.loadSource(src));

            // === HOW FAR BEHIND THE LIVE EDGE TO PLAY ===
            // Only the playlist knows: `#EXT-X-TARGETDURATION` is an upper
            // bound (Twitch declares 6 for 2-second segments), so the target
            // comes from the segment durations and the window they span, and
            // is re-derived whenever the playlist changes — a stream that
            // switches segment length keeps a sensible cushion.
            let appliedLiveSync = 0;
            let liveSyncAligned = false;
            const applyLiveSyncTarget = (details: LevelDetails) => {
                if (!details.live) return;
                const target = liveSyncTargetSeconds({
                    segmentDurations: details.fragments.map((fragment) => fragment.duration),
                    targetDuration: details.targetduration,
                    windowDuration: details.totalduration,
                });
                if (target === appliedLiveSync) return;
                appliedLiveSync = target;
                // The setter, not `config.liveSyncDuration`: it is what makes
                // the latency controller prefer this over the playlist's own
                // HOLD-BACK and over the duration-count default.
                hls.targetLatency = target;
                console.log(
                    `[HLS] Live sync target ${target.toFixed(1)}s behind the edge ` +
                    `(${details.fragments.length} segments, declared target ${details.targetduration}s, ` +
                    `window ${details.totalduration.toFixed(1)}s)`
                );
                // hls.js had already chosen where to start — from the
                // declared target duration — before this first playlist
                // reached us: its own handler for the event runs first, and
                // the starting fragment is picked only once. Restart the load
                // at the derived position while nothing is buffered and the
                // element has not moved, so a viewer sees nothing of it.
                if (liveSyncAligned) return;
                liveSyncAligned = true;
                const syncPosition = hls.liveSyncPosition;
                if (syncPosition !== null) hls.startLoad(syncPosition);
            };
            hls.on(Hls.Events.LEVEL_LOADED, (_, data) => applyLiveSyncTarget(data.details));
            hls.on(Hls.Events.LEVEL_UPDATED, (_, data) => applyLiveSyncTarget(data.details));

            hls.loadSource(src);
            hls.attachMedia(video);

            hls.on(Hls.Events.MANIFEST_PARSED, (_, data) => {
                setIsLoading(false);
                callbackRefs.current.onLoadingChange?.(false);

                console.log('[HLS] Manifest parsed:', data.levels.length, 'levels');

                // Extract unique quality levels
                const levels = data.levels.map((level, index) => ({
                    height: level.height || 0,
                    bitrate: level.bitrate || 0,
                    index,
                }));

                // Filter duplicates and sort by bitrate (descending)
                const uniqueLevels = levels.filter((l, i, self) =>
                    i === self.findIndex(t => t.height === l.height && t.bitrate === l.bitrate)
                ).sort((a, b) => b.bitrate - a.bitrate);

                setQualities(uniqueLevels);
                callbackRefs.current.onManifestParsed?.(uniqueLevels);

                // A manual pick outlives a rebuilt or reloaded player: the
                // same height again, or the tallest rung under it if this
                // playlist no longer offers it.
                const pickedHeight = manualHeightRef.current;
                if (pickedHeight !== null) {
                    const fitting = data.levels
                        .map((level, index) => ({ height: level.height || 0, bitrate: level.bitrate || 0, index }))
                        .filter((level) => level.height > 0 && level.height <= pickedHeight)
                        .sort((a, b) => b.height - a.height || b.bitrate - a.bitrate);
                    const lowest = data.levels.reduce((best, level, index) =>
                        (level.height || 0) < (data.levels[best].height || 0) ? index : best, 0);
                    const restored = fitting[0]?.index ?? lowest;
                    hls.currentLevel = restored;
                    setCurrentLevel(restored);
                }

                // Set initial time if provided
                if (initialTime > 0 && Number.isFinite(initialTime) && !isLive) {
                    video.currentTime = initialTime;
                }

                // Handle autoplay
                if (autoPlay) {
                    const savedMuted = localStorage.getItem('w2g-player-muted') === 'true';
                    video.muted = savedMuted;

                    isAutoPlayingRef.current = true;
                    // Reported rather than logged: a browser that refuses to
                    // autoplay leaves this viewer behind the rest of the room,
                    // and only the UI can ask for the gesture it wants.
                    startPlayback(video)
                        .then((outcome) => callbackRefs.current.onPlaybackStart?.(outcome))
                        .finally(() => {
                            setTimeout(() => { isAutoPlayingRef.current = false; }, 1000);
                        });
                }
            });

            hls.on(Hls.Events.FRAG_LOADED, (_, data) => {
                setStats(prev => ({
                    ...prev,
                    bandwidth: data.frag.stats.bwEstimate,
                    totalBytes: prev.totalBytes + data.frag.stats.total,
                }));
            });

            hls.on(Hls.Events.LEVEL_SWITCHED, (_, data) => {
                setCurrentLevel(hls.autoLevelEnabled ? -1 : hls.manualLevel);

                const level = hls.levels[data.level];
                if (level) {
                    setStats(prev => ({
                        ...prev,
                        videoCodec: level.videoCodec || '',
                        audioCodec: level.audioCodec || '',
                    }));
                }
            });

            hls.on(Hls.Events.ERROR, (_, data) => {
                if (data.fatal) reportPlayerError('hls', data, `${data.type}: ${data.details}`);
                if (data.fatal) {
                    console.error('[HLS] Fatal error:', data);

                    // A 403/410 from the CDN means the signed URL itself has
                    // expired — normal for live streams that outlive their
                    // token. Retrying the same URL just burns the retry
                    // budget on an answer that cannot change; ask the owner
                    // for a freshly resolved source instead.
                    const httpCode = data.response?.code;
                    if (
                        data.type === Hls.ErrorTypes.NETWORK_ERROR &&
                        typeof httpCode === 'number' &&
                        EXPIRED_SOURCE_HTTP_CODES.includes(httpCode) &&
                        callbackRefs.current.onSourceExpired &&
                        !sourceExpiredRef.current
                    ) {
                        sourceExpiredRef.current = true;
                        console.warn(`[HLS] Upstream rejected the source (${httpCode}), requesting a fresh stream URL`);
                        if (recoveryTimerRef.current !== null) clearTimeout(recoveryTimerRef.current);
                        recoveryTimerRef.current = null;
                        recoverStalledLiveRef.current = null;
                        const refreshing = callbackRefs.current.onSourceExpired();
                        hls.destroy();
                        hlsRef.current = null;
                        void refreshing.catch((error: unknown) => {
                            // A newer source owns the player once refresh succeeds.
                            if (lastSrcRef.current !== src) return;
                            stopWithError(error instanceof Error ? error.message : 'Could not refresh the stream.');
                        });
                        return;
                    }

                    // Keep transient failures out of the permanent error overlay.
                    if (data.type !== Hls.ErrorTypes.NETWORK_ERROR && data.type !== Hls.ErrorTypes.MEDIA_ERROR) {
                        stopWithError();
                        return;
                    }
                    // Pending errors coalesce into a scheduled retry; none is
                    // discarded merely because it arrived during the cooldown.
                    scheduleRecovery(() => {
                        if (data.type === Hls.ErrorTypes.MEDIA_ERROR) {
                            hls.recoverMediaError();
                        } else if (data.details === Hls.ErrorDetails.MANIFEST_LOAD_ERROR ||
                                   data.details === Hls.ErrorDetails.MANIFEST_LOAD_TIMEOUT ||
                                   data.details === Hls.ErrorDetails.MANIFEST_PARSING_ERROR) {
                            hls.loadSource(src);
                        } else {
                            hls.startLoad();
                        }
                    });
                }
            });

            hlsRef.current = hls;
        } else if (isNativeHls) {
            // Safari native HLS
            video.src = src;
            video.load();

            const onLoadedMetadata = () => {
                setIsLoading(false);
                callbackRefs.current.onLoadingChange?.(false);

                if (initialTime > 0 && Number.isFinite(initialTime) && !isLive) {
                    video.currentTime = initialTime;
                }

                if (autoPlay) {
                    const savedMuted = localStorage.getItem('w2g-player-muted') === 'true';
                    video.muted = savedMuted;

                    isAutoPlayingRef.current = true;
                    // Reported rather than logged: a browser that refuses to
                    // autoplay leaves this viewer behind the rest of the room,
                    // and only the UI can ask for the gesture it wants.
                    startPlayback(video)
                        .then((outcome) => callbackRefs.current.onPlaybackStart?.(outcome))
                        .finally(() => {
                            setTimeout(() => { isAutoPlayingRef.current = false; }, 1000);
                        });
                }
            };

            video.addEventListener('loadedmetadata', onLoadedMetadata, { once: true });
        }
    }, [videoRef, src, enabled, autoPlay, initialTime, isLive, isHlsSource, isNativeHls, retryBudget]);

    // === EFFECT: Initialize on mount/src change ===
    const initVersionRef = useRef(0);
    useEffect(() => {
        // Reset lastSrcRef when src changes to allow reinitialization
        if (src !== lastSrcRef.current) {
            lastSrcRef.current = ''; // Clear to allow initHls to run
            // A new source gets a clean slate: fresh retry budget, and the
            // right to report its own expiry.
            sourceExpiredRef.current = false;
            retryBudget.reset();
        }

        const currentVersion = ++initVersionRef.current;
        let initTimer: number | null = null;
        let cancelled = false;
        if (enabled && src) {
            initTimer = window.setTimeout(() => {
                // Verify this is still the current version (prevents double init on rapid changes)
                if (initVersionRef.current !== currentVersion) return;
                if (!isHlsSource(src)) {
                    initHls(null);
                    return;
                }
                // Loaded on demand: hls.js is over half of the room page's
                // script, and most rooms never play an HLS source.
                import('hls.js').then(
                    ({ default: Hls }) => { if (!cancelled) initHls(Hls); },
                    (error: unknown) => {
                        if (cancelled) return;
                        reportClientError({ source: 'media', message: `hls.js did not load: ${String(error)}` });
                        callbackRefs.current.onError?.('The player could not be loaded. Reload the page to try again.');
                        setIsLoading(false);
                        callbackRefs.current.onLoadingChange?.(false);
                    },
                );
            }, 0);
        }

        return () => {
            cancelled = true;
            if (initTimer) {
                window.clearTimeout(initTimer);
            }
            recoverStalledLiveRef.current = null;
            if (recoveryTimerRef.current !== null) {
                clearTimeout(recoveryTimerRef.current);
                recoveryTimerRef.current = null;
            }
            if (hlsRef.current) {
                hlsRef.current.destroy();
                hlsRef.current = null;
            }
        };
    }, [enabled, src]); // eslint-disable-line react-hooks/exhaustive-deps
    // Note: initHls excluded from deps - it has internal src guard and including it causes infinite loops

    // === EFFECT: Buffering detection ===
    useEffect(() => {
        const video = videoRef.current;
        if (!video || !enabled) return;

        let hasPlayed = false;
        let stallTimer: ReturnType<typeof setTimeout> | null = null;
        const clearStallTimer = () => {
            if (stallTimer !== null) clearTimeout(stallTimer);
            stallTimer = null;
        };
        const budget = retryBudget;
        const onWaiting = () => {
            budget.stalled();
            setIsBuffering(true);
            callbackRefs.current.onBufferingChange?.(true);
            // Live playlists can return 200 forever without advancing. HLS
            // then has no fatal network error to recover from. Only restart
            // after playback has begun and a real mid-stream stall persists.
            // A playhead waiting at the edge of a playlist that is merely late
            // is given longer: a reload restarts it behind the edge, replaying
            // what was just watched, and costs a retry for a stream that is
            // about to continue by itself.
            if (isLive && hasPlayed && !video.paused && stallTimer === null) {
                const stalledAt = Date.now();
                const check = () => {
                    stallTimer = null;
                    if (video.paused || video.seeking || video.readyState >= 3) return;
                    const atEdge = mediaIsWaitingAtLiveEdge(video, hlsRef.current?.latestLevelDetails ?? null);
                    const remaining = stalledAt + LIVE_EDGE_STALL_RELOAD_MS - Date.now();
                    if (atEdge && remaining > 0) {
                        stallTimer = setTimeout(check, remaining);
                        return;
                    }
                    recoverStalledLiveRef.current?.();
                };
                stallTimer = setTimeout(check, LIVE_STALL_RELOAD_MS);
            }
        };

        const onCanPlay = () => {
            clearStallTimer();
            setIsBuffering(false);
            callbackRefs.current.onBufferingChange?.(false);
        };

        const onPlaying = () => {
            hasPlayed = true;
            clearStallTimer();
            budget.playing(Date.now());
            setIsBuffering(false);
            callbackRefs.current.onBufferingChange?.(false);
        };

        const onTimeUpdate = () => budget.progressed(Date.now());

        video.addEventListener('waiting', onWaiting);
        video.addEventListener('canplay', onCanPlay);
        video.addEventListener('playing', onPlaying);
        video.addEventListener('timeupdate', onTimeUpdate);

        return () => {
            clearStallTimer();
            video.removeEventListener('waiting', onWaiting);
            video.removeEventListener('canplay', onCanPlay);
            video.removeEventListener('playing', onPlaying);
            video.removeEventListener('timeupdate', onTimeUpdate);
        };
    }, [enabled, videoRef, src, isLive, retryBudget]);

    return {
        isLoading,
        isBuffering,
        qualities,
        currentLevel,
        stats,
        setLevel,
    };
}
