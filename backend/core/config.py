"""
Core configuration and constants for the Watch Together backend.
"""
import os

# Cache configuration
CACHE_DIR = "data/cache"
# yt-dlp's own cache (preprocessed player JS, signature functions). Kept on
# the data volume so a container rebuild does not force it to re-fetch and
# re-parse YouTube's player script on every resolve. Bounded by size and age
# in cache_cleanup_task() because preprocessed players are ~4.5 MB each.
YTDLP_CACHE_DIR = "data/yt_dlp_cache"
YTDLP_CACHE_MAX_BYTES = 64 * 1024 * 1024  # 64 MB (~14 preprocessed players)
YTDLP_CACHE_TTL_SECONDS = 7 * 24 * 3600  # 7 days
# Periodic yt-dlp update check. `start.sh` refreshes yt-dlp at container boot,
# and when `YTDLP_AUTO_UPDATE=true` the running process also checks PyPI on
# this interval and gracefully restarts once idle if a newer stable release is
# published (Docker restarts the container through `start.sh`).
YTDLP_AUTO_UPDATE = os.environ.get("YTDLP_AUTO_UPDATE", "true").strip().lower() == "true"
YTDLP_UPDATE_CHECK_INTERVAL_SECONDS = max(
    60, int(os.environ.get("YTDLP_UPDATE_CHECK_INTERVAL_SECONDS", "3600"))
)
YTDLP_UPDATE_IDLE_POLL_SECONDS = 60
YTDLP_UPDATE_CHECK_TIMEOUT_SECONDS = 15.0
YTDLP_PYPI_JSON_URL = "https://pypi.org/pypi/yt-dlp/json"
# Segment cache budget. Once it is reached, nothing new is cached at all
# until the janitor evicts — so a budget smaller than a viewing session
# silently turns caching off partway through. An hour of 1080p is a couple
# of GB; `MIN_DISK_FREE_BYTES` is the real safety floor.
MAX_CACHE_SIZE_GB = float(os.environ.get("MAX_CACHE_SIZE_GB", "4"))
MAX_CACHE_SIZE_BYTES = int(MAX_CACHE_SIZE_GB * 1024 * 1024 * 1024)
# Segment bodies are immutable and keyed on the rendition's stable identity,
# so an entry stays valid for as long as it is worth keeping. The size cap
# above is what actually bounds the cache; this only expires cold content.
CACHE_TTL_SECONDS = 21600  # 6 hours
# Free space the segment cache never eats into. The host disk is shared (and
# small); with only 500 MB left over, the cache filled it to the point where
# SQLite failed every room save with "database or disk is full".
MIN_DISK_FREE_BYTES = int(float(os.environ.get("MIN_DISK_FREE_GB", "2")) * 1024 * 1024 * 1024)
MAX_CACHEABLE_FILE_BYTES = 50 * 1024 * 1024  # Don't cache files larger than 50MB
# A partial download left by a crash or a client that vanished mid-body. It
# can never be completed, so it is removed once no writer could still own it.
STALE_TEMP_FILE_SECONDS = 3600
# How long a measured cache size may be reused. The size is consulted on
# every proxied request and measuring it means scanning the whole cache
# directory, which is thousands of files once the cache is warm.
CACHE_SIZE_MEASURE_TTL_SECONDS = 10
# How much a full cache frees in one pass. Evicting only enough for the body
# in hand would rescan the directory for every segment; freeing a batch
# amortises that over many writes.
CACHE_EVICTION_BATCH_BYTES = MAX_CACHE_SIZE_BYTES // 10

# googlevideo byte ranges. A `Range` header is served through the throttled
# progressive path; the `range=` query parameter returns the same bytes at
# full speed, which is what yt-dlp uses. See services/gvs_range.py.
GVS_HOST_SUFFIX = ".googlevideo.com"
# Cap for a range request with no end. yt-dlp fetches in chunks of the same
# size, and an uncapped request would pull the rest of the file.
GVS_MAX_RANGE_BYTES = 10 * 1024 * 1024
# A googlevideo media file requested with no byte range at all. No player
# does this — media elements send `Range: bytes=0-`, Shaka and hls.js ask
# for exact spans — but download managers and video-sniffer extensions do,
# grabbing every rendition the page touches in full. One such client pulled
# 17 of 18 GB served in a window, starving real segment fetches. Files above
# this size are refused unless a range is given.
GVS_UNRANGED_MAX_BYTES = 50 * 1024 * 1024

# In-memory cache configuration for hot segments
MEMORY_CACHE_SIZE_BYTES = 256 * 1024 * 1024  # 256 MB in-memory LRU cache
MEMORY_CACHE_MAX_ITEM_PERCENT = 0.25  # Don't cache items > 25% of max size

