'use client';

import { useEffect, useState } from 'react';
import { getPlaybackBufferStatus, type PlaybackBufferStatus } from '@/lib/api';
import { PLAYER_STATS_REFRESH_MS } from '@/lib/constants';

const SERVER_BUFFER_REFRESH_MS = 3000;

interface PlayerBufferStatsProps {
    media: HTMLVideoElement | null;
    manifestUrl?: string;
    videoTrackId: string | null;
    audioTrackId: string | null;
}

export function PlayerBufferStats({ media, manifestUrl, videoTrackId, audioTrackId }: PlayerBufferStatsProps) {
    const [clientSeconds, setClientSeconds] = useState(0);
    const [server, setServer] = useState<PlaybackBufferStatus | null>(null);

    useEffect(() => {
        if (!media) return;
        const update = () => {
            const { buffered, currentTime } = media;
            for (let i = 0; i < buffered.length; i++) {
                const end = buffered.end(i);
                if (buffered.start(i) <= currentTime && currentTime < end) {
                    setClientSeconds(end - currentTime);
                    return;
                }
            }
            setClientSeconds(0);
        };
        update();
        const timer = window.setInterval(update, PLAYER_STATS_REFRESH_MS);
        media.addEventListener('seeking', update);
        media.addEventListener('seeked', update);
        return () => {
            window.clearInterval(timer);
            media.removeEventListener('seeking', update);
            media.removeEventListener('seeked', update);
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
            try {
                const result = await getPlaybackBufferStatus(
                    manifestUrl, media.currentTime, videoTrackId, audioTrackId, request.signal,
                );
                if (!request.signal.aborted) setServer(result);
            } catch {
                if (!request.signal.aborted) setServer({ seconds: null, at_least: false });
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

    let serverLabel = '—';
    if (!manifestUrl || server?.seconds === null) serverLabel = 'Unavailable';
    else if (server) serverLabel = `${server.at_least ? '≥' : ''}${server.seconds.toFixed(1)} s`;

    return (
        <>
            <div className="flex justify-between gap-3" title="Playable media buffered ahead in this browser">
                <span className="text-zinc-500">Client buffer</span>
                <span data-testid="stat-client-buffer" className="text-zinc-300 tabular-nums">
                    {clientSeconds.toFixed(1)} s
                </span>
            </div>
            <div className="flex justify-between gap-3" title="Continuous audio and video ahead in the server cache">
                <span className="text-zinc-500">Server buffer</span>
                <span data-testid="stat-server-buffer" className="text-zinc-300 tabular-nums">{serverLabel}</span>
            </div>
        </>
    );
}
