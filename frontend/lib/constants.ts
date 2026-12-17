/** Application-wide constants shared by more than one component. */

export const APP_NAME = 'Watch Together';

export const REPOSITORY_URL = 'https://github.com/rennerdo30/watch-together';

/** The browser extension lives in the `extension/` folder of the main repo. */
/** Published Chrome extension; store-managed installs receive automatic updates. */
export const EXTENSION_STORE_URL = 'https://chromewebstore.google.com/detail/watch-together-cookie-syn/beonlkadfoclpnfigngknbjfoifibagn';

export const EXTENSION_SOURCE_URL = `${REPOSITORY_URL}/tree/main/extension`;

/** Packaged extension builds, served by the backend from the mounted source. */
export const EXTENSION_DOWNLOAD_PATH = '/api/extension/download';
export type ExtensionBrowser = 'chrome' | 'firefox';

/** Remembers that the viewer dismissed the "install the extension" hint. */
export const EXTENSION_HINT_DISMISSED_KEY = 'wt_extension_hint_dismissed';

/**
 * How long the server keeps a synced cookie copy in memory after the last
 * sync. Mirrors COOKIE_MEMORY_TTL_SECONDS in backend/core/config.py; a
 * contract test keeps the two in step.
 */
export const COOKIE_MEMORY_TTL_MINUTES = 30;

/** How often the landing page refreshes the list of active rooms. */
export const ROOM_LIST_POLL_INTERVAL_MS = 10_000;
/** How long after the room commands a start its `play` event is expected. */
export const PROGRAMMATIC_PLAY_WINDOW_MS = 2_000;

/** Room ids are restricted to the same character set the backend accepts. */
export const ROOM_ID_ALLOWED_PATTERN = /[^a-zA-Z0-9-_]/g;
export const GENERATED_ROOM_ID_LENGTH = 6;

/** Resizable room sidebar bounds, in pixels. */
export const SIDEBAR_DEFAULT_WIDTH = 320;
export const SIDEBAR_MIN_WIDTH = 240;
export const SIDEBAR_MAX_WIDTH = 600;

/** Reader-adjustable queue/member text size, in pixels. */
export const FONT_SIZE_DEFAULT = 14;
export const FONT_SIZE_MIN = 12;
export const FONT_SIZE_MAX = 24;

/** How long a "copied to clipboard" confirmation stays visible. */
export const COPY_FEEDBACK_DURATION_MS = 2000;

/**
 * Origin the browser should call for API and WebSocket requests.
 *
 * Empty by default, which keeps requests relative so the nginx reverse
 * proxy routes them in production. Set VITE_BACKEND_ORIGIN (for
 * example `http://localhost:8000`) to talk to the backend directly when
 * running the frontend and backend separately without nginx.
 */
export const BACKEND_ORIGIN = import.meta.env?.VITE_BACKEND_ORIGIN ?? '';

/**
 * Seconds of media the player buffers ahead of, and keeps behind, the
 * playhead.
 *
 * Buffering far ahead is what carries playback across a wobble on a
 * long-haul link: every segment crosses viewer -> Cloudflare -> tunnel ->
 * origin -> CDN, so a minute of cushion is a minute of not depending on
 * that path. What bounds it is memory rather than bandwidth — the browser
 * holds the buffered media, and an over-large buffer is evicted by the
 * media source rather than helping — and the fact that anything buffered
 * is discarded by a seek, a skip or a quality switch.
 *
 * The back buffer stays small on purpose: it only serves a short step
 * backwards, and it competes with the forward buffer for the same memory.
 */
export const SHAKA_BUFFER_GOAL_SECONDS = 180;
export const SHAKA_BUFFER_BEHIND_SECONDS = 30;

/**
 * hls.js buffers by seconds and by bytes, and reaches neither goal without
 * the other: the default size ceiling is 60 MB, which a high rendition
 * fills long before the length goal. Live streams are bounded by the
 * playlist rather than by these.
 */