# Prefetch configuration
PREFETCH_VIDEO_COUNT = 3  # Number of video segments to prefetch
PREFETCH_AUDIO_COUNT = 5  # Number of audio segments to prefetch (more critical)
PREFETCH_SESSION_TTL = 300  # 5 minutes - cleanup inactive prefetch sessions
# Read-ahead of a playing DASH stream: how many subsegments after the one a
# viewer just requested are fetched into memory. Video subsegments run about
# five seconds, audio about ten.
PREFETCH_AHEAD_VIDEO_SUBSEGMENTS = 2
PREFETCH_AHEAD_AUDIO_SUBSEGMENTS = 1
# Concurrent read-ahead fetches across the instance, kept apart from the
# warms of jumps and starts so neither starves the other.
PREFETCH_READ_AHEAD_CONCURRENCY = 4
# Ceiling on span warms waiting or running at once.
PREFETCH_MAX_PENDING_SPANS = 32
# How long a request waits for someone else's fetch of the same bytes before
# fetching them itself. Joining is almost always faster — that fetch started
# earlier — but a stuck one must not hold a viewer for long.
INFLIGHT_JOIN_TIMEOUT_SECONDS = 4
# How long a registered fetch counts as under way at most. A streamed
# response that never started (its viewer left first) cannot release its
# registration; past this it is ignored and dropped. Short, because until
# then a request for those bytes waits INFLIGHT_JOIN_TIMEOUT_SECONDS first.
INFLIGHT_MAX_AGE_SECONDS = 30

# How long an idle upstream connection is kept for the next request. httpx
# drops one after 5s, and once a player's buffer is full it asks for the next
# subsegment about every five seconds: each then paid for a new TCP and TLS
# handshake with the CDN.
UPSTREAM_KEEPALIVE_SECONDS = 60.0
UPSTREAM_MAX_CONNECTIONS = 100
UPSTREAM_MAX_KEEPALIVE_CONNECTIONS = 20

# How long a room message may wait on one member's full socket buffer. Only a
# connection that has stopped reading gets there; it is closed, and the
# member's page reconnects and is sent the room's current state.
ROOM_SEND_TIMEOUT_SECONDS = 5.0
# WebSocket close code "try again later".
ROOM_CLOSE_STALLED = 1013

# --- Sharing a screen with the room ----------------------------------------
# The media travels through this process: the sharer's browser encodes its
# screen with MediaRecorder and pushes the chunks up `/ws/share/{room}`, and
# this server copies every chunk to every viewer of that room. The origin
# publishes no ports and the tunnel carries HTTP and WebSocket only, so this
# is the only media path that works here — at the cost of latency and of
# every viewer's bandwidth crossing a single Python worker. The ceilings
# below are what keeps that cost bounded; see services/share_relay.py.
SHARE_TITLE_MAX_LENGTH = 80
SHARE_QUALITY_MAX_LENGTH = 20
# The MIME type the sharer announces, e.g. `video/webm;codecs=vp8,opus`. It
# is echoed to viewers, which create a SourceBuffer with it, so it is capped
# to something a media type can plausibly be.
SHARE_FORMAT_MAX_LENGTH = 120
# A text frame on the media socket. Only the format announcement is sent as
# text, so this is far above anything legitimate; without it the only limit
# would be the server's own frame size, which is measured in megabytes.
SHARE_CONTROL_MAX_BYTES = 4 * 1024
# The first chunk carries the container header and is retained for the whole
# share, because a viewer joining later cannot decode a byte without it. A
# WebM header runs to a couple of kilobytes; this is far above that and far
# below anything worth holding in the memory that also serves rooms.
SHARE_HEADER_MAX_BYTES = 1024 * 1024
# One media chunk. At the highest preset a quarter-second of 1080p60 is a
# few hundred kilobytes; anything past this is not a screen share.
SHARE_CHUNK_MAX_BYTES = 4 * 1024 * 1024
# What one viewer may have waiting to be sent before the relay decides it is
# behind rather than briefly busy. Two megabytes is roughly two seconds of
# the default preset: past that the viewer would be watching the past.
SHARE_VIEWER_QUEUE_MAX_BYTES = 2 * 1024 * 1024
SHARE_VIEWER_QUEUE_MAX_CHUNKS = 48
# How often a viewer may be restarted at the live edge before it is dropped
# instead. A hiccup is normal; four in half a minute is a connection that
# cannot carry the share, and pretending otherwise only wastes the server's
# bandwidth on a picture nobody can watch.
SHARE_VIEWER_MAX_RESYNCS = 3
SHARE_VIEWER_RESYNC_WINDOW_SECONDS = 30.0
# Ceilings on what the relay may hold at once. Worst case for memory is
# rooms x viewers x queue bytes, plus one retained header per room:
# 4 x 8 x 2 MB + 4 MB, or about 68 MB, in a process that also holds the room
# state, the segment caches and the rate limiter.
SHARE_RELAY_MAX_ROOMS = 4
SHARE_RELAY_MAX_VIEWERS = 8
# Control messages on the media socket. Media is binary; these are text, so
# the two can never be confused for one another.
SHARE_CONTROL_FORMAT = "format"
SHARE_CONTROL_RESYNC = "resync"
SHARE_CONTROL_ENDED = "ended"
SHARE_CONTROL_TOO_SLOW = "too_slow"
# Close codes for the media socket, in the range applications own. A browser
# sees these, so each one has to mean exactly one thing to the room's UI.
SHARE_CLOSE_PROTOCOL = 4400
SHARE_CLOSE_NOT_AUTHORIZED = 4403
SHARE_CLOSE_NO_SHARE = 4404
SHARE_CLOSE_TOO_SLOW = 4408
SHARE_CLOSE_BUSY = 4409
SHARE_CLOSE_ENDED = 4410
SHARE_CLOSE_TOO_MANY_VIEWERS = 4429

