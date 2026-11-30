import { BACKEND_ORIGIN, EXTENSION_DOWNLOAD_PATH, type ExtensionBrowser } from '@/lib/constants';

// When running server-side (SSG/SSR), use internal docker URL. Client-side
// requests stay relative so nginx routes them, unless BACKEND_ORIGIN points
// at the backend directly (running without a reverse proxy).
const API_BASE_URL = typeof window === 'undefined'
    ? (process.env.BACKEND_URL || 'http://backend:8000')
    : BACKEND_ORIGIN;

export interface QualityOption {
    height: number;
    width: number;
    video_url: string;
    format_id: string;
    vcodec: string;
    tbr?: number;
}

export interface AudioOption {
    abr: number;
    audio_url: string;
    format_id: string;
    acodec: string;
    language?: string;
    label?: string;
    is_original?: boolean;
    is_default?: boolean;
    role?: 'main' | 'alternate' | 'description';
}

import type { Storyboard } from './storyboard';
import type { VideoChapter } from './chapters';

export interface ResolveResponse {
    original_url: string;
    /**
     * The member whose cookies the resolve ran with, if any. Another
     * member's when the caller had none and the room lent theirs.
     */
    resolved_by?: string | null;
    /** Canonical source and provider reported by the resolver, including self-hosted sites. */
    webpage_url?: string;
    extractor_key?: string;
    stream_url: string;
    title: string;
    channel?: string | null;
    is_live: boolean;
    thumbnail?: string;
    duration?: number;
    /**
     * Seconds watched the last time the room left this video, used to resume
     * it. Set and owned by the server from the room's own playback position.
     */
    progress?: number;
    backend_engine: string;
    pinned?: boolean;
    /** Identity of the member who put it in the room; set by the server. */
    added_by?: string;
    /**
     * A queue entry the server is still resolving: it carries the link as
     * both `original_url` and `title`, and nothing else yet. The server
     * replaces it with the resolved entry (same `original_url`), or removes
     * it and tells the member who added it (`resolve_failed`).
     */
    pending?: boolean;
    /** Preview thumbnails for the seek bar, when the site provides them. */
    storyboard?: Storyboard;
    /** Chapters (YouTube: sections), sorted by start, when the video has any. */
    chapters?: VideoChapter[];
    quality?: string;
    has_audio?: boolean;
    stream_type?: 'hls' | 'dash' | 'combined' | 'video_only' | 'default' | 'unknown';
    // DASH-specific fields
    video_url?: string;
    audio_url?: string;
    available_qualities?: QualityOption[];
    audio_options?: AudioOption[];
}

/** A rung of a queued entry's ladder: what an opening rung is planned from. */
export interface QueueRung {
    height: number;
    width?: number;
    vcodec?: string;
    tbr?: number;
}

/**
 * A queue row as the server sends it (`queue_update`, `sync`): what the row
 * draws and what the player plans an opening rung from. Never the stream
 * URLs, storyboard or chapters — those are ~50 KB per entry, and the whole
 * entry arrives with `set_video` when it plays.
 */
export interface QueueEntry extends Pick<ResolveResponse,
    'original_url' | 'title' | 'thumbnail' | 'duration' | 'is_live' | 'stream_type'
    | 'pending' | 'pinned' | 'progress' | 'added_by'> {
    available_qualities?: QueueRung[];
}

export interface PlaylistPreviewEntry {
    id: string;
    index: number;
    title: string;
    thumbnail: string | null;
    duration: number | null;
    available: boolean;
    reason: string | null;
    already_queued: boolean;
}

export interface PlaylistPreview {
    preview_id: string;
    title: string;
    entries: PlaylistPreviewEntry[];
    total: number;
    expires_at: number;
}

export interface PlaylistImportResult {
    added: number;
    skipped: number;
}

async function playlistPost<T>(roomId: string, action: 'preview' | 'confirm',
    body: Record<string, unknown>, signal?: AbortSignal): Promise<T> {
    const response = await fetch(
        `${API_BASE_URL}/api/rooms/${encodeURIComponent(roomId)}/playlist/${action}${getUserParam()}`,
        { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body), cache: 'no-store', signal },
    );
    if (!response.ok) {
        const error = await response.json().catch(() => ({ detail: null }));
        throw new Error(typeof error.detail === 'string' ? error.detail : `Playlist request failed (${response.status})`);
    }
    return response.json() as Promise<T>;
}

export function previewPlaylist(roomId: string, url: string, signal?: AbortSignal): Promise<PlaylistPreview> {
    return playlistPost(roomId, 'preview', { url }, signal);
}

