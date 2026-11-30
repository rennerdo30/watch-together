'use client';

import { useEffect, useState } from 'react';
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

interface PlayerBufferTimelineProps extends PlayerBufferSource {
    currentTime: number;
    timelineStart: number;
    duration: number;
}

interface BufferedRange {
    start: number;
    end: number;
}

export function PlayerBufferTimeline({
    media, manifestUrl, videoTrackId, audioTrackId, currentTime, timelineStart, duration,
}: PlayerBufferTimelineProps) {
    const [clientRanges, setClientRanges] = useState<BufferedRange[]>([]);
    const [server, setServer] = useState<(PlaybackBufferStatus & { position: number }) | null>(null);

    useEffect(() => {
        if (!media) return;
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
    }, [media]);

    useEffect(() => {
        if (!media || !manifestUrl || !videoTrackId || !audioTrackId) return;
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
                if (!request.signal.aborted) setServer({ seconds: null, at_least: false, position });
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
    }, [media, manifestUrl, videoTrackId, audioTrackId]);

    const rangeOnTimeline = (start: number, end: number) => {
        const first = Math.max(0, start - timelineStart);
        const last = Math.min(duration, end - timelineStart);
        if (!Number.isFinite(duration) || last <= first) return null;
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
    if (!manifestUrl || server?.seconds === null) serverLabel = 'unavailable';
    else if (server) serverLabel = `${serverAhead && server.at_least ? '≥' : ''}${(serverAhead?.seconds ?? 0).toFixed(1)} s`;

    return (
        <>
            <div aria-hidden="true" className="pointer-events-none absolute inset-x-0 top-3 h-0.5 overflow-hidden rounded-full bg-white/10">
                {clientAhead && <span data-testid="client-buffer-range" className="absolute h-full rounded-full bg-white/80" style={clientAhead.style} />}
            </div>
            {manifestUrl && (
                <div aria-hidden="true" className="pointer-events-none absolute inset-x-0 top-4 h-0.5 overflow-hidden rounded-full bg-sky-300/15">
                    {serverAhead && <span data-testid="server-buffer-range" className="absolute h-full rounded-full bg-sky-300" style={serverAhead.style} />}
                </div>
            )}
            <div className="pointer-events-none absolute right-0 top-full flex gap-3 whitespace-nowrap text-2xs tabular-nums text-white/80">
                <span data-testid="timeline-client-buffer" className="inline-flex items-center gap-1">
                    <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-white/80" />
                    Client {(clientAhead?.seconds ?? 0).toFixed(1)} s
                </span>
                <span data-testid="timeline-server-buffer" className="inline-flex items-center gap-1">
                    <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-sky-300" />
                    Server {serverLabel}
                </span>
            </div>
        </>
    );
}