# A TURN relay the shared browser can bounce its own WebRTC media off. This
# is neko's media path, not the room's screen share — that goes through this
# server now — so only the URL is read here, as the answer to "has the
# operator arranged a way for neko's picture to get out at all?". The
# credentials neko itself needs are given to the container through
# BROWSER_ICE_SERVERS. See services/shared_browser.media_transport.
WEBRTC_TURN_URL = os.getenv("WEBRTC_TURN_URL", "").strip()


def _env_flag(name: str, default: bool = False) -> bool:
    """A boolean from the environment, spelled the way an operator would."""
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("true", "1", "yes", "on")


# --- A shared browser in the room -------------------------------------------
# A neko container (https://github.com/m1k1o/neko) runs a real browser on the
# server and streams its screen to the room over WebRTC, with whoever holds
# control typing into it. The room shows it in the player area, exactly where
# a screen share goes, and for the same reason: one player, one source.
#
# It is off unless an operator turns it on, because unlike everything else in
# this stack it cannot work behind the tunnel alone. cloudflared carries HTTP
# and WebSocket; neko's media is WebRTC, which needs either a port open on the
# host or a TURN relay to bounce off. See BROWSER_MEDIA_* below.
BROWSER_ENABLED = _env_flag("BROWSER_ENABLED", False)
# Where the backend reaches neko inside the stack. This is operator
# configuration, not user input, so it is fetched directly rather than through
# services/upstream.py — whose whole job is to refuse private addresses.
BROWSER_INTERNAL_URL = os.getenv("BROWSER_INTERNAL_URL", "http://neko:8080").rstrip("/")
# The prefix neko is served under, on this origin. Three things must agree on
# it: nginx's `location`, neko's own NEKO_SERVER_PATH_PREFIX, and the iframe
# the room renders. It is a constant rather than an environment variable so
# they cannot drift apart.
BROWSER_PATH_PREFIX = "/neko"
# neko's own UI, asked to render as an embed: no sidebar, no chat, just the
# screen and the controls that put a cursor on it.
BROWSER_EMBED_QUERY = "embed=1"
# Passwords for neko's `multiuser` member provider. They never leave this
# process: the browser is handed a *session*, minted here (see
# services/shared_browser.py), and never a password.
BROWSER_USER_PASSWORD = os.getenv("BROWSER_USER_PASSWORD", "")
BROWSER_ADMIN_PASSWORD = os.getenv("BROWSER_ADMIN_PASSWORD", "")
# The cookie neko authenticates with, and how long the one this server sets
# on a member's browser lives. Short: it is re-minted whenever the room opens
# the browser, so there is no reason for it to outlive a sitting.
BROWSER_SESSION_COOKIE_NAME = "NEKO_SESSION"
BROWSER_SESSION_MAX_AGE_SECONDS = 4 * 3600
# Set `Secure` on that cookie. On by default because the deployment is behind
# HTTPS; a plain-HTTP development stack has to turn it off or the browser
# will not store it.
BROWSER_SESSION_COOKIE_SECURE = _env_flag("BROWSER_SESSION_COOKIE_SECURE", True)
BROWSER_REQUEST_TIMEOUT_SECONDS = 10.0
BROWSER_TITLE_MAX_LENGTH = 80
# How long a health answer is reused. Every room asks on load, and an
# enabled-but-absent container makes each of those wait out the timeout
# above; without this, one misconfigured instance spends a request per room
# per page load on a connection that will not open.
BROWSER_HEALTH_CACHE_SECONDS = 10.0

# How media leaves the neko container. Neither of these is something this
# server can test for, so both are read from configuration and reported to
# the room as-is; what the room must never do is offer a button that cannot
# work. See `services/shared_browser.media_transport`.
#
# The public address announced as an ICE candidate (NEKO_WEBRTC_NAT1TO1),
# together with the UDP ports published on the host (NEKO_WEBRTC_EPR). Both
# are needed: an announced address with nothing listening behind it is worse
# than no announcement at all.
BROWSER_PUBLIC_IP = os.getenv("BROWSER_PUBLIC_IP", "").strip()
BROWSER_UDP_PORTS = os.getenv("BROWSER_UDP_PORTS", "").strip()
# Transports, in the order they are preferred. Direct UDP is a hop shorter
# and costs nobody bandwidth; a relay works where no port can be opened.
BROWSER_TRANSPORT_UDP = "udp"
BROWSER_TRANSPORT_TURN = "turn"
# Why the room cannot open a browser, as codes rather than sentences: the
# wording belongs to the interface that shows it.
BROWSER_UNAVAILABLE_DISABLED = "disabled"
BROWSER_UNAVAILABLE_NO_MEDIA_PATH = "no_media_path"
BROWSER_UNAVAILABLE_NO_PASSWORD = "no_password"
BROWSER_BUSY_OTHER_ROOM = "another_room"
BROWSER_BUSY_LIVE_SHARE = "live_share"