export function importPlaylist(roomId: string, previewId: string,
    selectedIds: string[]): Promise<PlaylistImportResult> {
    return playlistPost(roomId, 'confirm', { preview_id: previewId, selected_ids: selectedIds });
}

export interface RoomSummary {
    id: string;
    active_users: number;
    /** Admin-set display name; empty when the room only has its id. */
    name?: string;
    current_video?: string;
    queue_size: number;
}

/**
 * Resolve a video for a room.
 *
 * `room` lets the backend borrow cookies from a member of that room who is
 * signed in to the video's site when the caller has none of their own.
 */
export async function resolveUrl(
    url: string,
    options: { refresh?: boolean; room?: string } = {},
): Promise<ResolveResponse> {
    const encodedUrl = encodeURIComponent(url);
    const ua = typeof window !== 'undefined' ? encodeURIComponent(navigator.userAgent) : '';
    const roomParam = options.room ? `&room=${encodeURIComponent(options.room)}` : '';

    // Pass user identity for cookie lookup (dev mode uses query param)
    let userParam = '';
    if (typeof window !== 'undefined') {
        const searchParams = new URLSearchParams(window.location.search);
        const mockUser = searchParams.get('user');
        if (mockUser) userParam = `&user=${encodeURIComponent(mockUser)}`;
    }

    const refreshParam = options.refresh ? '&refresh=true' : '';
    const res = await fetch(`${API_BASE_URL}/api/resolve?url=${encodedUrl}&user_agent=${ua}${userParam}${refreshParam}${roomParam}`);

    if (!res.ok) {
        const errorData = await res.json().catch(() => ({ detail: 'Unknown error' }));
        throw new Error(errorData.detail || 'Failed to resolve URL');
    }

    return res.json();
}
/**
 * Whether the server currently holds the user's cookies, and until when.
 *
 * Cookies only ever arrive through the browser extension and live in the
 * server's memory; the server never returns their values.
 */
export interface CookieStatus {
    has_cookies: boolean;
    /** Unix seconds of the last extension sync. */
    synced_at?: number;
    /** Unix seconds after which the server drops them unless synced again. */
    expires_at?: number;
    cookie_count?: number;
    browser?: string | null;
}

export async function getCookies(): Promise<CookieStatus> {
    const res = await fetch(`${API_BASE_URL}/api/cookies${getUserParam()}`, { cache: 'no-store' });
    if (!res.ok) throw new Error('Failed to load the cookie status');
    const data = await res.json();
    return {
        has_cookies: Boolean(data.has_cookies),
        synced_at: typeof data.synced_at === 'number' ? data.synced_at : undefined,
        expires_at: typeof data.expires_at === 'number' ? data.expires_at : undefined,
        cookie_count: typeof data.cookie_count === 'number' ? data.cookie_count : undefined,
        browser: typeof data.browser === 'string' ? data.browser : null,
    };
}

/** Drop the user's cookies from the server now, ahead of their expiry. */
export async function forgetCookies(): Promise<void> {
    const res = await fetch(`${API_BASE_URL}/api/cookies${getUserParam()}`, { method: 'DELETE' });
    if (!res.ok) {
        const errorData = await res.json().catch(() => ({ detail: 'Unknown error' }));
        throw new Error(errorData.detail || 'Failed to forget cookies');
    }
}

/** Where a packaged build of the extension can be downloaded from this instance. */
export function extensionDownloadUrl(browser: ExtensionBrowser): string {
    return `${API_BASE_URL}${EXTENSION_DOWNLOAD_PATH}/${browser}`;
}

/** Per-user preferences, stored on the server. */
export interface UserSettings {
    /** Report the room's position to the user's own YouTube watch history. */
    youtube_history: boolean;
}

export async function getUserSettings(): Promise<UserSettings> {
    const res = await fetch(`${API_BASE_URL}/api/user/settings${getUserParam()}`, { cache: 'no-store' });
    if (!res.ok) throw new Error('Failed to load settings');
    return (await res.json()).settings;
}

