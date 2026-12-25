# Watch Together — Agent Rules

Watch Together is a real-time collaborative video synchronization platform (YouTube, Twitch, and 1800+ sites) using WebSockets with sub-second accuracy.

## Project Policies

### Every fix ships with a regression test
**A bug is not fixed until a test would catch it coming back.** Add the test in the same change and confirm it fails against the old behaviour before relying on it — no exceptions for one-line fixes.
- Unit test for pure functions (cache key, parser); endpoint test for request handling (status codes, headers); source assertion for footguns (pinned player client, invalid yt-dlp option, missing `mkdir`); Playwright test for browser-only issues (layout overlap, MSE playback).
- Prefer a local stub origin over a live service when asserting exact bytes or headers.

### Latest only, no legacy paths
**Never add or keep a backwards-compatibility path.** No fallback code paths, no old/new feature flags, no deprecated helpers. When replacing something, delete the old version, its flag, config key, docs, and tests in the same change. Dead exported code is a bug. Use latest stable dependencies; if pinning older, explain why in the commit message.

## Tech Stack & Structure

- **Backend (Python 3.11+):** FastAPI, Uvicorn, WebSockets, yt-dlp + `bgutil-ytdlp-pot-provider` (requires Deno runtime for JS challenges), SQLite (`aiosqlite`), in-memory LRU + disk segment cache.
- **Frontend (TypeScript/React):** Vite 8 + React Router 8 (static SPA served by Nginx), React 19, TailwindCSS 4 (no CSS modules), Shaka Player (MSE DASH) + `hls.js` (HLS), strict TypeScript + ESLint.
- **Infrastructure:** K3s / Docker Compose, Nginx reverse proxy + static SPA, Cloudflare Tunnel, Cloudflare DNS-over-HTTPS for every container (`adguard/dnsproxy` sidecar).

Key paths:
- `backend/main.py` — FastAPI app, REST endpoints, proxy logic
- `backend/connection_manager.py` — WebSocket room state & sync handlers
- `backend/api/routes/`, `backend/core/` — REST routes, config, Access JWT, rate limiting
- `backend/services/`:
  - `resolver.py` (yt-dlp extraction/format selection), `upstream.py` (SSRF-safe fetch, IP pinning, redirect validation), `egress.py` + `wireguard.py` (direct-first YouTube playback with regional/BYO WireGuard exit pool)
  - `user_cookies.py` (memory-only cookie store: extension sync, TTL, room lending, scratch file), `stream_owner.py` (stream URL -> member cookie binding), `extension_package.py` (packages `extension/` for download)
  - `manifest.py` (DASH manifest generation), `mp4_index.py` (fMP4 box/`sidx` scanning), `cache.py`, `prefetcher.py` (exact-subsegment read-ahead + HLS prefetch), `prewarm.py` (`/api/prewarm`, skips, next entry), `inflight.py` (deduplicate concurrent span fetches), `startup_timing.py`, `metrics.py`
  - `share_relay.py` + `webm.py` (server-relayed screen sharing + WebM cluster detection)
  - `program_loudness.py` (whole-video EBU R128 loudness via ffmpeg), `sponsorblock.py`, `database.py`, `user_settings.py`, `watch_history.py`
- `frontend/app/room/[id]/page.tsx` — Room UI & client-side sync logic
- `frontend/components/` — `custom-player.tsx`, `player-controls.tsx`, `sortable-queue-item.tsx`, `player/hooks/` (`useShakaPlayer`, `useHlsPlayer`, `useAudioNormalization`)
- `frontend/lib/` — `api.ts`, `abr.ts` (latency-aware bandwidth, surface cap, opening-rung plan), `prewarm.ts`, `jump-cache.ts`, `playback-attention.ts`, `playback-timing.ts`, `hooks/`

## Architecture & Invariants

### Synchronization
Server sends authoritative timestamp heartbeat every 5s; clients measure RTT via ping/pong. Once the player has future data, heartbeats correct on-demand playback drift with a rate between 0.95x and 1.10x. Intentional room seeks move the playhead immediately; local media recovery never publishes a room seek. Room state persists 5 min after last user leaves; room IDs are alphanumeric + `-`/`_` only.

