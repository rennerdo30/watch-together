'use client';

import { useEffect, useState, type ReactNode } from 'react';
import { getPlaybackBufferStatus, type PlaybackBufferStatus } from '@/lib/api';
import { PLAYER_STATS_REFRESH_MS } from '@/lib/constants';

const SERVER_BUFFER_REFRESH_MS = 3000;

export interface PlayerBufferSource {
    sourceKey: string;
    media: HTMLVideoElement | null;
    manifestUrl?: string;
    videoTrackId: string | null;
    audioTrackId: string | null;
}

interface SeekTrackProps extends PlayerBufferSource {
    currentTime: number;
    timelineStart: number;
    duration: number;
    /** Measure the buffers only while someone can see them. */
    active: boolean;
    /** What is drawn over the buffers: progress, segments, chapter notches. */
    children: ReactNode;
}

interface BufferedRange {
    start: number;
    end: number;
}

/** Seconds ahead, short enough to read at a glance: "12.3 s", "3m 14s". */
function formatAhead(seconds: number): string {
    if (seconds < 60) return `${seconds.toFixed(1)} s`;
    const whole = Math.floor(seconds);
    return `${Math.floor(whole / 60)}m ${(whole % 60).toString().padStart(2, '0')}s`;
}

/**
 * The seek bar's one track. Under the progress fill it layers what is ready
 * ahead of the playhead: brighter for what the browser holds, dimmer for what
 * the server holds beyond it, the way YouTube shows its buffer. The numbers
 * show only while the pointer or focus is on the seek bar.
 */
export function SeekTrack({
    media, manifestUrl, videoTrackId, audioTrackId, currentTime, timelineStart, duration, active, children,
}: SeekTrackProps) {
    const [clientRanges, setClientRanges] = useState<BufferedRange[]>([]);
    const [server, setServer] = useState<(PlaybackBufferStatus & { position: number }) | null>(null);

    useEffect(() => {
        if (!media || !active) return;
        const update = () => {
            const { buffered } = media;
            const ranges: BufferedRange[] = [];
            for (let i = 0; i < buffered.length; i++) {
                ranges.push({ start: buffered.start(i), end: buffered.end(i) });
            }
            setClientRanges((previous) => previous.length === ranges.length &&
                previous.every(({ start, end }, i) => start === ranges[i].start && end === ranges[i].end)
                ? previous : ranges);
        };
        update();
        const timer = window.setInterval(update, PLAYER_STATS_REFRESH_MS);
        media.addEventListener('progress', update);
        media.addEventListener('seeked', update);
        media.addEventListener('emptied', update);
        return () => {
            window.clearInterval(timer);
            media.removeEventListener('progress', update);
            media.removeEventListener('seeked', update);
            media.removeEventListener('emptied', update);
        };
    }, [media, active]);

    useEffect(() => {
        if (!media || !active || !manifestUrl || !videoTrackId || !audioTrackId) return;
        let running: AbortController | null = null;
        const update = async () => {
            running?.abort();
            const request = new AbortController();
            running = request;
            if (media.seeking) return;
            const position = media.currentTime;
            try {
                const result = await getPlaybackBufferStatus(
                    manifestUrl, position, videoTrackId, audioTrackId, request.signal,
                );
                if (!request.signal.aborted) setServer({ ...result, position });
            } catch {
                if (!request.signal.aborted) setServer({ seconds: null, position });
            }
        };
        const seek = () => {
            running?.abort();
            setServer(null);
        };
        void update();
        const timer = window.setInterval(update, SERVER_BUFFER_REFRESH_MS);
        media.addEventListener('seeking', seek);
        return () => {
            running?.abort();
            window.clearInterval(timer);
            media.removeEventListener('seeking', seek);
        };
    }, [media, active, manifestUrl, videoTrackId, audioTrackId]);

    const rangeOnTimeline = (start: number, end: number) => {
        const first = Math.max(0, start - timelineStart);
        const last = Math.min(duration, end - timelineStart);
        if (!Number.isFinite(duration) || duration <= 0 || last <= first) return null;
        const seconds = last - first;
        return { seconds, style: { left: `${100 * first / duration}%`, width: `${100 * seconds / duration}%` } };
    };

    const currentRange = clientRanges.find(({ start, end }) => start <= currentTime && currentTime < end);
    const clientAhead = currentRange ? rangeOnTimeline(currentTime, currentRange.end) : null;
    // Keep the far edge anchored to the position the server actually sampled.
    const serverAhead = server && server.seconds !== null
        ? rangeOnTimeline(Math.max(currentTime, server.position), server.position + server.seconds)
        : null;
    let serverLabel = '—';
    if (server?.seconds === null) serverLabel = 'unavailable';
    else if (server) serverLabel = formatAhead(serverAhead?.seconds ?? 0);

    return (
        <>
            <div
                data-testid="seek-track"
                className="pointer-events-none absolute left-0 right-0 top-1.5 h-1 -translate-y-1/2 overflow-hidden rounded-full bg-white/15 transition-[height] duration-150 group-hover/progress:h-1.5"
            >
                {/* Server first: it usually runs further, and the browser's own buffer sits brighter over it. */}
                {serverAhead && (
                    <span
                        data-testid="server-buffer-range"
                        className="absolute inset-y-0 bg-white/20 transition-[left,width] duration-100"
                        style={serverAhead.style}
                    />
                )}
                {clientAhead && (
                    <span
                        data-testid="client-buffer-range"
                        className="absolute inset-y-0 bg-white/45 transition-[left,width] duration-100"
                        style={clientAhead.style}
                    />
                )}
                {children}
            </div>
            <div
                data-testid="buffer-readout"
                className="pointer-events-none invisible absolute right-0 top-full flex gap-3 whitespace-nowrap text-2xs tabular-nums text-white/70 opacity-0 transition-[opacity,visibility] duration-150 group-hover/progress:visible group-hover/progress:opacity-100 group-focus-within/progress:visible group-focus-within/progress:opacity-100"
            >
                <span data-testid="timeline-client-buffer" className="inline-flex items-center gap-1.5">
                    {/* Each swatch is the shade its layer makes over the track. */}
                    <span aria-hidden="true" className="h-1 w-2.5 rounded-full bg-white/60" />
                    Client {formatAhead(clientAhead?.seconds ?? 0)}
                </span>
                {manifestUrl && (
                    <span data-testid="timeline-server-buffer" className="inline-flex items-center gap-1.5">
                        <span aria-hidden="true" className="h-1 w-2.5 rounded-full bg-white/30" />
                        Server {serverLabel}
                    </span>
                )}
            </div>
        </>
    );
}