export async function updateUserSettings(changes: Partial<UserSettings>): Promise<UserSettings> {
    const res = await fetch(`${API_BASE_URL}/api/user/settings${getUserParam()}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(changes),
    });
    if (!res.ok) {
        const errorData = await res.json().catch(() => ({ detail: 'Unknown error' }));
        throw new Error(errorData.detail || 'Failed to save settings');
    }
    return (await res.json()).settings;
}

export type UserEgressMode = 'auto' | 'proxy' | 'wireguard';

export interface ServerExitSummary {
    id: string;
    label: string;
    country: string | null;
    kind: 'proxy' | 'wireguard';
}

export interface UserEgressStatus {
    mode: UserEgressMode;
    fallback_to_server: boolean;
    configured: boolean;
    has_proxy: boolean;
    has_wireguard: boolean;
    proxy_display: string | null;
    wireguard_endpoint: string | null;
    wireguard_address: string | null;
    wireguard_public_key_prefix: string | null;
    tunnel_status: 'idle' | 'running' | 'error';
    updated_at: number | null;
    server_exits: ServerExitSummary[];
}

export interface UserEgressUpdate {
    mode?: UserEgressMode;
    fallback_to_server?: boolean;
    proxy_url?: string;
    wireguard_config?: string;
}

export interface UserEgressTestResult {
    ok: boolean;
    status_code: number | null;
    latency_ms: number;
    detail: string;
}

export async function getUserEgress(): Promise<UserEgressStatus> {
    const res = await fetch(`${API_BASE_URL}/api/user/egress${getUserParam()}`, { cache: 'no-store' });
    if (!res.ok) throw new Error('Failed to load YouTube routing settings');
    return (await res.json()).egress;
}

export async function updateUserEgress(changes: UserEgressUpdate): Promise<UserEgressStatus> {
    const res = await fetch(`${API_BASE_URL}/api/user/egress${getUserParam()}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(changes),
    });
    if (!res.ok) {
        const errorData = await res.json().catch(() => ({ detail: 'Unknown error' }));
        throw new Error(errorData.detail || 'Failed to save YouTube routing settings');
    }
    return (await res.json()).egress;
}

export async function clearUserEgress(): Promise<UserEgressStatus> {
    const res = await fetch(`${API_BASE_URL}/api/user/egress${getUserParam()}`, {
        method: 'DELETE',
    });
    if (!res.ok) {
        const errorData = await res.json().catch(() => ({ detail: 'Unknown error' }));
        throw new Error(errorData.detail || 'Failed to clear personal proxy/VPN config');
    }
    return (await res.json()).egress;
}

export async function testUserEgress(): Promise<UserEgressTestResult> {
    const res = await fetch(`${API_BASE_URL}/api/user/egress/test${getUserParam()}`, {
        method: 'POST',
    });
    if (!res.ok) {
        const errorData = await res.json().catch(() => ({ detail: 'Unknown error' }));
        throw new Error(errorData.detail || 'Connection test failed');
    }
    return res.json();
}

export async function fetchRooms(): Promise<RoomSummary[]> {
    const res = await fetch(`${API_BASE_URL}/api/rooms`, { cache: 'no-store' });
    if (!res.ok) {
        const errorData = await res.json().catch(() => ({ detail: 'Unknown error' }));
        throw new Error(errorData.detail || 'Failed to load the room list');
    }
    const data = await res.json();
    if (!Array.isArray(data)) {
        throw new Error('The room list response was not a list of rooms');
    }
    return data as RoomSummary[];
}

// ============================================================================
// Admin API
// ============================================================================

export class ApiError extends Error {
    status: number;
    constructor(message: string, status: number) {
        super(message);
        this.status = status;
    }
}

/** What one viewer's player reports about its own picture. */
export interface AdminPlayback {
    member: string;
    /**
     * Which input best explains the rung, decided server-side so the panel
     * and the backend log say the same thing (`surface-capped`,
     * `bandwidth-limited`, `dropping-frames`, …).
     */
    verdict: string;
    rung: number | null;
    cap: number | null;
    surface_px: number | null;
    pixel_ratio: number | null;
    estimate_bps: number | null;
    dropped_frames: number | null;
    ladder_rungs: number | null;
    mode: string | null;
    engine: string | null;
    at: number;
}

export interface AdminRoom {
    id: string;
    name: string;
    active_users: number;
    members: string[];
    playback: AdminPlayback[];
    current_video: string | null;
    is_live: boolean;
    is_playing: boolean;
    queue_size: number;
    permanent: boolean;
}

/** A report from the bounded history, which outlives the connection. */
export interface AdminPlaybackEvent extends AdminPlayback {
    room: string;
}

/** Why the shared browser is or is not usable, for the operator. */
export interface AdminSharedBrowser {
    available: boolean;
    reason: string | null;
    transport: string | null;
    /** Settings still missing, as `KEY=value` hints an operator can act on. */
    missing: string[];
    /** Rooms holding the browser right now. */
    rooms: string[];
}