# --- Warming what the room is about to need ---------------------------------
# A jump lands in an empty buffer, so the player shows nothing until a whole
# segment has arrived from the CDN. Both kinds of jump this room makes are
# known in advance — a SponsorBlock skip is scheduled, and the next queue
# entry is coming as the current video runs out — so the bytes can be in the
# cache before anyone asks for them.

# How long before a scheduled skip its destination is warmed. Long enough to
# cover fetching a few megabytes from the CDN, short enough that the bytes
# are still in the memory cache when the skip fires.
PREWARM_SKIP_LEAD_SECONDS = 20
# How many subsegments to warm at a position, per stream: the one serving
# it and the one after, which is what a player needs before it resumes
# (SHAKA_REBUFFER_GOAL_SECONDS on the frontend) at YouTube's ~5 s video
# subsegments. Warmed as exact spans read from the rendition's index, so
# the player's request for each is answered verbatim from memory.
PREWARM_POSITION_SUBSEGMENTS = 2
# The rendition warmed for a start nobody has reported a rung for yet: the
# tallest at or below this height. Most viewers' players land here.
PREWARM_DEFAULT_HEIGHT = 1080
# Video codec families in the order the player prefers them (the frontend's
# SHAKA_PREFERRED_VIDEO_CODECS), for picking which ladder a start opens on.
PREWARM_CODEC_PREFERENCE = ("av01", "vp09", "avc1")
# Concurrent speculative fetches for warming jumps and starts. Demand
# requests never wait on these.
PREWARM_CONCURRENCY = 4
# Announced warms (/api/prewarm: a load, a hover on the seek bar or a queue
# row) a member may request per minute. The player debounces them; this
# bounds a misbehaving client.
PREWARM_RATE_LIMIT_PER_MINUTE = 120
BUFFER_STATUS_RATE_LIMIT_PER_MINUTE = 90
# Longest URL a member may queue or ask to warm.
QUEUE_URL_MAX_LENGTH = 2048
# Latest position /api/prewarm accepts, in seconds (a day; longer is not a video).
PREWARM_MAX_POSITION_SECONDS = 86_400
# How many unresolvable queued entries one advance moves past before it
# stops the room instead.
QUEUE_UNRESOLVABLE_SKIP_LIMIT = 3
# How close to the end of a video the next queue entry is prepared: its
# manifest is built (which probes every rendition) and its opening bytes are
# warmed, so the advance hits caches all the way down.
PREWARM_NEXT_VIDEO_SECONDS = 45
# Ceiling on warms in flight, so a busy instance cannot spend itself on
# speculation. Demand requests never wait on these.
PREWARM_MAX_TASKS = 6
# How many renditions of each kind one warm may cover. A room usually has
# everyone on the same rung, but a viewer with a small window and one in
# fullscreen are legitimately on different ones.
PREWARM_MAX_VIDEO_RENDITIONS = 2
PREWARM_MAX_AUDIO_RENDITIONS = 1
# How long a stream counts as "being played" after its last segment request,
# and how many such streams are remembered at once.
ACTIVE_STREAM_TTL_SECONDS = 120
ACTIVE_STREAM_LIMIT = 64
# How much life a resolve's signed URLs must have left before anything is
# fetched with them. A URL past its `expire` is answered 403 by the CDN
# whatever cookies it carries, so probing one is not a fetch that might fail
# but a guaranteed refusal per rendition; below this the video is resolved
# again instead. The margin has to cover the probe, the opening bytes and
# the first minutes of playback that follow.
STREAM_URL_MIN_LIFETIME_SECONDS = 600
# The same question for a request someone is waiting on, where the answer is
# different: serve whatever is still signed. A site that issues short-lived
# URLs plays perfectly well — the player asks for a fresh resolve when a
# fetch is refused — so demanding the margin above would turn "early" into
# "unplayable". Only a URL whose deadline has actually passed is replaced.
STREAM_URL_SERVE_MIN_SECONDS = 0
# How long a video that could not be prepared is left alone. The heartbeat
# comes every 5 seconds, so without this a video nobody can warm is retried
# nine times in the last PREWARM_NEXT_VIDEO_SECONDS of the one before it —
# and each retry would be a yt-dlp run or a full ladder of doomed probes.
PREWARM_RETRY_AFTER_SECONDS = 900
# How many such videos are remembered at once.
PREWARM_FAILURE_LIMIT = 32

# Format cache configuration
FORMAT_CACHE_TTL_SECONDS = 7200  # 2 hours - YouTube URLs typically valid for 6 hours
# Live streams get a much shorter entry. A live playlist URL carries a signed
# token with its own expiry (Twitch usher tokens died mid-session in
# production, turning every proxied fetch into a 403), and a cached live
# format keeps handing that dead URL to every viewer who re-resolves. Five
# minutes still deduplicates the resolve fan-out when a room full of members
# receives the same set_video broadcast.
FORMAT_CACHE_LIVE_TTL_SECONDS = 300
# Bump whenever the shape of a resolved video changes (a new field the
# client renders, a renamed one). Entries written under another version are
# treated as misses: otherwise a deploy that adds a field stays invisible
# for every already-cached video until its TTL runs out.
FORMAT_CACHE_SCHEMA_VERSION = 3