export const HLS_BUFFER_LENGTH_SECONDS = 180;
export const HLS_MAX_BUFFER_LENGTH_SECONDS = 300;
export const HLS_BUFFER_SIZE_BYTES = 200 * 1000 * 1000;
export const HLS_BACK_BUFFER_SECONDS = 120;

/**
 * How long hls.js playback must run without stalling before its recovery
 * retries are counted from zero again. Long enough that a stream failing in
 * a tight loop still exhausts them and says so; short enough that separate
 * hiccups during a long live stream never add up to a fatal error.
 */
export const HLS_RETRY_BUDGET_REFILL_MS = 30_000;

/**
 * How far behind the live edge a live HLS stream is played.
 *
 * hls.js counts this in *declared* target durations
 * (`liveSyncDurationCount × #EXT-X-TARGETDURATION`), and a declared target is
 * an upper bound, not a measurement: Twitch declares 6 and ships 2-second
 * segments, so four of them parked the playhead 24s behind the edge inside a
 * 30s sliding window. Six seconds of headroom is nothing — one late playlist
 * refresh dropped the playhead off the back of the window, hls.js jumped to
 * recover (a visible stall), and the drift started again. The target is
 * therefore derived from the segments the playlist actually contains; see
 * `lib/live-latency`.
 *
 * - `LIVE_SYNC_SEGMENT_COUNT`: three real segments. A player needs the
 *   segment it is playing plus the next one already in hand; the third is the
 *   one a late refresh is allowed to cost. It is also the distance from the
 *   edge that HLS itself guarantees is playable (RFC 8216 §6.3.3).
 * - `LIVE_SYNC_MIN_SECONDS`: a floor, because three segments of a
 *   one-second stream is three seconds — less than a single round trip to
 *   this origin and back for a viewer on another continent.
 * - `LIVE_SYNC_MAX_WINDOW_FRACTION`: a ceiling measured against the sliding
 *   window (`totalduration`), which is the failure this fixes: at 24s of 30s
 *   the playhead sat in the last fifth of the window. Keeping it inside the
 *   first 40% leaves the majority of the window as the cushion it is for.
 *
 * Twitch (2s segments, target 6, 30s window): 3 × 2 = 6s, floor and ceiling
 * (12s) both idle — 6s behind, 24s of window to spare.
 * YouTube live (5s segments, 60s window): 3 × 5 = 15s, ceiling 24s idle.
 * A fixed number could not serve both; a 5s-segment stream held 8s from the
 * edge has barely one segment of slack.
 */
export const LIVE_SYNC_SEGMENT_COUNT = 3;
export const LIVE_SYNC_MIN_SECONDS = 4;
export const LIVE_SYNC_MAX_WINDOW_FRACTION = 0.4;

/**
 * How fast a live stream may be played to trim latency back to the target.
 *
 * hls.js otherwise closes the gap by seeking, which is a visible stall; five
 * percent is inaudible and unwatchable-for. It only takes effect while
 * `lowLatencyMode` is on — hls.js's latency controller ignores the rate
 * entirely when it is off — which is why live playback keeps that flag even
 * though neither Twitch nor YouTube advertises LL-HLS parts.
 */
export const LIVE_SYNC_MAX_PLAYBACK_RATE = 1.05;

/**
 * How long a live stall lasts before the stream is reloaded.
 *
 * - `LIVE_STALL_RELOAD_MS`: a stall with nothing to explain it.
 * - `LIVE_EDGE_STALL_RELOAD_MS`: a playhead that has played everything the
 *   playlist lists and is waiting for the next segment. That is a late
 *   playlist — a streamer's upload hiccup on Twitch — and reloading cannot
 *   make it arrive sooner: it restarts the player behind the edge and
 *   replays what was just watched. Thirty seconds is a whole Twitch window;
 *   a playlist frozen that long is worth asking for afresh.
 */
export const LIVE_STALL_RELOAD_MS = 12_000;
export const LIVE_EDGE_STALL_RELOAD_MS = 30_000;