export interface AdminClientError {
    at: number;
    last_at: number;
    count: number;
    member: string;
    room: string;
    source: string;
    message: string;
    code: number | null;
    http_status: number | null;
    resource: string;
    stack: string;
    user_agent: string;
}

export interface AdminOverview {
    client_errors: AdminClientError[];
    requested_by: string;
    uptime_seconds: number;
    totals: { rooms: number; viewers: number };
    rooms: AdminRoom[];
    cookie_users: string[];
    /**
     * Every recent *change* of picture, oldest first, including viewers who
     * have left. The same lines are in the backend log, where an operator on
     * the host reads them with `deploy/host-status.sh --quality`.
     */
    playback_history: AdminPlaybackEvent[];
    shared_browser: AdminSharedBrowser;
}

/** One served segment, as the proxy recorded it. */
export interface AdminTransfer {
    at: number;
    host: string;
    status: number | null;
    outcome: string;
    upstream_ms: number;
    transfer_ms: number;
    bytes_sent: number;
    range_start: number;
    expected_bytes: number | null;
    error: string | null;
    cache_tier: string;
    /** Megabits per second, where the transfer measured anything. */
    mbps: number | null;
    /** Only the admin view carries this; the open metrics view does not. */
    identity?: string | null;
}

export interface AdminSegmentEntry {
    name: string;
    bytes: number;
    age_seconds: number;
}

export interface AdminFormatEntry {
    original_url: string;
    title: string | null;
    is_live: boolean;
    stream_type: string | null;
    created_at: number | null;
    expires_at: number | null;
    age_seconds: number | null;
    expires_in_seconds: number | null;
}

export interface AdminCacheReport {
    segments: {
        entries_total: number;
        bytes_total: number;
        budget_bytes: number;
        oldest_age_seconds: number | null;
        disk_free_bytes: number | null;
        entries: AdminSegmentEntry[];
    };
    memory: {
        items: number;
        size_mb: number;
        max_mb: number;
        audio_items: number;
        hits: number;
        misses: number;
        hit_rate_percent: number;
    };
    formats: AdminFormatEntry[];
    proxy: {
        uptime_seconds: number;
        totals: Record<string, number>;
        by_outcome: Record<string, number>;
        by_host: Record<string, Record<string, number>>;
        by_cache_tier: Record<string, Record<string, number>>;
        recent_failures: AdminTransfer[];
        recent_samples: AdminTransfer[];
    };
}

/**
 * Where a video's generated DASH manifest lives.
 *
 * The room is named so the backend may borrow a member's cookies if it has
 * to resolve the video again — after a restart, or for an entry whose
 * signed URLs have expired.
 */
/**
 * Where the exact requests a player makes after a jump to `seconds` are
 * described: the manifest's own URIs and byte ranges on the given rung.
 */
export function segmentSpansUrl(originalUrl: string, seconds: number, height: number, codec?: string): string {
    const params = new URLSearchParams({
        url: originalUrl, t: String(Math.max(0, seconds)), h: String(Math.max(1, Math.round(height))),
    });
    if (codec) params.set('codec', codec);
    const mockUser = typeof window === 'undefined'
        ? null
        : new URLSearchParams(window.location.search).get('user');
    if (mockUser) params.set('user', mockUser);
    return `${BACKEND_ORIGIN}/api/segment-spans?${params.toString()}`;
}

/**
 * Where the whole-video loudness of the video behind a manifest is answered.
 *
 * It takes the manifest's own query (the video, the room, the dev identity),
 * so whoever may load the manifest may ask, about exactly that video.
 */
export function programLoudnessUrl(manifestUrl: string): string | null {
    const base = typeof window === 'undefined' ? 'http://localhost' : window.location.href;
    let parsed: URL;
    try { parsed = new URL(manifestUrl, base); } catch { return null; }
    if (!parsed.pathname.endsWith('/api/dash-manifest') || !parsed.searchParams.get('url')) return null;
    parsed.pathname = parsed.pathname.replace(/\/api\/dash-manifest$/, '/api/loudness');
    return manifestUrl.startsWith('http') ? parsed.toString() : `${parsed.pathname}${parsed.search}`;
}

export function dashManifestUrl(originalUrl: string, roomId: string): string {
    // Identity travels as a query parameter in development mode, the same
    // way the other client calls carry it.
    const mockUser = typeof window === 'undefined'
        ? null
        : new URLSearchParams(window.location.search).get('user');
    const userSuffix = mockUser ? `&user=${encodeURIComponent(mockUser)}` : '';
    return `${BACKEND_ORIGIN}/api/dash-manifest?url=${encodeURIComponent(originalUrl)}`
        + `&room=${encodeURIComponent(roomId)}${userSuffix}`;
}