# PO token provider (bgutil) for YouTube.
#
# The bgutil yt-dlp plugin reads its address from the
# `youtubepot-bgutilhttp:base_url` extractor arg and otherwise defaults to
# 127.0.0.1:4416 — which is nothing inside the backend container, where the
# provider is a separate service. It must be passed explicitly.
POT_PROVIDER_URL = os.environ.get(
    "BGUTIL_YTDLP_POT_PROVIDER_URL", "http://127.0.0.1:4416")

# Extractor args every YouTube extraction needs so the provider is reachable.
POT_PROVIDER_EXTRACTOR_ARGS = {
    "youtubepot-bgutilhttp": {"base_url": [POT_PROVIDER_URL]},
}

# Cookies are live session credentials and are never persisted: the copy
# the extension posts lives in process memory and is dropped this long
# after its last refresh. The extension re-syncs every ten minutes
# (SYNC_INTERVAL_MINUTES in extension/background.js), so this tolerates two
# missed syncs and still lets a closed browser's copy die within the hour.
COOKIE_MEMORY_TTL_SECONDS = 30 * 60
COOKIE_MAX_BYTES = 1 * 1024 * 1024  # One member's Netscape cookie file
COOKIE_STORE_MAX_USERS = 200  # Bounds memory: at most this many members' cookies at once

# yt-dlp reads cookies from a file, so one is written for the duration of a
# single extraction and removed afterwards. It goes into a fresh private
# directory under this location — /dev/shm is RAM-backed on Linux and in
# Docker, so nothing reaches a disk; elsewhere the system temp directory.
_RAM_BACKED_TMP = "/dev/shm"
COOKIE_SCRATCH_DIR = os.environ.get(
    "COOKIE_SCRATCH_DIR",
    _RAM_BACKED_TMP if os.path.isdir(_RAM_BACKED_TMP) and os.access(_RAM_BACKED_TMP, os.W_OK) else None,
)
COOKIE_SCRATCH_PREFIX = "wt-cookies-"
COOKIE_FILE_MODE = 0o600  # The scratch file: owner read/write only

# Sites whose videos may be resolved with a *room member's* cookies when the
# requester has none: the single-video extractors of YouTube, Twitch and
# Kick. Channel, playlist, feed and history pages are deliberately absent —
# extracted with a lender's session they would publish that member's
# account to the room. A member's own cookies are not limited by this list.
COOKIE_SHARE_EXTRACTORS = frozenset({
    "youtube",
    "twitch:vod", "twitch:clips", "twitch:stream",
    # yt-dlp 2026.10.26 split Kick clips: `kick:clip` is one clip, while
    # `kick:clips` and `kick:videos` are a channel's lists and never lend.
    "kick:vod", "kick:clip", "kick:live",
})
# Cookies a site sets only for a signed-in account. Every visitor gets some
# cookies (YouTube's VISITOR_INFO1_LIVE, YSC and PREF), so holding cookies for
# a site does not make a member someone who can lend a sign-in. A site not
# listed here counts any live cookie.
SIGN_IN_COOKIES = {
    "youtube.com": frozenset({
        "SID", "__Secure-1PSID", "__Secure-3PSID",
        "SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID", "LOGIN_INFO",
    }),
    "twitch.tv": frozenset({"auth-token"}),
}
# How long a member who left a room keeps lending to it. A room left open in
# a background tab drops its socket whenever Chrome discards or freezes the
# tab, or the laptop sleeps, while the member's extension goes on syncing;
# without this the next video anyone else loads runs signed out. It matches
# the cookie TTL: a browser that has stopped syncing has no cookies to lend
# after this long anyway.
COOKIE_LEND_GRACE_SECONDS = COOKIE_MEMORY_TTL_SECONDS
# Query parameters that put a watch URL into playlist context. yt-dlp runs
# with `noplaylist`, so the extraction stays a single video either way.
YOUTUBE_PLAYLIST_PARAMS = frozenset({"list", "index", "start_radio"})

# Rate limiting for upload endpoints
RATE_LIMIT_WINDOW_SECONDS = 60.0
RATE_LIMIT_MAX_REQUESTS = 10  # Uploads allowed per user per window
RATE_LIMIT_STORE_MAX_KEYS = 1000  # Counters kept before stale ones are pruned

# Rungs kept per codec family. A player commits to one codec for the
# session, so each family needs a complete ladder of its own — a budget
# shared across codecs leaves the chosen one with gaps and nothing to drop
# to. Each rendition costs one small range request to probe, cached for
# hours afterwards.
QUALITY_LADDER_SIZE = 8

# Stream URL -> resolving member, kept in memory so the proxy can attach the
# right cookies without a database read per segment. Each video registers
# its whole quality ladder, so this covers a few hundred videos.
STREAM_OWNER_MAX_ENTRIES = 20_000

# Seek-bar preview thumbnails. yt-dlp lists YouTube's storyboards as
# `sb<n>` formats at a few sizes; the sheet closest to this frame width is
# sent to the client (the smallest sheets are too blurry, the largest are
# several megabytes each).
STORYBOARD_PREFERRED_FRAME_WIDTH = 320

