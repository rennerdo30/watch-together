# CLAUDE.md - Watch Together Project Context

## Project Overview

Watch Together is a real-time collaborative video synchronization platform that enables multiple users to watch YouTube, Twitch, and 1800+ other sites simultaneously. It uses WebSocket-based synchronization with sub-second accuracy.

## Project Policy: every fix ships with a regression test

**A bug is not fixed until a test would catch it coming back.** For each
defect, add the test in the same change, and make sure it fails against the
old behaviour before you rely on it. No exceptions for "obvious" one-line
fixes — several of the worst outages here were one-liners.

Reach for the level that actually pins the defect:
- a unit test when the fault is in a pure function (a cache key, a parser)
- an endpoint test when it is in request handling (status codes, headers)
- a source assertion when the fault is a footgun that must not return
  (a pinned player client, a non-existent yt-dlp option, a missing mkdir)
- a Playwright test when it is only visible in a browser (overlapping UI,
  MSE playback)

Prefer a local stub origin over a live service when the assertion is about
exact bytes or headers: a CDN can compress or rewrite a response and make a
wrong test pass.

## Project Policy: latest only, no legacy paths

**Never add or keep a backwards-compatibility path in this project.** There is
no legacy support to maintain: no second code path "kept as a fallback", no
feature flag selecting between an old and a new implementation, no deprecated
helper left in place for callers that no longer exist.

When something is replaced, the old version is **deleted in the same change** —
along with its flag, its config key, its docs, and its tests. Dead code that is
exported but never imported is a bug, not history.

Dependencies follow the same rule: always the latest stable version. If the
latest genuinely does not work, pin the older one and record why in the commit
message.

## Tech Stack

### Backend (Python 3.11+)
- **Framework:** FastAPI with Uvicorn
- **Real-time:** WebSockets for room synchronization
- **Video Resolution:** yt-dlp with bgutil-ytdlp-pot-provider for PO tokens
- **Database:** SQLite via aiosqlite
- **Caching:** In-memory LRU cache + disk caching for segments

### Frontend (TypeScript/React)
- **Framework:** Next.js 16 with App Router
- **React:** 19.x
- **Styling:** TailwindCSS 4
- **Video:** hls.js for HLS/DASH streaming
- **State:** Custom hooks with WebSocket sync

### Infrastructure
- Docker Compose orchestration
- Nginx reverse proxy
- Cloudflare Tunnel for external access
- Cloudflare DNS-over-HTTPS for every container (an `adguard/dnsproxy` sidecar)

## Project Structure

```
backend/
├── main.py                    # FastAPI app, core endpoints, proxy
├── connection_manager.py      # WebSocket room management
├── services/
│   ├── resolver.py           # yt-dlp video resolution
│   ├── database.py           # SQLite persistence
│   ├── cache.py              # Caching & disk management
│   ├── upstream.py           # SSRF-safe fetching: validation, IP pinning, redirects
│   ├── user_cookies.py       # Memory-only cookie store: extension sync, TTL, lending to a room, yt-dlp scratch file
│   ├── extension_package.py  # Packages the browser extension for download (CI uses the same code)
│   ├── manifest.py           # DASH manifest generation for adaptive streams
│   ├── mp4_index.py          # Fragmented-MP4 box scanning (init/index ranges)
│   ├── metrics.py            # Per-transfer proxy metrics
│   ├── prefetcher.py         # Exact-subsegment read-ahead + HLS segment prefetch
│   ├── prewarm.py            # Warming starts and jumps: skips, the next entry, /api/prewarm
│   ├── inflight.py           # Spans being fetched now: a second request waits instead of refetching
│   ├── startup_timing.py     # Resolve / manifest / player-start timings (log + admin ring)
│   ├── share_relay.py        # Screen sharing: per-room fan-out, retained header, per-viewer queues
│   ├── webm.py               # Where a WebM stream can be picked up from (cluster boundaries)
│   ├── sponsorblock.py       # SponsorBlock lookup + server-side room-wide skipping
│   ├── program_loudness.py   # Whole-video loudness: audio rendition through ffmpeg's EBU R128 meter
│   ├── stream_owner.py       # Stream URL -> member whose cookies fetch it (manifest probes, proxy)
│   ├── user_settings.py      # Per-user preferences (JSON per identity, cached)
│   └── watch_history.py      # Opt-in YouTube history: tracking URLs captured from yt-dlp, pinged per member
├── api/routes/               # REST endpoints
├── core/                     # Config, security, Access JWT, rate limiting
└── tests/                    # pytest suite (200+ tests)

frontend/
├── app/                      # Next.js app router pages
├── components/
│   ├── custom-player.tsx     # Main video player (MSE for DASH, hls.js for HLS)
│   ├── player-controls.tsx   # Playback controls UI
│   ├── sortable-queue-item.tsx # Queue rows (drag to reorder, open original)
│   └── player/hooks/         # useShakaPlayer, useHlsPlayer, useAudioNormalization
└── lib/
    ├── api.ts               # Backend API client
    ├── abr.ts               # Latency-aware bandwidth sampling, surface cap, opening-rung plan
    ├── prewarm.ts           # prewarmPosition: announce a start/jump to /api/prewarm
    ├── playback-attention.ts # Background tabs: autoplay probe, tab title, start notifications
    ├── playback-timing.ts   # One playback_timing report per start
    └── hooks/               # Custom React hooks (useStoredTheme, useLocalStorageState, etc.)
```