/**
 * How much must be buffered before playback starts or resumes.
 *
 * This is paid in full on every seek: the buffer is empty at the new
 * position, so nothing is displayed until the goal is met. It was raised to
 * 12s while playback was stalling constantly, but that turned out to be the
 * player being torn down and reloaded every few seconds, not a thin
 * cushion. With that fixed, and the origin serving a ranged read at any
 * depth in about 20ms, a large goal buys little and costs a long stare at a
 * spinner after every jump.
 *
 * `SHAKA_BUFFER_GOAL_SECONDS` still fills well ahead once playing, so a
 * stutter is protected against by the buffer that accumulates during
 * playback rather than by delaying its start.
 */
export const SHAKA_REBUFFER_GOAL_SECONDS = 4;

/**
 * Starting bandwidth guess, in bits per second.
 *
 * Shaka's default is optimistic enough to open on the highest rendition and
 * immediately stall on a long-haul link. Starting low costs a few seconds of
 * lower quality and lets the estimate climb from measurements instead of
 * from a guess.
 *
 * Only honoured with `useNetworkInformation` off: otherwise Chrome's
 * `navigator.connection.downlink` — a coarse guess, capped at 10 Mbps —
 * silently replaces it, and Shaka discards every measurement so far each
 * time that guess changes.
 */
export const SHAKA_INITIAL_BANDWIDTH_ESTIMATE = 700_000;

/**
 * Remembering the connection between loads (see `lib/bandwidth-memory.ts`).
 *
 * A measurement older than this says nothing about today's connection. The
 * discount turns a measurement into a guess a little below it, and the
 * ceiling keeps one wild sample from opening on a rendition that stalls.
 */
export const BANDWIDTH_MEMORY_MAX_AGE_MS = 24 * 60 * 60 * 1000;
export const BANDWIDTH_MEMORY_DISCOUNT = 0.8;
export const SHAKA_MAX_REMEMBERED_BANDWIDTH = 40_000_000;
/** How often the running estimate is written to storage while playing. */
export const BANDWIDTH_MEMORY_SAVE_INTERVAL_MS = 10_000;
/** Match the EWMA sampling thresholds used by our ABR manager and memory. */
export const SHAKA_ABR_MIN_SAMPLE_BYTES = 16_000;
export const SHAKA_ABR_MIN_TOTAL_BYTES = 128_000;

/**
 * How quickly the estimate follows measurements: half-lives, in seconds of
 * measured transfer time, of Shaka's fast and slow moving averages (defaults 2
 * and 5). Shorter ones let the estimate reach a better rendition sooner
 * after the cautious opening; the switch interval guards against flapping.
 */
export const SHAKA_ABR_FAST_HALF_LIFE = 1.5;
export const SHAKA_ABR_SLOW_HALF_LIFE = 4;

/**
 * Minimum seconds between automatic quality switches.
 *
 * Shaka's default of 8 keeps a viewer on the cautious opening rendition for
 * that long after the estimate already says a better one is affordable.
 * Four still leaves the estimate enough time to settle between switches.
 */
export const SHAKA_SWITCH_INTERVAL_SECONDS = 4;

/**
 * Seconds of buffered media a quality switch keeps.
 *
 * Shaka appends a switch after everything already buffered unless the
 * buffer is cleared, and this player buffers a minute ahead: a correct
 * upward switch was invisible for that long, which reads as "auto is stuck
 * on low". Clearing beyond this margin makes a switch visible in seconds.
 * The margin is what protects the other direction — a downward switch on a
 * congested link still keeps several times `SHAKA_REBUFFER_GOAL_SECONDS` of
 * already-downloaded media while the lower rendition refills.
 *
 * It is also what a switch costs: everything past the margin was fetched
 * and is thrown away. That price rises with the buffer goal, so the margin
 * is a good deal larger than the rebuffering goal.
 */
export const SHAKA_SWITCH_SAFE_MARGIN_SECONDS = 20;