# DASH manifest generation
MANIFEST_PROBE_BYTES = 64 * 1024  # Prefix read to locate ftyp/moov/sidx
# Ceiling for a re-probe once a `sidx` header states its real size. A segment
# index carries 12 bytes per segment, so a multi-hour VOD outgrows the prefix
# above — 101 KB at 12 hours, 159 KB at 19. This bounds what a URL can make the
# server hold: the declared size comes from the remote file, not from us.
MANIFEST_MAX_INDEX_BYTES = 4 * 1024 * 1024
MANIFEST_INDEX_CACHE_TTL_SECONDS = 7200  # Byte ranges are stable per rendition
MANIFEST_INDEX_CACHE_MAX_ENTRIES = 500
MANIFEST_MIN_BANDWIDTH = 1000  # Floor so a manifest never declares 0 bps
MANIFEST_MAX_VIDEO_REPRESENTATIONS = 24  # Room for a full ladder per codec family
MANIFEST_MAX_AUDIO_REPRESENTATIONS = 64  # One best rendition per language and role

# Identity of a WebSocket member the deployment could not authenticate.
# Guests never own cookies and are never a cookie source for a room.
GUEST_IDENTITY = "Guest"

# Cookies leave this server over these schemes only, whatever the cookie says.
COOKIE_SCHEMES = frozenset({"https"})

# Sites that serve their videos from a domain of their own. A member's cookies
# go to a stream only when it is on the site of the page it was resolved from,
# or on that site's media domain listed here.
COOKIE_STREAM_SITES = {
    "youtube.com": ("googlevideo.com",),
    "twitch.tv": ("ttvnw.net",),
}

# Page hosts whose login lives on a different cookie domain. A member's jar
# is checked against the page they paste; a youtu.be short link is served
# by youtube.com's session, so it is looked up there.
COOKIE_HOST_ALIASES = {
    "youtu.be": "www.youtube.com",
}

# Where the browser extension's source is read from when a member downloads
# a packaged build. The folder lives beside `backend/` in the repository and
# is mounted read-only into the container by docker-compose.
EXTENSION_SOURCE_DIR = os.environ.get("EXTENSION_SOURCE_DIR", os.path.join("..", "extension"))
# A packaged build is served from memory until any source file changes.
EXTENSION_PACKAGE_CACHE_CONTROL = "private, max-age=300"

# Upstream fetching (media proxy) limits
UPSTREAM_MAX_REDIRECTS = 3  # Redirect hops followed, each one re-validated
UPSTREAM_ALLOWED_SCHEMES = ("http", "https")
UPSTREAM_ALLOWED_PORTS = (80, 443, 8080, 8443)

# Admin panel access. Comma-separated list of verified identities allowed to
# call /api/admin. Empty (the default) disables the panel entirely — no
# identity matches — so granting access is always an explicit deployment
# decision rather than a value baked into the repo.
ADMIN_EMAILS = frozenset(
    email.strip().lower()
    for email in os.environ.get("ADMIN_EMAILS", "").split(",")
    if email.strip()
)
# How much detail the cache inspection returns per request.
ADMIN_SEGMENT_LIST_LIMIT = 50   # Newest segment cache entries listed
ADMIN_PROXY_SAMPLE_LIMIT = 20   # Recent proxy transfer samples included

# Cloudflare Access authentication
# Team domain, e.g. "https://example.cloudflareaccess.com", and the
# Access application's AUD tag. Both are required to verify assertions;
# when unset the backend falls back to trusting the identity header and
# logs a warning at startup.
CF_ACCESS_TEAM_DOMAIN = os.environ.get("CF_ACCESS_TEAM_DOMAIN", "")
CF_ACCESS_AUD = os.environ.get("CF_ACCESS_AUD", "")
CF_ACCESS_JWKS_CACHE_SECONDS = 3600  # Refresh signing keys hourly
CF_ACCESS_JWKS_TIMEOUT_SECONDS = 5  # Network timeout fetching signing keys
CF_ACCESS_ALGORITHMS = ("RS256",)  # Algorithms Cloudflare Access signs with