## Key Files to Know

| File | Responsibility |
|------|----------------|
| `backend/main.py` | API endpoints, proxy logic, app initialization |
| `backend/connection_manager.py` | All WebSocket/room state logic |
| `backend/services/resolver.py` | yt-dlp integration, format selection |
| `frontend/components/custom-player.tsx` | Video player wrapper |
| `frontend/app/room/[id]/page.tsx` | Room UI and client-side sync logic |

## Development Commands

```bash
# Backend (port 8000)
cd backend && uvicorn main:app --reload --port 8000

# Frontend (port 3000)
cd frontend && npm run dev

# Docker (production)
docker compose up -d --build
```

## Architecture Patterns

### Synchronization Strategy
1. Server sends heartbeat every 5 seconds with authoritative timestamp
2. Clients measure network latency via ping/pong
3. Once the player has future data, heartbeats correct on-demand playback drift with a rate between 0.95x and 1.10x.
4. Intentional room seeks move the playhead immediately. Local media recovery never publishes a room seek.

### Video Resolution Flow
1. Client requests `/api/resolve?url=...&room=<id>`
2. Backend picks whose cookies run the extraction (`services/user_cookies.choose_cookie_source`):
   the requester's if they are signed in there (`SIGN_IN_COOKIES`: a visitor jar does not
   count); otherwise, for a **single-video page of an allowlisted site**
   (`COOKIE_SHARE_EXTRACTORS`: YouTube, Twitch, Kick), the first member connected to that
   room — or, after them, one who left it within `COOKIE_LEND_GRACE_SECONDS` — who is
   signed in there; otherwise nobody. Feeds, playlists and
   channels are never resolved with a lender's session.
3. Returns HLS/DASH manifest URL or direct stream, recording `resolved_by`: every
   later fetch of those URLs (manifest probes, proxied segments) carries **that**
   member's cookies whoever asks — the URLs are bound to the session that fetched them
4. Manifests are rewritten to proxy all segments through `/api/proxy`
5. Concurrent resolves are shared per (URL, whose cookies) — a paste-time
   speculative resolve, the click and the manifest request are one extraction.
   *Queueing* never resolves on the client: `queue_add {url}` puts a placeholder
   (`pending: true`) in the queue at once and the server resolves it behind it
   (`resolve_failed` to the sender on failure). There is one resolve path; a queue
   advance goes through it too, off the sender's socket loop.

### Warming (paste to playing)
Every warm fetches **exact subsegment spans** read from the rendition's `sidx`
(`SegmentTable` in `services/mp4_index.py`), cached under the key the proxy looks up
for a player's request of precisely those bytes — the memory cache only answers a
request one entry fully covers, so a guessed or block-aligned span answers nothing.
Read-ahead follows each request; skips, the next queue entry (on the rungs the room
is playing) and player-announced starts/jumps (`/api/prewarm`) are warmed ahead of
time; the manifest probe's bytes answer every rendition's init/index request. A
request for a span someone is already fetching waits for that fetch
(`services/inflight.py`). A SponsorBlock skip is also announced to the room
(`skip_upcoming`): players fetch its destination spans (`/api/segment-spans`) into
an in-page cache that a Shaka networking plugin answers from (`lib/jump-cache.ts`).
Timings: `./deploy/host-status.sh --startup`.

### Playback
yt-dlp returns adaptive streams as **separate** fragmented-MP4 files with no manifest,
so `/api/dash-manifest` generates a real DASH manifest — byte ranges come from scanning
each file's box headers — and Shaka plays it through **one** `<video>` via MSE, letting
the browser mux A/V against a single clock. HLS sources go through hls.js, also on one
element.

There is no second playback path. The former two-element approach (`<video>` +
`<audio>` with JavaScript drift correction) is deleted: two media elements cannot be
kept frame-accurate, which is a platform property, not a tuning problem.

### Screen sharing
A member's screen is carried **by this server**, not between browsers: the origin
publishes no ports and the tunnel carries HTTP and WebSocket only. The sharer's
browser encodes with `MediaRecorder` and pushes chunks up `/ws/share/{room}`; the
relay (`services/share_relay.py`) copies each chunk to every viewer, which decodes
through Media Source Extensions. It costs about half a second of delay and one copy
of the stream per viewer out of a single worker.

Two things make it work rather than nearly work: the stream's initialisation segment
is retained per room, and a viewer is only ever started at a **cluster**
(`services/webm.py`) — appending from the middle of one fails permanently in
Chromium. The same rule restarts a viewer whose bounded queue overflowed; one that
keeps overflowing is closed with a message rather than silently starved. There is no
peer-to-peer path left.