export interface PlaybackBufferStatus {
    seconds: number | null;
    at_least: boolean;
}

export async function getPlaybackBufferStatus(
    manifestUrl: string,
    position: number,
    videoTrackId: string,
    audioTrackId: string,
    signal: AbortSignal,
): Promise<PlaybackBufferStatus> {
    const request = new URL(manifestUrl, window.location.href);
    request.pathname = request.pathname.replace(/\/api\/dash-manifest$/, '/api/buffer-status');
    request.searchParams.set('t', String(position));
    request.searchParams.set('video', videoTrackId);
    request.searchParams.set('audio', audioTrackId);
    const response = await fetch(request, { cache: 'no-store', signal });
    if (!response.ok) throw new Error('Server buffer unavailable');
    return response.json();
}

// Identity travels as a query parameter in development mode, the same way
// the other client calls carry it.
const devUserSuffix = (leading: '?' | '&'): string => {
    if (typeof window === 'undefined') return '';
    const user = new URLSearchParams(window.location.search).get('user');
    return user ? `${leading}user=${encodeURIComponent(user)}` : '';
};

async function adminFetch<T>(path: string, init?: RequestInit): Promise<T> {
    const suffix = devUserSuffix(path.includes('?') ? '&' : '?');
    const res = await fetch(`${API_BASE_URL}${path}${suffix}`, { cache: 'no-store', ...init });
    if (!res.ok) {
        const body = await res.json().catch(() => ({ detail: null }));
        throw new ApiError(body.detail || `Request failed (${res.status})`, res.status);
    }
    return res.json() as Promise<T>;
}

export function fetchAdminOverview(): Promise<AdminOverview> {
    return adminFetch<AdminOverview>('/api/admin/overview');
}

export function fetchAdminCache(): Promise<AdminCacheReport> {
    return adminFetch<AdminCacheReport>('/api/admin/cache');
}

export function clearAdminCache(target: 'segments' | 'formats' | 'memory'): Promise<Record<string, number>> {
    return adminFetch<Record<string, number>>(`/api/admin/cache/${target}`, { method: 'DELETE' });
}

export function closeAdminRoom(roomId: string): Promise<{ closed: string }> {
    return adminFetch<{ closed: string }>(`/api/admin/rooms/${encodeURIComponent(roomId)}`, { method: 'DELETE' });
}

// ============================================================================
// Extension Token API
// ============================================================================

export interface ExtensionToken {
    id: string;
    created_at: number;
    last_used_at: number;
    last_sync_at: number | null;
    sync_count: number;
}

export interface TokenResponse {
    status: string;
    token: ExtensionToken;
    message?: string;
}

function getUserParam(): string {
    if (typeof window === 'undefined') return '';
    const searchParams = new URLSearchParams(window.location.search);
    const mockUser = searchParams.get('user');
    return mockUser ? `?user=${encodeURIComponent(mockUser)}` : '';
}

export interface CurrentUser {
    authenticated: boolean;
    email: string | null;
}

export async function getCurrentUser(): Promise<CurrentUser> {
    const res = await fetch(`${API_BASE_URL}/api/me${getUserParam()}`);
    if (!res.ok) {
        return { authenticated: false, email: null };
    }
    return res.json();
}

export async function getExtensionToken(): Promise<TokenResponse> {
    const res = await fetch(`${API_BASE_URL}/api/token${getUserParam()}`);
    if (!res.ok) {
        const errorData = await res.json().catch(() => ({ detail: 'Unknown error' }));
        throw new Error(errorData.detail || 'Failed to get token');
    }
    return res.json();
}

export async function regenerateExtensionToken(): Promise<TokenResponse> {
    const res = await fetch(`${API_BASE_URL}/api/token/regenerate${getUserParam()}`, {
        method: 'POST',
    });
    if (!res.ok) {
        const errorData = await res.json().catch(() => ({ detail: 'Unknown error' }));
        throw new Error(errorData.detail || 'Failed to regenerate token');
    }
    return res.json();
}

export async function revokeExtensionToken(): Promise<{ status: string; message: string }> {
    const res = await fetch(`${API_BASE_URL}/api/token${getUserParam()}`, {
        method: 'DELETE',
    });
    if (!res.ok) {
        const errorData = await res.json().catch(() => ({ detail: 'Unknown error' }));
        throw new Error(errorData.detail || 'Failed to revoke token');
    }
    return res.json();
}