/**
 * How many segments Shaka may fetch ahead of the one it needs next.
 *
 * Every segment costs a full viewer -> Cloudflare -> tunnel -> origin -> CDN
 * round trip, and fetching strictly one at a time leaves the link idle for
 * that whole wait — which also depresses the measured bandwidth the ABR
 * logic learns from.
 */
export const SHAKA_SEGMENT_PREFETCH_LIMIT = 2;

/**
 * How many ladder rungs above the drawing surface auto quality may go.
 *
 * The surface is the media element's height times the device pixel ratio.
 * The smallest rung that covers it is the floor; this many rungs above are
 * still allowed, because a higher rendition carries a better bitrate even
 * when downscaled. Bandwidth still gates the choice. Without any cap a
 * fast link was handed 4K AV1 for a laptop-sized player: 13–28 MB
 * segments, and every seek stared at a spinner until one had arrived.
 *
 * This is the headroom of the Balanced quality mode; `lib/quality-mode`
 * holds the other two a viewer can choose instead.
 */
export const ABR_LEVELS_ABOVE_SURFACE = 1;

/**
 * The shortest transfer the latency correction will work with, in
 * milliseconds. Subtracting the wait for headers from an interval this
 * short leaves noise, so the uncorrected time is kept instead.
 */
export const ABR_CACHE_LOAD_THRESHOLD_MS = 20;

/**
 * Below this many milliseconds Shaka treats a response as served from the
 * browser's cache and ignores it.
 *
 * This is Shaka's own default. It used to be set to the correction
 * threshold above, four times wider, which discarded the *fastest*
 * measurements: a viewer close to the origin is served a segment from the
 * proxy's memory cache in well under 20 ms, and that is a real transfer
 * over a real network, not a cache hit inside their browser. Throwing those
 * away biases the estimate down for exactly the viewers whose connection is
 * fast.
 */
export const SHAKA_CACHE_LOAD_THRESHOLD_MS = 5;

/**
 * How often the playback statistics re-read the live measurements — the
 * bandwidth estimate and the dropped-frame ratio — in milliseconds. They
 * change with every segment; the overlay only has to stay readable.
 */
export const PLAYER_STATS_REFRESH_MS = 1000;

/**
 * What a screen share costs and looks like.
 *
 * The sharer uploads one copy and the server sends one copy to each viewer,
 * so this bitrate is spent once on the sharer's uplink and once per viewer
 * on the server's: four friends on `smooth` is about 32 Mbit/s leaving a
 * single Python worker. Gameplay is motion, so the presets buy frame rate
 * before resolution, and `light` exists for a thin uplink — or for a room
 * with more people in it than the server should be encoding for.
 */
export const SHARE_QUALITY_PRESETS = {
    smooth: { label: 'Smooth — 1080p60', width: 1920, height: 1080, frameRate: 60, maxBitrateBps: 8_000_000 },
    sharp: { label: 'Sharp — 1440p30', width: 2560, height: 1440, frameRate: 30, maxBitrateBps: 10_000_000 },
    light: { label: 'Light — 720p30', width: 1280, height: 720, frameRate: 30, maxBitrateBps: 3_000_000 },
} as const;

export type ShareQuality = keyof typeof SHARE_QUALITY_PRESETS;
export const DEFAULT_SHARE_QUALITY: ShareQuality = 'smooth';

/**
 * How much screen one chunk holds, in milliseconds — the latency knob.
 *
 * `MediaRecorder` hands over a chunk every `timeslice`, and nothing can be
 * relayed before its chunk is complete, so this number is the floor under
 * the delay a viewer sees: a quarter of a second of encoding, plus the two
 * WebSocket hops, plus whatever the viewer's `SourceBuffer` is holding.
 * Lower would buy latency and spend it on overhead — every chunk is a frame
 * on two sockets and a wake-up in a worker that also serves the proxy —
 * and Chromium's muxer does not usefully split below about a tenth of a
 * second anyway.
 */
export const SHARE_TIMESLICE_MS = 250;

