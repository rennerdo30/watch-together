# Watch Together - Technical Specification

## Overview

Watch Together is a real-time collaborative video synchronization platform enabling multiple users to watch content from YouTube, Twitch, and 1800+ other sites simultaneously. The system prioritizes sub-second synchronization accuracy, robust error recovery, and a premium user experience.

## System Architecture

### High-Level Architecture

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              User Browsers                                   │
│   ┌─────────────┐  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐       │
│   │   User A    │  │   User B    │  │   User C    │  │  Extension  │       │
│   └──────┬──────┘  └──────┬──────┘  └──────┬──────┘  └──────┬──────┘       │
└──────────┼────────────────┼────────────────┼────────────────┼───────────────┘
           │ HTTPS          │ HTTPS          │ HTTPS          │ HTTPS
           └────────────────┴────────────────┴────────────────┘
                                    │
┌───────────────────────────────────▼─────────────────────────────────────────┐
│                    Cloudflare (Optional)                                     │
│   ┌─────────────────┐  ┌─────────────────┐  ┌─────────────────┐            │
│   │  Zero Trust     │  │     Tunnel      │  │    Caching      │            │
│   │  Authentication │  │    Connector    │  │   (Optional)    │            │
│   └─────────────────┘  └─────────────────┘  └─────────────────┘            │
└───────────────────────────────────┬─────────────────────────────────────────┘
                                    │ HTTP