# SponsorBlock (https://sponsor.ajay.app): community-submitted segments to
# skip in YouTube videos. Looked up per video with the privacy-preserving
# hash-prefix endpoint, so the server never tells SponsorBlock which video a
# room is watching. The URL is overridable so tests can point at a stub.
SPONSORBLOCK_API_URL = os.environ.get("SPONSORBLOCK_API_URL", "https://sponsor.ajay.app")
SPONSORBLOCK_HASH_PREFIX_LENGTH = 4  # Hex characters of the video id's SHA-256 sent upstream
SPONSORBLOCK_TIMEOUT_SECONDS = 8.0
SPONSORBLOCK_USER_AGENT = "watch-together (https://github.com/rennerdo30/watch-together)"
# Segments change rarely once a video has been up for a while; an hour keeps
# a room that replays or re-resolves a video from re-fetching each time.
SPONSORBLOCK_CACHE_TTL_SECONDS = 3600
SPONSORBLOCK_CACHE_MAX_ENTRIES = 500
# Every category SponsorBlock defines for skippable segments, in the order
# the settings UI lists them. Chapters and highlights are not segments to skip.
SPONSORBLOCK_CATEGORIES = (
    "sponsor",
    "selfpromo",
    "interaction",
    "intro",
    "outro",
    "preview",
    "filler",
    "music_offtopic",
    "exclusive_access",
)
# What a new room skips: paid promotion and the like/subscribe reminders.
# Intros, outros and filler are a matter of taste and stay opt-in.
SPONSORBLOCK_DEFAULT_CATEGORIES = ("sponsor", "selfpromo", "interaction")
# The one point a video's viewers marked as where the good part starts
# ("Highlight" in SponsorBlock). It is a place to jump to on request, never
# something the room skips, so it is not one of the categories above.
SPONSORBLOCK_HIGHLIGHT_CATEGORY = "poi_highlight"
SPONSORBLOCK_DEFAULT_ENABLED = True
# A jump shorter than this is not worth interrupting playback for.
SPONSORBLOCK_MIN_SEGMENT_SECONDS = 1.0
# Segments that overlap or nearly touch are skipped in one jump, and a skip
# that lands within this distance of a segment's end is considered past it.
SPONSORBLOCK_SKIP_TOLERANCE_SECONDS = 0.5

# Browser identity presented to sites by yt-dlp and by requests made on a
# member's behalf with their cookies. One value, so a session looks like one
# browser throughout.
DEFAULT_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

# YouTube watch history (opt-in per user, needs that user's cookies). The
# room's position is reported the way YouTube's own player does it: one
# playback ping when the video starts and a watch-time ping every so often,
# carrying the range watched since the last one and the current position.
YOUTUBE_HISTORY_PING_INTERVAL_SECONDS = 30.0
YOUTUBE_HISTORY_TIMEOUT_SECONDS = 10.0
# A watched range shorter than this is noise (a seek landing, a stutter) and
# is not reported.
YOUTUBE_HISTORY_MIN_RANGE_SECONDS = 1.0
# A position that differs from the expected one by more than this was a seek.
YOUTUBE_HISTORY_SEEK_THRESHOLD_SECONDS = 2.0
YOUTUBE_HISTORY_CPN_LENGTH = 16  # Client playback nonce, as the web player generates it
# Tracking URLs captured during a resolve or an earlier session are valid for
# hours (same window as signed stream URLs). Reusing them avoids spawning a
# second yt-dlp extraction on video start or every background-tab reconnect.
YOUTUBE_HISTORY_TRACKING_CACHE_TTL_SECONDS = FORMAT_CACHE_TTL_SECONDS
YOUTUBE_HISTORY_TRACKING_CACHE_MAX_ENTRIES = 200

# Per-user preferences and their defaults. Anything not listed here is dropped.
USER_SETTINGS_DEFAULTS = {
    "youtube_history": False,
}

# Proxy metrics configuration
METRICS_SAMPLE_CAPACITY = 500  # Recent proxy transfers kept in the ring buffer
METRICS_SLOW_UPSTREAM_MS = 5000  # Upstream fetches slower than this are counted
METRICS_DEFAULT_SAMPLE_LIMIT = 50  # Samples returned by the metrics endpoint

# Per-viewer playback quality telemetry (services/playback_quality.py).
# Reports arrive on the room socket at most every QUALITY_REPORT_INTERVAL_MS
# (30 s) per viewer, so these bound what a steady room writes and keeps.
PLAYBACK_QUALITY_HISTORY_CAPACITY = 200  # Notable reports kept after a viewer leaves
PLAYBACK_QUALITY_ESTIMATE_CHANGE_RATIO = 0.25  # Bandwidth shift worth a log line
PLAYBACK_QUALITY_DROPPED_CHANGE = 0.02  # Dropped-frame shift worth a log line
PLAYBACK_QUALITY_DROPPED_TROUBLE = 0.05  # Above this, the decoder is the problem
ADMIN_PLAYBACK_HISTORY_LIMIT = 50  # Recent reports the admin overview returns
# Resolve, manifest and player-startup timings kept for the admin panel (per
# kind), and how many of each the overview returns. See services/startup_timing.
STARTUP_TIMING_HISTORY_CAPACITY = 200
ADMIN_STARTUP_TIMING_LIMIT = 50

# Whole-video loudness (services/program_loudness.py): the audio-only
# rendition is read once, in ranged chunks, through ffmpeg's EBU R128 meter,
# so a player can apply one gain for the whole video instead of guessing from
# what it has played so far.
LOUDNESS_FFMPEG_BINARY = "ffmpeg"
LOUDNESS_FETCH_CHUNK_BYTES = 8 * 1024 * 1024  # One upstream request per chunk
LOUDNESS_MAX_BYTES = 256 * 1024 * 1024  # About 4 h of 128 kbit/s audio; longer is not measured
LOUDNESS_TIMEOUT_SECONDS = 180  # One measurement, fetch and decode together
# How long /api/loudness waits for a running measurement before answering
# "pending" (the player asks again). Under nginx's 20 s /api read timeout.
LOUDNESS_RESPONSE_WAIT_SECONDS = 15
LOUDNESS_CONCURRENCY = 2  # Measurements running at once (ffmpeg processes)
LOUDNESS_RESULT_CAPACITY = 2000  # Measured streams remembered
# ebur128 reports -70 LUFS (its absolute gate) for a programme with no
# audible content; a number at or below this is "nothing to measure".
LOUDNESS_SILENT_LUFS = -69.9