### Security Model
- Identity comes from the **verified** `Cf-Access-Jwt-Assertion` JWT
  (`CF_ACCESS_TEAM_DOMAIN` + `CF_ACCESS_AUD`). The plain email header is only trusted
  when Access is unconfigured — it is forgeable by anyone reaching the origin directly.
- All upstream fetches go through `services/upstream.py`: every host validated, the
  validated IP pinned for the connection, every redirect hop re-validated.
- Cookies are per user and per request; any response fetched with cookies is cached
  under a key including the user's identity.
- **Cookies are never persisted.** They arrive only through the browser extension's
  sync endpoint, live in process memory (`services/user_cookies.py`), and are dropped
  `COOKIE_MEMORY_TTL_SECONDS` after the last sync, when the member disconnects the
  extension, or when the process ends. yt-dlp gets a scratch file in a private
  directory (RAM-backed `/dev/shm` where available) for one extraction; it is removed
  right after. Nothing ever returns a cookie value to a browser.
- A member's cookies are lent to a room only while that member is connected to it or
  left it less than `COOKIE_LEND_GRACE_SECONDS` (30 min) ago — a background room tab
  loses its socket whenever Chrome discards or freezes it — and only for single-video
  pages of the allowlisted sites.
- **Single worker only.** Room state, caches and the rate limiter are in process memory;
  startup refuses `WEB_CONCURRENCY > 1`.

### Caching Strategy
- **Manifests:** 30-min in-memory LRU cache
- **Formats:** 2-hour in-memory LRU cache
- **Segments:** Position-aware 10MB bucket caching for DASH

## Code Style Guidelines

### Backend (Python)
- Use async/await for all I/O operations
- Type hints on all function signatures
- Pydantic models for request/response validation
- Error handling: return appropriate HTTP status codes

### Frontend (TypeScript)
- Strict TypeScript mode enabled
- React hooks for state management
- TailwindCSS for styling (no CSS modules)
- ESLint enforced

## Common Tasks

### Adding a New API Endpoint
1. Add route in `backend/api/routes/` or `backend/main.py`
2. Define Pydantic models for request/response
3. Register route in FastAPI app
4. Add corresponding API call in `frontend/lib/api.ts`

### Adding a New WebSocket Message Type
1. Define handler in `backend/connection_manager.py`
2. Add message type to switch/case in `handle_message()`
3. Update the room page (`frontend/app/room/[id]/page.tsx`) to send/receive

### Modifying Video Player Behavior
1. Main logic is in `frontend/components/custom-player.tsx`
2. Sync logic lives in the room page (`frontend/app/room/[id]/page.tsx`)
3. UI controls are in `frontend/components/player-controls.tsx`

## Git Commit Policy

**IMPORTANT:** Make git commits proactively when you see fit, following these rules:

1. **Only commit when code compiles and is functional**
   - Frontend: Run `npm run build` in `/frontend` - must pass
   - Backend: Run `python -m py_compile <files>` - must pass

2. **When to commit:**
   - After completing a logical unit of work (bug fix, feature, refactor)
   - After fixing multiple related issues
   - Before starting a different type of task
   - When the codebase is in a stable, working state

3. **Commit message format:**
   - Use conventional commits style (fix:, feat:, refactor:, docs:, etc.)
   - Be concise but descriptive
   - Reference issue numbers if applicable

4. **Verification before committing:**
   ```bash
   # Frontend
   cd frontend && npm run build

   # Backend
   cd backend && python -m py_compile main.py connection_manager.py services/*.py
   ```

5. **Do NOT commit if:**
   - Build fails
   - Syntax errors exist
   - Changes are incomplete/partial
   - The files are review/analysis files (code reviews, reports, etc.)
   - The files are debug files, temporary logs, or investigation notes

## Testing

```bash
# Backend tests (200+; use a temporary data dir, safe to run anytime)
cd backend && pytest

# End-to-end: two-client room sync, plus MSE playback in a real browser.
# Starts both servers itself.
cd frontend && npm run test:e2e

# Frontend type checking and lint
cd frontend && npm run build && npm run lint
```

Tests run against a temporary database and cache directory (see
`backend/tests/conftest.py`), so they neither depend on nor pollute `backend/data/`.
The in-memory cookie store is emptied between tests.

## Important Notes

- Something broken in production? `./deploy/host-status.sh --errors` first: client errors,
  failed proxy requests by user, refusals, backend warnings (kept across deploys in
  `data/logs/warnings.log`) and the disk floor
- Room state persists for 5 minutes after last user leaves
- Cookies are held in memory only, while the extension keeps refreshing them; nothing
  under `data/` ever contains one
- The extension is downloadable from the instance (`/api/extension/download/{browser}`),
  packaged from the `extension/` folder docker-compose mounts read-only
- Room IDs are sanitized to alphanumeric + hyphen/underscore only
- The proxy rewrites manifest URLs to avoid CORS issues
- yt-dlp requires Node.js runtime for JavaScript challenge execution

## Documentation

- `SPECIFICATION.md` - Full technical specification
- `CONTRIBUTING.md` - Development guidelines
- `DEPLOYMENT.md` - Deployment instructions
- `CHANGELOG.md` - Version history
- `ISSUES.md` - Known issues and roadmap