┌───────────────────────────────────▼─────────────────────────────────────────┐
│                         Nginx Reverse Proxy                                  │
│   ┌────────────────┐  ┌────────────────┐  ┌────────────────────────┐       │
│   │  /api/*        │  │     /ws/*      │  │       /*               │       │
│   │  REST + Proxy  │  │   WebSocket    │  │   Static/SSR Pages     │       │
│   └───────┬────────┘  └───────┬────────┘  └───────────┬────────────┘       │
└───────────┼───────────────────┼───────────────────────┼─────────────────────┘
            │                   │                       │
┌───────────▼───────────────────▼───────────┐  ┌───────▼─────────────────────┐
│              FastAPI Backend               │  │    Static Vite/React SPA    │
│  ┌─────────────────────────────────────┐  │  │  ┌───────────────────────┐  │
│  │          connection_manager.py       │  │  │  │     App Router        │  │
│  │  • WebSocket room management         │  │  │  │  • SSR pages          │  │
│  │  • Real-time sync state              │  │  │  │  • Client components  │  │
│  │  • Heartbeat broadcasting            │  │  │  └───────────────────────┘  │
│  └─────────────────────────────────────┘  │  │  ┌───────────────────────┐  │
│  ┌─────────────────────────────────────┐  │  │  │    Custom Player      │  │
│  │            main.py                   │  │  │  │  • useDashSync        │  │
│  │  • REST API endpoints                │  │  │  │  • useHlsPlayer       │  │
│  │  • Video proxy (HLS/DASH)            │  │  │  │  • useAudioNorm       │  │
│  │  • Cookie management                 │  │  │  └───────────────────────┘  │
│  └─────────────────────────────────────┘  │  │  ┌───────────────────────┐  │
│  ┌─────────────────────────────────────┐  │  │  │     useRoomSync       │  │
│  │          services/resolver.py        │  │  │  │  • WebSocket client   │  │
│  │  • yt-dlp integration                │  │  │  │  • State management   │  │
│  │  • Format selection                  │  │  │  └───────────────────────┘  │
│  │  • Cookie fallback chain             │  │  └─────────────────────────────┘
│  └─────────────────────────────────────┘  │
└───────────────────────────────────────────┘
```

### Container Architecture

```yaml
services:
  frontend:     # Static Vite 8 + React 19 SPA on Nginx (internal port 3000, not exposed)
  backend:      # FastAPI + yt-dlp (internal port 8000, not exposed)
    volumes:
      - ./data:/app/data
  bgutil:       # PO token provider (internal port 4416, not exposed)
  proxy:        # Nginx reverse proxy (port 80, only externally exposed port)
    ports: ["80:80"]
  tunnel:       # Cloudflare Tunnel (optional)
```

All container images are pinned to specific versions. Resource limits (memory + CPU) are configured for each service. Only the nginx proxy port is exposed to the host network.

## Core Components

### 1. Video Resolution Engine

The backend uses yt-dlp with a multi-pass cookie strategy to maximize video access.

```
┌─────────────────────────────────────────────────────────────────┐
│                    Resolution Flow                               │
├─────────────────────────────────────────────────────────────────┤
│  1. Check format cache (2-hour TTL)                             │
│     ├── HIT: Return cached manifest URLs                        │
│     └── MISS: Continue to resolution                            │
│                                                                  │
│  2. Whose cookies (memory-only, from the extension):            │
│     ├── a) Requester's, if they cover the site                  │
│     ├── b) A connected room member's — allowlisted sites,       │
│     │      single-video pages only (YouTube, Twitch, Kick)      │
│     └── c) None                                                 │
│                                                                  │
│  3. yt-dlp extraction:                                          │
│     ├── Format: bestvideo*+bestaudio/best                       │
│     ├── PO Token: bgutil-ytdlp-pot-provider                     │
│     └── JS Runtime: Node.js for challenges                      │
│                                                                  │
│  4. Stream type detection:                                       │
│     ├── DASH: Separate video + audio URLs                       │
│     ├── HLS: Single manifest URL                                │
│     └── Direct: Progressive download URL                        │
└─────────────────────────────────────────────────────────────────┘
```

### 2. Synchronization Engine

Real-time sync uses WebSockets with intelligent drift correction.

```
┌─────────────────────────────────────────────────────────────────┐
│                    Sync Protocol                                 │
├─────────────────────────────────────────────────────────────────┤
│  Server → Client (every 5 seconds):                             │
│  {                                                               │
│    "type": "heartbeat",                                         │
│    "timestamp": 125.43,        // Authoritative position        │
│    "is_playing": true,                                          │
│    "server_time": 1704567890   // For latency calculation       │
│  }                                                               │
│                                                                  │
│  Client drift correction:                                        │
│  ┌─────────────────────────────────────────────────────────────┐│
│  │ drift = compensated room position - local position           ││
│  │                                                              ││
│  │ While playing with future data and no seek settling:         ││
│  │   > 3.0s behind → 1.10x                                     ││
│  │   > 0.5s behind → 1.05x                                     ││
│  │   > 0.5s ahead  → 0.95x                                     ││
│  │ Otherwise, play at 1.0x.                                     ││
│  └─────────────────────────────────────────────────────────────┘│
│                                                                  │
│  Client → Server (on user action):                              │
│  {                                                               │
│    "type": "seek_request" | "play" | "pause",                   │
│    "timestamp": 90.0                                            │
│  }                                                               │
└─────────────────────────────────────────────────────────────────┘
```

Room seeks move the playhead immediately. When a viewer commits a seek, the
controls send `seek_request` and the server broadcasts `seek` to the other
viewers. Engine recovery and source reloads can move the local playhead
without sending a room seek.

### 3. DASH A/V Synchronization

For separate video/audio streams, the `useDashSync` hook maintains sync.

```
┌─────────────────────────────────────────────────────────────────┐
│                    DASH Sync Loop (4Hz)                         │
├─────────────────────────────────────────────────────────────────┤
│  1. Buffer monitoring:                                          │
│     ├── videoBuffer = video.buffered.end - video.currentTime   │
│     ├── audioBuffer = audio.buffered.end - audio.currentTime   │
│     └── if min(buffer) < 0.8s → Pause audio preemptively       │
│                                                                  │
│  2. A/V drift calculation:                                      │
│     drift = audio.currentTime - video.currentTime               │
│                                                                  │
│  3. Correction:                                                  │
│     ├── |drift| > 2.0s → Emergency sync (bypass cooldown)      │
│     ├── |drift| > 0.8s → Heavy sync (pause, seek, resume)      │
│     ├── |drift| > 0.2s → Rate adjustment (0.97x or 1.03x)      │
│     └── |drift| < 0.2s → Normal (1.0x)                         │
│                                                                  │
│  4. Recovery:                                                    │
│     ├── Buffer recovered (>1.5s) → Resume audio                 │
│     ├── Audio stopped unexpectedly → Restart audio              │
│     └── Tab visibility change → Re-sync on return               │
└─────────────────────────────────────────────────────────────────┘
```

### 4. Proxy & Caching

The video proxy handles CORS bypass and implements multi-tier caching.

```
┌─────────────────────────────────────────────────────────────────┐
│                    Proxy Architecture                            │
├─────────────────────────────────────────────────────────────────┤
│  Request: /api/proxy?url=<encoded_url>                          │
│                                                                  │
│  1. Manifest handling:                                          │
│     ├── Detect .m3u8/.mpd by extension or content-type         │
│     ├── Rewrite all URLs to /api/proxy?url=...                 │
│     └── Return with appropriate MIME type                       │
│                                                                  │
│  2. Segment caching (3-tier):                                   │
│     ┌───────────────────────────────────────────────────────┐  │
│     │ L1: Memory Cache (LRU)                                │  │
│     │     • Segments < 25MB                                 │  │
│     │     • Audio: 500 entries, Video: 200 entries          │  │
│     │     • Adaptive TTL based on access frequency          │  │
│     ├───────────────────────────────────────────────────────┤  │
│     │ L2: Disk Bucket Cache                                 │  │
│     │     • 10MB buckets for position-aware caching         │  │
│     │     • Enables efficient seeking                       │  │
│     │     • Max 50GB total size                             │  │
│     ├───────────────────────────────────────────────────────┤  │
│     │ L3: Upstream (YouTube/Twitch CDN)                     │  │
│     │     • Passthrough with Range header support           │  │
│     │     • Streaming response (no buffering)               │  │
│     └───────────────────────────────────────────────────────┘  │
│                                                                  │
│  3. Response headers:                                           │
│     ├── Access-Control-Allow-Origin: (configured via env)       │
│     ├── Accept-Ranges: bytes                                    │
│     ├── Content-Range: bytes x-y/total                          │
│     └── Connection: close (HTTP/2 compatibility)                │
└─────────────────────────────────────────────────────────────────┘
```

## Technical Stack

### Frontend

| Component | Technology | Purpose |
|-----------|------------|---------|
| Framework | Vite 8 + React Router 8 | Static SPA served by Nginx |
| UI Library | React 19 | Components, hooks |
| Styling | TailwindCSS 4 | Utility-first CSS |
| Player | hls.js | HLS streaming |
| DnD | @dnd-kit | Drag-and-drop queue |
| Icons | Lucide React | Icon set |

### Backend

| Component | Technology | Purpose |
|-----------|------------|---------|
| Framework | FastAPI | Async REST API |
| Python | 3.11+ | Runtime |
| Video | yt-dlp | Video resolution |
| PO Token | bgutil-ytdlp-pot-provider | YouTube auth |
| Database | aiosqlite | Async SQLite |
| HTTP | httpx | Async HTTP client |
| WebSocket | websockets | Real-time communication |

### Infrastructure

| Component | Technology | Purpose |
|-----------|------------|---------|
| Container | Docker Compose | Orchestration |
| Proxy | Nginx | Reverse proxy, routing |
| Tunnel | Cloudflare | Secure external access |
| Auth | Cloudflare Zero Trust | User authentication |

## Data Models

### Room State

```typescript
interface Room {
  id: string;
  members: {
    [email: string]: {
      name: string;
      is_guest: boolean;
      joined_at: string;
    }
  };
  queue: QueueItem[];
  current_video: VideoState | null;
  is_playing: boolean;
  timestamp: number;
  last_active: string;
}

interface QueueItem {
  id: string;
  url: string;
  title: string;
  thumbnail: string;
  duration: number;
  added_by: string;
  added_at: string;
}

interface VideoState {
  url: string;
  title: string;
  thumbnail: string;
  stream_type: 'hls' | 'dash' | 'direct';
  video_url?: string;   // DASH only
  audio_url?: string;   // DASH only
  qualities: QualityOption[];
}
```

### WebSocket Messages

```typescript
// Client → Server
type ClientMessage =
  | { type: 'play'; timestamp: number }
  | { type: 'pause'; timestamp: number }
  | { type: 'seek_request'; timestamp: number }
  | { type: 'queue_add'; url: string }
  | { type: 'queue_remove'; item_id: string }
  | { type: 'queue_reorder'; queue: string[] }
  | { type: 'queue_play'; item_id: string }
  | { type: 'pong' };

// Server → Client
type ServerMessage =
  | { type: 'room_state'; room: Room }
  | { type: 'heartbeat'; timestamp: number; is_playing: boolean }
  | { type: 'play'; timestamp: number; by: string }
  | { type: 'pause'; timestamp: number; by: string }
  | { type: 'seek'; timestamp: number; by: string }
  | { type: 'set_video'; video: VideoState }
  | { type: 'queue_update'; queue: QueueItem[] }
  | { type: 'member_joined' | 'member_left'; email: string }
  | { type: 'ping' }
  | { type: 'error'; message: string };
```

## API Endpoints

### REST API

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/resolve` | POST | Resolve video URL to streams |
| `/api/proxy` | GET | Proxy video segments |
| `/api/rooms` | GET | List active rooms |
| `/api/rooms/{id}` | GET | Get room details |
| `/api/cookies` | GET | Whether the server holds the user's cookies, and until when |
| `/api/cookies` | DELETE | Drop the user's cookies from memory now |
| `/api/extension/sync` | POST | Extension delivers cookies (bearer token) |
| `/api/extension/download/{browser}` | GET | Packaged extension build (chrome, firefox) |
| `/api/user/egress` | GET / PUT / DELETE | Inspect, update, or clear personal YouTube proxy / WireGuard config (secrets encrypted, never returned) |
| `/api/user/egress/test` | POST | Test connectivity through the user's configured personal proxy or WireGuard tunnel |

### WebSocket

| Endpoint | Description |
|----------|-------------|
| `/ws/{room_id}` | Room synchronization |
| `/ws/share/{room_id}?role=publisher` | The sharer's encoded screen, as binary chunks. Accepted only from the room's current sharer: the verified identity *and* the connection id from the sync payload |
| `/ws/share/{room_id}?role=viewer` | One viewer's copy of that stream: the format, the retained initialisation segment, then the stream from the next cluster. Viewers may not send media |

## Security Considerations

1. **SSRF Protection**: `validate_proxy_url()` blocks access to private/reserved/loopback IPs via `ipaddress` module + DNS resolution
2. **CORS**: Configurable via `ALLOWED_ORIGINS` env var. Credentials disabled when wildcard origin is used
3. **Authentication**: Cloudflare Zero Trust header (`cf-access-authenticated-user-email`) in production; `?user=` query param only when `DEVELOPMENT_MODE=true`
4. **Cookies**: Never persisted. Delivered only by the extension (1MB limit, strict Netscape validation), held in process memory until 30 minutes after the last sync or until the member disconnects the extension, written for yt-dlp to a private RAM-backed scratch file for one extraction. Lent to a room only while the owner is connected or for 30 minutes after they leave it, only by a member actually signed in to the site, only for single-video pages of YouTube, Twitch and Kick
5. **Room Access**: All users can join any room (authentication handled by Cloudflare)
6. **Connection Limits**: `MAX_CONNECTIONS_PER_ROOM` (50) and `MAX_CONNECTIONS_PER_USER` (10) prevent resource exhaustion
7. **Room ID Sanitization**: IDs restricted to alphanumeric + hyphen/underscore via regex
8. **Non-root Containers**: All services run as non-root users
9. **Container Hardening**: Pinned image versions, memory/CPU resource limits, internal ports not exposed to host
10. **Security Headers**: Nginx sets CSP, HSTS, Permissions-Policy, X-Content-Type-Options, X-Frame-Options
11. **Extension Security**: Host permissions scoped to specific video CDN domains; tokens stored in `chrome.storage.local` (not synced across devices)
12. **WebSocket Security**: Room state initialization protected by `_state_lock` for atomic creation + role assignment

## Performance Optimizations

1. **Format Caching**: 2-hour TTL prevents redundant yt-dlp calls
2. **Segment Caching**: Multi-tier cache with adaptive TTL
3. **Prefetching**: Next segments prefetched based on playback position
4. **Connection Pooling**: Reused HTTP connections for upstream requests
5. **Streaming Response**: No buffering for video proxy

## Roadmap

### Completed
- [x] Universal video resolution (yt-dlp, with boot-time + hourly idle-safe PyPI auto-updates)
- [x] Real-time WebSocket sync
- [x] DASH A/V synchronization
- [x] HLS playback with hls.js
- [x] Quality selection (up to 4K)
- [x] Cookie authentication
- [x] Browser extension for cookie sync
- [x] Audio normalization
- [x] Mono audio downmix
- [x] Drag-and-drop queue
- [x] Room persistence
- [x] Geo-aware YouTube VPN / authenticated proxy exit pool with automatic geo-block fallback
- [x] Per-user Bring-Your-Own proxy & WireGuard configuration (encrypted at rest, SSRF-validated, isolated userspace tunnels)