/**
 * How often the encoder is asked for a keyframe, in milliseconds.
 *
 * Only a keyframe lets a decoder start from nothing, so this is how long a
 * viewer who joins mid-share — or one the server has just restarted at the
 * live edge — can be left looking at a picture that has not resolved yet.
 * Keyframes are expensive, which is why this is not a second.
 */
export const SHARE_KEYFRAME_INTERVAL_MS = 2000;

/**
 * Containers to record in, best first.
 *
 * WebM only: `MediaRecorder`'s MP4 output is not fragmented the way Media
 * Source needs, so it plays back nowhere. VP8 leads because it encodes
 * 1080p60 of moving screen in real time on far more machines than VP9, and
 * this runs on whatever the sharer happens to own.
 */
export const SHARE_MIME_CANDIDATES = [
    'video/webm;codecs=vp8,opus',
    'video/webm;codecs=vp9,opus',
    'video/webm;codecs=vp8',
    'video/webm;codecs=vp9',
] as const;

/**
 * How much of the share a viewer keeps behind the playhead, in seconds.
 *
 * A live stream that is never trimmed grows for as long as it runs, and it
 * grows inside the browser's media memory rather than the tab's. Nobody
 * scrubs backwards through a screen share, so the past is dropped.
 */
export const SHARE_BUFFER_KEEP_SECONDS = 20;

/**
 * How far behind the newest buffered frame a viewer may drift before it is
 * moved back to the live edge, in seconds.
 *
 * Drift accumulates from every stall: the element keeps playing at 1x from
 * wherever it was, so a two-second pause becomes two seconds of permanent
 * delay. A share is worth watching only live, so it is taken back.
 */
export const SHARE_LIVE_EDGE_MAX_SECONDS = 2;

/** How often a share viewer checks how far behind the live edge it is. */
export const SHARE_LIVE_EDGE_CHECK_MS = 1000;

/**
 * How long a share viewer waits before opening its media socket again.
 *
 * Reconnecting is how a viewer recovers from anything transient — the share
 * announced a moment before the socket was ready, a proxy dropping an idle
 * connection — and the server gives it the header again, so it costs the
 * picture and nothing else. Closes that say "not you" or "too slow" are not
 * retried at all.
 */
export const SHARE_RECONNECT_DELAY_MS = 2000;

/**
 * How many times a viewer rebuilds its decoder before giving up.
 *
 * A `SourceBuffer` that has failed is finished — there is no way to revive
 * one in place — so the answer is a new socket, which the server starts
 * from the initialisation segment and a fresh cluster. Bounded, because a
 * stream this browser genuinely cannot play would otherwise reconnect for
 * ever and say nothing.
 */
export const SHARE_DECODE_RETRY_LIMIT = 2;

/**
 * How many bytes may sit unsent on the sharer's socket before the room
 * tells them their uplink is the bottleneck.
 *
 * Roughly half a second of the default preset. There is nothing the page
 * can do about it on the sharer's behalf: the chunks are one continuous
 * byte stream, so skipping some would hand every viewer a hole they cannot
 * decode. Lowering the quality is the remedy, and it is the sharer's to
 * choose.
 */
export const SHARE_PUBLISHER_BACKLOG_BYTES = 512 * 1024;

/**
 * How close to the end of a video its successor is prepared, in seconds.
 *
 * The server does this on its own beat; the client asks as well, because
 * the server only sees rooms that are playing and only knows a duration it
 * was told. Both are idempotent: the work lands in the same caches.
 */
export const PREWARM_NEXT_VIDEO_SECONDS = 45;

/**
 * The in-page cache of an announced jump's destination (lib/jump-cache.ts):
 * the most it may hold, and how long an entry is kept waiting for the jump.
 * A destination is two subsegments of video plus audio — a few megabytes at
 * 1080p, tens at 4K — announced about twenty seconds before the skip.
 */
export const JUMP_CACHE_MAX_BYTES = 96 * 1024 * 1024;
export const JUMP_CACHE_TTL_MS = 120_000;
/** A destination already this far inside the buffer needs no fetching. */
export const JUMP_BUFFERED_MARGIN_SECONDS = 2;