# Warnings and errors also go to a rotating file in the data volume, which
# survives deploys (core/persistent_log.py); read with host-status.sh --errors.
PERSISTENT_LOG_FILE = os.environ.get("PERSISTENT_LOG_FILE", "data/logs/warnings.log")
PERSISTENT_LOG_MAX_BYTES = 5 * 1024 * 1024
PERSISTENT_LOG_BACKUPS = 3
# A room seek this soon after the member's socket opened is logged as a
# warning: a player starting up publishing its start position as a seek
# (a refresh moving the room) looks exactly like this.
SEEK_SOON_AFTER_JOIN_SECONDS = 15

# --- YouTube VPN / Proxy Exit Routing & Per-User BYO Egress -----------------
# Server-side exits provide regional alternatives to direct YouTube playback.
YOUTUBE_VPN_ENABLED = _env_flag("YOUTUBE_VPN_ENABLED", False)
# Optional JSON array of exit objects (authenticated proxies and/or WireGuard
# sidecars/configs). Overrides the default DE/JP sidecar pool when set.
YOUTUBE_EXITS_JSON = os.environ.get("YOUTUBE_EXITS", "").strip()
# Optional path to a JSON file containing the exit array (keeps credentials
# out of container environment inspection).
YOUTUBE_EXITS_FILE = os.environ.get("YOUTUBE_EXITS_FILE", "").strip()
# Disable direct YouTube playback when explicitly set.
YOUTUBE_REQUIRE_EXIT = _env_flag("YOUTUBE_REQUIRE_EXIT", False)
# Optional shared SOCKS5 auth credentials for the built-in wg-exit-de / wg-exit-jp
# sidecars when auto-wired via YOUTUBE_VPN_ENABLED=true.
WG_EXIT_PROXY_USER = os.environ.get("WG_EXIT_PROXY_USER", "").strip()
WG_EXIT_PROXY_PASS = os.environ.get("WG_EXIT_PROXY_PASS", "").strip()
WG_EXIT_DE_HOST = os.environ.get("WG_EXIT_DE_HOST", "wg-exit-de").strip()
WG_EXIT_DE_PORT = int(os.environ.get("WG_EXIT_DE_PORT", "1080"))
WG_EXIT_JP_HOST = os.environ.get("WG_EXIT_JP_HOST", "wg-exit-jp").strip()
WG_EXIT_JP_PORT = int(os.environ.get("WG_EXIT_JP_PORT", "1080"))
# Brief cooldown after a server exit hits a transport/proxy error so other
# healthy exits are tried first while the unhealthy one is still retried last.
YOUTUBE_EXIT_FAILURE_COOLDOWN_SECONDS = 60.0

# GeoIP lookup for mapping a submitting user's IP to the closest configured
# exit when Cloudflare's CF-IPCountry header is absent.
GEOIP_LOOKUP_URL = os.environ.get("GEOIP_LOOKUP_URL", "https://api.country.is/{ip}").strip()
GEOIP_TIMEOUT_SECONDS = 2.0
GEOIP_CACHE_TTL_SECONDS = 24 * 3600
GEOIP_CACHE_MAX_ENTRIES = 4096

# Per-user Bring-Your-Own Proxy & WireGuard configuration.
USER_EGRESS_SECRET = os.environ.get("USER_EGRESS_SECRET", "").strip()
USER_EGRESS_KEY_FILE = os.environ.get("USER_EGRESS_KEY_FILE", os.path.join("data", ".egress.key"))
USER_EGRESS_PROXY_MAX_LENGTH = 1024
USER_WG_MAX_BYTES = 16 * 1024  # 16 KB cap for uploaded WireGuard .conf files
USER_WG_MAX_ACTIVE_TUNNELS = 16
USER_WG_IDLE_TTL_SECONDS = 15 * 60
USER_WG_STARTUP_TIMEOUT_SECONDS = 5.0
WIREPROXY_BINARY = os.environ.get("WIREPROXY_BINARY", "wireproxy")
# Bind 127.0.0.1 locally; in Docker Compose set USER_WG_BIND_HOST=0.0.0.0 and
# USER_WG_ADVERTISE_HOST=backend so bgutil-provider can mint PO tokens via the
# same authenticated per-user tunnel over the private watch_net bridge.
USER_WG_BIND_HOST = os.environ.get("USER_WG_BIND_HOST", "127.0.0.1").strip()
USER_WG_ADVERTISE_HOST = os.environ.get("USER_WG_ADVERTISE_HOST", "127.0.0.1").strip()
YOUTUBE_EGRESS_TEST_URL = os.environ.get(
    "YOUTUBE_EGRESS_TEST_URL", "https://www.youtube.com/generate_204"
).strip()
YOUTUBE_EGRESS_TEST_TIMEOUT_SECONDS = 10.0

# Ensure directories exist
for directory in [CACHE_DIR, "data", YTDLP_CACHE_DIR]:
    if not os.path.exists(directory):
        os.makedirs(directory)