### Video Resolution & Queueing
1. Client requests `/api/resolve?url=...&room=<id>`.
2. `services/user_cookies.choose_cookie_source` picks cookies: requester's if signed in (`SIGN_IN_COOKIES`; visitor jars don't count); else for single-video pages on allowlisted sites (`COOKIE_SHARE_EXTRACTORS`: YouTube, Twitch, Kick) a signed-in room member currently connected or departed within `COOKIE_LEND_GRACE_SECONDS` (30 min); else none. Never lend for feeds, playlists, or channels.
3. Response records `resolved_by`; subsequent manifest probes and `/api/proxy` segment fetches carry that member's cookies, on the site of the resolved page only. Manifests rewrite segment URLs through `/api/proxy` (avoids CORS).
4. Concurrent resolves deduplicate per `(URL, cookie owner)`. Queueing (`queue_add {url}`) inserts a `pending: true` placeholder immediately and resolves server-side off the sender's socket loop (`resolve_failed` on error); queue advance uses the same path.

### Warming (Paste to Playing)
Every warm fetches **exact subsegment spans** from the rendition's `sidx` (`SegmentTable` in `services/mp4_index.py`), cached under the exact byte-range key the proxy looks up (guessed/block-aligned spans miss). Read-ahead, skips, next queue entry, and `/api/prewarm` warm ahead; manifest probe bytes serve init/index requests; `services/inflight.py` coalesces concurrent fetches. SponsorBlock skips emit `skip_upcoming` so players pre-fetch destination spans (`/api/segment-spans`) into `lib/jump-cache.ts`. Check timings with `./deploy/host-status.sh --startup`.

### Playback (Single Element Only)
`/api/dash-manifest` builds a DASH manifest from fMP4 box headers; Shaka plays it via MSE on **one** `<video>` element. HLS uses `hls.js` on one element. No two-element (`<video>`+`<audio>`) fallback exists.

### Screen Sharing (Server-Relayed Only)
Sharer encodes via `MediaRecorder` to `/ws/share/{room}`; `services/share_relay.py` fans out to viewers decoded via MSE (no P2P path; tunnel is HTTP/WS only). Retained init segment + starting/restarting viewers strictly on WebM **cluster** boundaries (`services/webm.py`) are mandatory; repeated bounded-queue overflow closes the viewer with a message.

### Security, Ops & Caching
- Production triage: run `./deploy/host-status.sh --errors` first (client errors, failed proxy requests, refusals, backend warnings in `data/logs/warnings.log`, disk floor).
- Identity comes from verified `Cf-Access-Jwt-Assertion` (`CF_ACCESS_TEAM_DOMAIN` + `CF_ACCESS_AUD`); plain email header is trusted only when Access is unconfigured.
- All upstream fetches go through `services/upstream.py` (host validation, IP pinning, per-redirect re-validation).
- **Cookies are attached in one place only**: `open_upstream_stream(..., identity=)` builds the header per redirect hop, and `stream_owner.fetcher_for(url)` decides whose (never the requester's; unknown URLs are anonymous). Never put a `Cookie` header in `headers`, never fall back to the caller's identity, and create cookie-carrying clients with `services/http_client.private_client`. `tests/test_cookie_leaks.py` guards this.
- `nginx/nginx.conf` and the ConfigMap in `k3s-infra` must both keep `/api/extension/sync` bodies in memory (`client_body_buffer_size` >= `client_max_body_size`).
- **Cookies are never persisted** (nothing under `data/` ever holds one). They arrive via extension sync, live in memory (`COOKIE_MEMORY_TTL_SECONDS`), use a one-shot scratch file in `/dev/shm` deleted immediately after extraction, and are never returned to a browser. Cookie-fetched responses are cached keyed by user identity.
- **Single worker only:** startup refuses `WEB_CONCURRENCY > 1` (room state, caches, rate limiter are in-process).
- Cache: 30-min manifest LRU, 2-hour format LRU, position-aware 10MB DASH segment buckets. Extension downloads at `/api/extension/download/{browser}` package read-only `extension/`.

## Commands, Style & Verification

- Backend Python: async/await for all I/O, full type hints, Pydantic models, appropriate HTTP errors.
- Frontend TypeScript: strict TS, React hooks, TailwindCSS 4, ESLint clean.
- Conventional commits (`fix:`, `feat:`, `refactor:`, `docs:`). Only commit compiling, verified work; never commit debug logs or review/analysis notes.

```bash
# Dev servers
cd backend && uvicorn main:app --reload --port 8000
cd frontend && npm run dev
docker compose up -d --build

# Verification & tests (backend tests use temp data dir & clear memory cookies)
cd backend && python -m py_compile main.py connection_manager.py services/*.py
cd backend && pytest
cd frontend && npm run build && npm run lint
cd frontend && npm run test:e2e
```

## Documentation
`SPECIFICATION.md`, `CONTRIBUTING.md`, `DEPLOYMENT.md`, `CHANGELOG.md`, `ISSUES.md`.