/**
 * How rarely a player repeats an unchanged quality report to the server, in
 * milliseconds. A change — a different rung, cap or mode — is reported as
 * it happens; this only keeps a steady picture from talking every second.
 */
export const QUALITY_REPORT_INTERVAL_MS = 30_000;

/**
 * Codec preference, most efficient first.
 *
 * A player commits to one codec family for the session, so this decides
 * which ladder it adapts within. AV1 carries the same picture at roughly
 * half the bitrate of H.264, which is the difference between playing and
 * buffering on a constrained link.
 */
export const SHAKA_PREFERRED_VIDEO_CODECS = ['av01', 'vp09', 'avc1'] as const;

/** Segment requests worth retrying before giving up, and the gap between them. */
export const SHAKA_SEGMENT_RETRIES = 4;
export const SHAKA_RETRY_BASE_DELAY_MS = 500;
export const SHAKA_REQUEST_TIMEOUT_MS = 45_000;

/**
 * The media type of the generated manifest. Handing it to Shaka saves the
 * request it otherwise sends to guess the type of an extension-less URL —
 * one more round trip, a quarter of a second from Japan, before anything
 * can start.
 */
export const DASH_MIME_TYPE = 'application/dash+xml';

/**
 * Shaka's `abr.bandwidthDowngradeTarget` default: a variant is only chosen
 * while the estimate exceeds its bitrate by this margin. Used to predict the
 * rung a load opens on (`openingPlan` in lib/abr.ts).
 */
export const SHAKA_BANDWIDTH_DOWNGRADE_TARGET = 0.95;
/**
 * The lowest rung that dropped frames alone may push auto quality to.
 *
 * Shaka bans the playing rung for a while whenever more than 15% of frames
 * in a two-second window were dropped, then picks again from what is left.
 * When the drops come from the viewer's machine (no hardware acceleration,
 * a refresh-rate mismatch, a busy GPU), they continue at every resolution,
 * so the bans go all the way down to 144p and the picture is ruined without
 * fixing anything. Below this height, stuttering video is still better to
 * watch than a smooth smear. Bandwidth can still choose lower rungs.
 */
export const DROPPED_FRAMES_FLOOR_HEIGHT = 480;

/** A typical audio track's bitrate, added to a video rung when predicting. */
export const OPENING_PLAN_AUDIO_BPS = 128_000;

/**
 * Asking the server to warm the bytes at one position of one video
 * (`prewarmPosition` in lib/prewarm.ts). The same request repeated within
 * this window is dropped: a pointer resting on the same spot, or a load and
 * its own preload, would otherwise ask twice for the same segment.
 */
export const PREWARM_POSITION_DEDUPE_MS = 5_000;
/**
 * How long the pointer must rest on the seek bar or a queue row before the
 * position under it is warmed. A pointer passing over on its way elsewhere
 * is not an intention to watch there.
 */
export const HOVER_PREWARM_DELAY_MS = 300;

/**
 * Resolving a pasted link before the viewer clicks. The debounce keeps a
 * link being typed out from being resolved at every keystroke; a speculative
 * result older than the reuse window is asked for again (the server answers
 * that from its cache).
 */
export const SPECULATIVE_RESOLVE_DEBOUNCE_MS = 400;
export const SPECULATIVE_RESOLVE_MAX_AGE_MS = 60_000;

/**
 * How long after a video's first frame its startup report waits, counting
 * stalls, before it is sent (`lib/playback-timing.ts`). A video change sends
 * it early.
 */
export const PLAYBACK_TIMING_STALL_WINDOW_MS = 30_000;

/**
 * When a queued video resumes where the room left it, in seconds: not for
 * the first few (not worth it), and not in the last stretch (a replay starts
 * over). The server decides (`ConnectionManager.RESUME_MIN_SECONDS` and
 * `RESUME_END_GUARD_SECONDS`); these must match it, because the player
 * preloads the position it expects the server to announce.
 */
export const RESUME_MIN_SECONDS = 5;
export const RESUME_END_GUARD_SECONDS = 15;
