import json
import math
import os
import time
import asyncio
import logging
import uuid
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)
from fastapi import WebSocket
from core.config import (
    GUEST_IDENTITY, BROWSER_BUSY_OTHER_ROOM, BROWSER_BUSY_LIVE_SHARE, COOKIE_LEND_GRACE_SECONDS,
    ROOM_CLOSE_STALLED, ROOM_SEND_TIMEOUT_SECONDS,
)
from services.database import save_room, get_all_rooms, delete_room
from services.sponsorblock import SETTINGS_KEY as SPONSORBLOCK_KEY, normalize_settings
from services.video_identity import queue_video_identity
from services import playback_quality
from services.share_relay import relay as share_relay


# What a member's browser is sent of each queue entry: what a queue row
# draws, and what the player plans an opening rung from when it preloads or
# warms the entry. The rest of a resolve — signed URLs for every rung and
# audio track, storyboard sheets, chapters — is ~50 KB per entry and only
# ever read from `set_video`, which carries the whole entry. Sending it with
# the queue made every queue change a megabytes-large message per member
# (2.3 MB for 50 entries), and the advance's `queue_update` is what the
# `set_video` behind it waits on.
QUEUE_VIEW_FIELDS = (
    "original_url", "title", "thumbnail", "duration", "is_live", "stream_type",
    "pending", "pinned", "progress", "added_by",
)
LADDER_VIEW_FIELDS = ("height", "width", "vcodec", "tbr")


def queue_view(queue: list) -> List[dict]:
    """The queue as members are sent it; see QUEUE_VIEW_FIELDS."""
    view = []
    for entry in queue:
        row = {key: entry[key] for key in QUEUE_VIEW_FIELDS if key in entry}
        ladder = entry.get("available_qualities")
        if isinstance(ladder, list):
            row["available_qualities"] = [
                {key: rung[key] for key in LADDER_VIEW_FIELDS if key in rung}
                for rung in ladder if isinstance(rung, dict)
            ]
        view.append(row)
    return view


class ConnectionManager:
    ACTIVITY_LOG_LIMIT = 200

    def __init__(self):
        # Map room_id -> List of WebSockets (volatile)
        self.active_connections: Dict[str, List[WebSocket]] = {}
        # Map room_id -> current room state (persistent)
        self.room_states: Dict[str, dict] = {}
        # Lock for thread-safe access to room_states
        self._state_lock = asyncio.Lock()
        # Per-room locks for more granular locking
        self._room_locks: Dict[str, asyncio.Lock] = {}
        # Map room_id -> the member sharing their screen right now.
        #
        # Deliberately not part of `room_states`: that dict is copied to
        # SQLite on every change, and a share cannot outlive the process
        # carrying its media. A restart leaves no media socket, so a
        # remembered share would only describe something that is gone.
        self.live_shares: Dict[str, dict] = {}
        # room_id -> the shared browser session that room has open.
        #
        # There is one neko container for the whole instance, so this holds at
        # most one entry: a second room asking is told which room has it. Kept
        # out of `room_states` for the same reason a share is — it describes a
        # container this process is talking to, and a restart leaves nothing
        # for a remembered session to point at.
        self.browser_sessions: Dict[str, dict] = {}
        # room_id -> {identity: monotonic time their last connection to it closed}.
        # Volatile on purpose, like the cookies it is consulted for.
        self._departed: Dict[str, Dict[str, float]] = {}
        # Closes of stalled connections under way; asyncio itself keeps only a
        # weak reference to a running task.
        self._closing: set[asyncio.Task] = set()

    def cookie_lenders(self, room_id: str) -> List[str]:
        """Who a resolve for this room may borrow cookies from, in the order they are asked.

        Members connected right now come first, in join order. After them
        comes anyone whose last connection to the room closed less than
        COOKIE_LEND_GRACE_SECONDS ago, most recent first: a room left open
        in a background tab loses its socket whenever Chrome discards or
        freezes the tab, while the member is still there and their
        extension still syncing. Guests are never offered.
        """
        lenders: List[str] = []
        for ws in self.active_connections.get(room_id, []):
            email = getattr(ws, "user_email", None)
            if email and email != GUEST_IDENTITY and email not in lenders:
                lenders.append(email)

        self._prune_departed()
        departed = self._departed.get(room_id, {})
        for email in sorted(departed, key=departed.get, reverse=True):
            if email not in lenders:
                lenders.append(email)
        return lenders

    def _prune_departed(self) -> None:
        """Forget departures older than the lending grace period."""
        cutoff = time.monotonic() - COOKIE_LEND_GRACE_SECONDS
        for room_id, departed in list(self._departed.items()):
            for email in [email for email, left_at in departed.items() if left_at < cutoff]:
                del departed[email]
            if not departed:
                del self._departed[room_id]

    @staticmethod
    def record_playback_quality(websocket: WebSocket, report: dict,
                                room_id: str) -> Optional[dict]:
        """Keep what one viewer's player reports about its own picture.

        Auto quality is decided in the browser, from inputs that only exist
        there: the size the video is drawn at, the pixel ratio, the measured
        bandwidth, the frames the decoder dropped. When a viewer says "it is
        always blurry for me", none of that reaches anyone who could look at
        it — and the answer is usually one of those numbers rather than the
        instance.

        The connection carries the latest report, for the live view. The
        durable copies — a log line per change, and a bounded history that
        outlives the connection — are `services/playback_quality.py`'s, so
        the answer survives the viewer hanging up.
        """
        previous = getattr(websocket, "playback_quality", None)
        kept = playback_quality.record(
            room_id,
            getattr(websocket, "user_email", GUEST_IDENTITY),
            report,
            previous,
        )
        if kept is None:
            return None
        websocket.playback_quality = kept
        return kept

    def share_of(self, room_id: str) -> Optional[dict]:
        """What the room is watching live from one of its own members."""
        return self.live_shares.get(room_id)

    def start_share(self, room_id: str, websocket: WebSocket, title: str,
                    quality: str) -> Optional[dict]:
        """Claim the room's share slot, or None when someone else holds it.

        One at a time: the player shows one thing, and a second stream would
        have nowhere to go.
        """
        connection_id = getattr(websocket, "connection_id", None)
        if not connection_id:
            return None
        if self.browser_sessions.get(room_id):
            # The shared browser is on the player. Two sources, one surface.
            return None
        current = self.live_shares.get(room_id)
        if current and current["connection_id"] != connection_id:
            if any(getattr(ws, "connection_id", None) == current["connection_id"]
                   for ws in self.active_connections.get(room_id, [])):
                return None
            # The holder is gone without a goodbye; the slot is free.
        share = {
            "connection_id": connection_id,
            "email": getattr(websocket, "user_email", GUEST_IDENTITY),
            "title": title,
            "quality": quality,
            "started_at": time.time(),
        }
        self.live_shares[room_id] = share
        return share

    def stop_share(self, room_id: str, websocket: WebSocket) -> Optional[dict]:
        """End the share. Its owner may, and so may the room's admin."""
        share = self.live_shares.get(room_id)
        if not share:
            return None
        connection_id = getattr(websocket, "connection_id", None)
        email = getattr(websocket, "user_email", None)
        is_owner = share["connection_id"] == connection_id
        is_admin = self.room_states.get(room_id, {}).get("roles", {}).get(email) == "admin"
        if not (is_owner or is_admin):
            return None
        return self.live_shares.pop(room_id, None)

    # --- the shared browser ------------------------------------------------
    #
    # The room's player shows one thing. A screen share and the shared browser
    # both want to be that thing, so each refuses while the other holds the
    # slot — and the browser additionally refuses while another room has it,
    # because there is one container behind every room.

    def browser_of(self, room_id: str) -> Optional[dict]:
        """The shared browser session this room has open, if any."""
        return self.browser_sessions.get(room_id)

    def browser_holder(self) -> Optional[str]:
        """The room currently holding the instance's one browser, if any."""
        for room_id in self.browser_sessions:
            return room_id
        return None

    def open_browser(self, room_id: str, websocket: WebSocket,
                     title: str) -> Tuple[Optional[dict], Optional[str]]:
        """Claim the browser for this room, or say why that is not possible.

        Returns the session, or a `(None, reason)`-shaped refusal expressed as
        a plain string code so the caller can word it for whoever asked.
        """
        holder = self.browser_holder()
        if holder is not None and holder != room_id:
            return None, BROWSER_BUSY_OTHER_ROOM
        if self.live_shares.get(room_id):
            return None, BROWSER_BUSY_LIVE_SHARE

        existing = self.browser_sessions.get(room_id)
        if existing:
            # Already open: opening again is how a member who joined late
            # gets it onto their own player, and must not disturb the room.
            return existing, None

        session = {
            "room_id": room_id,
            "opened_by": getattr(websocket, "user_email", GUEST_IDENTITY),
            "title": title,
            "opened_at": time.time(),
        }
        self.browser_sessions[room_id] = session
        return session, None

    def close_browser(self, room_id: str, websocket: WebSocket) -> Optional[dict]:
        """Close the room's browser. Whoever opened it may, and so may the admin.

        Unlike a screen share this does not end when its opener leaves: the
        session belongs to the room, not to the person who pressed the button,
        and the others are still looking at it.
        """
        session = self.browser_sessions.get(room_id)
        if not session:
            return None
        email = getattr(websocket, "user_email", None)
        is_opener = session["opened_by"] == email
        is_admin = self.room_states.get(room_id, {}).get("roles", {}).get(email) == "admin"
        if not (is_opener or is_admin):
            return None
        return self.browser_sessions.pop(room_id, None)

    def _get_room_lock(self, room_id: str) -> asyncio.Lock:
        """Get or create a lock for a specific room."""
        if room_id not in self._room_locks:
            self._room_locks[room_id] = asyncio.Lock()
        return self._room_locks[room_id]

    async def initialize(self):
        """Load room states from database."""
        self.room_states = await get_all_rooms()
        # Initialize runtime fields
        for rid in self.room_states:
            self.room_states[rid]["last_sync_time"] = time.time()
            self.room_states[rid]["members"] = []  # Explicitly reset members on restart
            activity_log = self.room_states[rid].get("activity_log", [])
            self.room_states[rid]["activity_log"] = (
                activity_log[-self.ACTIVITY_LOG_LIMIT:]
                if isinstance(activity_log, list) else []
            )
            self.room_states[rid][SPONSORBLOCK_KEY] = normalize_settings(
                self.room_states[rid].get(SPONSORBLOCK_KEY))
            self._room_locks[rid] = asyncio.Lock()

    async def promote_user(self, room_id: str, requester_email: str, target_email: str, new_role: str) -> bool:
        if room_id not in self.room_states:
            return False
        
        state = self.room_states[room_id]
        current_roles = state.get("roles", {})
        
        # Check permissions
        requester_role = current_roles.get(requester_email)
        if requester_role != "admin":
            return False
            
        if new_role not in ["admin", "moderator", "user"]:
            return False
            
        # Update role
        current_roles[target_email] = new_role
        state["roles"] = current_roles
        await self._save_room_state(room_id)
        return True

    async def toggle_permanent(self, room_id: str, requester_email: str) -> bool:
        """Toggle the permanent status of a room. Only admins can do this."""
        if room_id not in self.room_states:
            return False
        
        state = self.room_states[room_id]
        current_roles = state.get("roles", {})
        
        # Check permissions - only admin can toggle
        requester_role = current_roles.get(requester_email)
        if requester_role != "admin":
            return False
        
        # Toggle permanent status
        state["permanent"] = not state.get("permanent", False)
        await self._save_room_state(room_id)
        logger.info(f"Room {room_id} permanent status: {state['permanent']}")
        return True

    # A display name is free text shown in headers and lists; the length cap
    # keeps it a label rather than a message board.
    ROOM_NAME_MAX_LENGTH = 60

    async def rename_room(self, room_id: str, requester_email: str, name) -> bool:
        """Set a room's display name. Only admins can rename.

        The id stays the address — links, persistence and reconnects all key
        on it — so renaming changes what people see, never where they go.
        """
        if room_id not in self.room_states or not isinstance(name, str):
            return False

        state = self.room_states[room_id]
        if state.get("roles", {}).get(requester_email) != "admin":
            return False

        state["name"] = name.strip()[: self.ROOM_NAME_MAX_LENGTH]
        await self._save_room_state(room_id)
        logger.info(f"Room {room_id} renamed to {state['name']!r}")
        return True

    async def set_sponsorblock(self, room_id: str, requester_email: str, settings) -> Optional[dict]:
        """Set which SponsorBlock segments the room skips. Admins only.

        Returns the normalised settings that were applied, or None when the
        request was refused.
        """
        if room_id not in self.room_states:
            return None
        state = self.room_states[room_id]
        if state.get("roles", {}).get(requester_email) != "admin":
            return None
        applied = normalize_settings(settings)
        state[SPONSORBLOCK_KEY] = applied
        await self._save_room_state(room_id)
        logger.info(f"Room {room_id} SponsorBlock settings: {applied}")
        return applied

    def get_active_rooms(self) -> List[dict]:
        rooms = []
        for rid, state in self.room_states.items():
            # Only show rooms that either have active connections OR have a queue/video
            active_count = len(self.active_connections.get(rid, []))
            if active_count > 0 or state.get("video_data") or state.get("queue"):
                rooms.append({
                    "id": rid,
                    "name": state.get("name", ""),
                    "active_users": active_count,
                    "current_video": state.get("video_data", {}).get("title") if state.get("video_data") else None,
                    "queue_size": len(state.get("queue", []))
                })
        return rooms

    async def _save_room_state(self, room_id: str):
        """Save a single room's state to the database."""
        if room_id not in self.room_states:
            return
            
        try:
            state = self.room_states[room_id]
            # Snapshot the current position onto the playing entry before the
            # copy, so a pause/seek/admin save also preserves where to resume.
            self._record_current_progress(state)
            # Calculate current timestamp based on elapsed time if playing
            saved_timestamp = state.get("timestamp", 0)
            if state.get("is_playing") and state.get("video_data") and not state.get("startup_pending"):
                is_live = state["video_data"].get("is_live", False)
                if not is_live:
                    elapsed = time.time() - state.get("last_sync_time", time.time())
                    saved_timestamp = saved_timestamp + elapsed
            
            # Prepare state for saving (using current in-memory state as base)
            state_to_save = state.copy()
            state_to_save["timestamp"] = saved_timestamp
            
            await save_room(room_id, state_to_save)
        except Exception as e:
            logger.error(f"Error saving room {room_id}: {e}")

    def get_sync_payload(self, room_id: str) -> dict:
        """Returns the current state, adjusting timestamp for elapsed time if playing.

        Note: This is a synchronous method for compatibility with the heartbeat task.
        It makes a copy of the state to avoid race conditions with state updates.
        """
        if room_id not in self.room_states:
            return {}

        # Make a deep copy to avoid races
        state = self.room_states[room_id].copy()
        if state.get("video_data"):
            state["video_data"] = state["video_data"].copy()

        # If playing and NOT a livestream, adjust timestamp based on elapsed wall clock time
        if state.get("is_playing") and state.get("video_data") and not state.get("startup_pending"):
            is_live = state["video_data"].get("is_live", False)
            if not is_live:
                elapsed = time.time() - state.get("last_sync_time", time.time())
                state["timestamp"] = state.get("timestamp", 0) + elapsed

        # What is being shared right now, if anything.
        state["live_share"] = self.live_shares.get(room_id)
        # …and whether the room has the shared browser open.
        state["shared_browser"] = self.browser_sessions.get(room_id)

        # Don't send internal tracking info to clients
        state.pop("last_sync_time", None)
        state.pop("sponsor_video", None)
        return state

    # Where a saved position is worth returning to. Under the minimum there
    # is nothing to resume; within the guard of the end the video is watched
    # out, so replaying it should start over rather than land on the credits.
    RESUME_MIN_SECONDS = 5.0
    RESUME_END_GUARD_SECONDS = 15.0

    @staticmethod
    def _current_position(state: dict) -> float:
        """Where the room is in the current video, in seconds, right now.

        Mirrors the elapsed-time projection in get_sync_payload and
        _save_room_state: a playing, non-live video has advanced by the wall
        clock since the last sync anchor.
        """
        position = state.get("timestamp", 0) or 0
        video = state.get("video_data") or {}
        if (state.get("is_playing") and video and not state.get("startup_pending")
                and not video.get("is_live")):
            position += time.time() - state.get("last_sync_time", time.time())
        if not isinstance(position, (int, float)):
            return 0.0
        return max(0.0, float(position))

    @staticmethod
    def _resume_position(video: dict) -> float:
        """The position to start `video` at, or 0 to start it from the top."""
        if not video or video.get("is_live"):
            return 0.0
        progress = video.get("progress")
        if not isinstance(progress, (int, float)) or not math.isfinite(progress):
            return 0.0
        if progress < ConnectionManager.RESUME_MIN_SECONDS:
            return 0.0
        duration = video.get("duration")
        if (isinstance(duration, (int, float)) and duration > 0
                and progress > duration - ConnectionManager.RESUME_END_GUARD_SECONDS):
            return 0.0
        return float(progress)

    def _record_current_progress(self, state: dict) -> None:
        """Snapshot the playing video's position onto its own queue entry.

        The queue entry and `video_data` are the same dict, so this updates
        what the next `queue_update` shows and what a replay resumes from.
        """
        video = state.get("video_data")
        if not video or video.get("is_live"):
            return
        video["progress"] = round(self._current_position(state), 1)

    async def connect(self, websocket: WebSocket, room_id: str, user_email: str,
                      max_per_room: int = 50, max_per_user: int = 10) -> bool:
        """Connect a websocket to a room. Returns False if connection limits exceeded."""
        await websocket.accept()

        # Use state lock for atomic room creation + role assignment + connection limit checks
        async with self._state_lock:
            if room_id not in self.active_connections:
                self.active_connections[room_id] = []

            # Connection limit checks (inside lock to prevent TOCTOU race)
            room_connections = len(self.active_connections.get(room_id, []))
            if room_connections >= max_per_room:
                await websocket.close(code=4001, reason="Room is full")
                return False

            user_connection_count = sum(
                1 for conns in self.active_connections.values()
                for ws in conns if getattr(ws, "user_email", None) == user_email
            )
            if user_connection_count >= max_per_user:
                await websocket.close(code=4002, reason="Too many connections")
                return False

            if room_id not in self.room_states:
                self.room_states[room_id] = {
                    "video_data": None,
                    "is_playing": False,
                    "timestamp": 0,
                    "last_sync_time": time.time(),
                    "members": [],
                    "queue": [],
                    "roles": {},
                    "playing_index": -1,
                    "permanent": False,
                    "name": "",
                    "activity_log": [],
                    SPONSORBLOCK_KEY: normalize_settings(None),
                }

            # Ensure per-room lock exists
            if room_id not in self._room_locks:
                self._room_locks[room_id] = asyncio.Lock()

            # Ensure 'members' and 'last_sync_time' exist in state
            if "members" not in self.room_states[room_id]:
                self.room_states[room_id]["members"] = []
            if "last_sync_time" not in self.room_states[room_id]:
                self.room_states[room_id]["last_sync_time"] = time.time()
            if SPONSORBLOCK_KEY not in self.room_states[room_id]:
                self.room_states[room_id][SPONSORBLOCK_KEY] = normalize_settings(None)
            # Clear empty_since flag since someone has rejoined
            if "empty_since" in self.room_states[room_id]:
                del self.room_states[room_id]["empty_since"]

            # Assign role if needed (atomic with room creation)
            current_roles = self.room_states[room_id].get("roles", {})
            if not current_roles:
                # First user becomes admin
                current_roles[user_email] = "admin"
            elif user_email not in current_roles:
                # Default to user
                current_roles[user_email] = "user"

            self.room_states[room_id]["roles"] = current_roles

            # Append connection inside lock to prevent race condition
            self.active_connections[room_id].append(websocket)
            setattr(websocket, "user_email", user_email)
            self._departed.get(room_id, {}).pop(user_email, None)
            # A browser, not a person: the same member in two tabs is two
            # connections, and the share relay authorises a media socket
            # against exactly one of them.
            setattr(websocket, "connection_id", uuid.uuid4().hex)

        await self._save_room_state(room_id)

        # Update members list based on current active connections
        active_emails = [getattr(ws, "user_email", GUEST_IDENTITY) for ws in self.active_connections[room_id]]
        self.room_states[room_id]["members"] = [{"email": email} for email in sorted(list(set(active_emails)))]

        # Send adjusted current room state to the new user
        sync_payload = self.get_sync_payload(room_id)
        sync_payload["queue"] = queue_view(sync_payload.get("queue", []))
        sync_payload["your_email"] = user_email
        sync_payload["your_connection_id"] = getattr(websocket, "connection_id", "")
        await websocket.send_json({
            "type": "sync",
            "payload": sync_payload
        })

        await self.broadcast({
            "type": "user_joined",
            "payload": {"email": user_email, "members": self.room_states[room_id]["members"]}
        }, room_id)

        return True

    async def disconnect(self, websocket: WebSocket, room_id: str):
        if room_id in self.active_connections:
            if websocket in self.active_connections[room_id]:
                self.active_connections[room_id].remove(websocket)

            # A sharer who closes their laptop must not leave the room
            # watching a player that will never receive another frame.
            share = self.live_shares.get(room_id)
            if share and share["connection_id"] == getattr(websocket, "connection_id", None):
                del self.live_shares[room_id]
                # The media socket and the viewers attached to it go with it.
                share_relay.end(room_id)
                await self.broadcast({
                    "type": "share_ended",
                    "payload": {"reason": "disconnected", "email": share["email"]},
                }, room_id)
            
            # Update members list
            active_emails = [getattr(ws, "user_email", GUEST_IDENTITY) for ws in self.active_connections[room_id]]

            # Someone who has left the room stops being sent its share. The
            # media socket is a connection of its own, so leaving does not
            # close it; without this a member could watch a room they are no
            # longer in, and without appearing in it.
            leaver = getattr(websocket, "user_email", GUEST_IDENTITY)
            if leaver not in active_emails:
                share_relay.drop_viewers_of(room_id, leaver)
                if leaver != GUEST_IDENTITY:
                    self._departed.setdefault(room_id, {})[leaver] = time.monotonic()

            if room_id in self.room_states:
                self.room_states[room_id]["members"] = [{"email": email} for email in sorted(list(set(active_emails)))]

            if not self.active_connections[room_id]:
                del self.active_connections[room_id]
                # Nobody is watching it any more, so the instance's one
                # browser goes back to whoever wants it next. Nothing is lost
                # by this: closing the session only takes the picture off this
                # room's player — the container keeps its tabs, so reopening
                # comes back to the same page.
                self.browser_sessions.pop(room_id, None)
                # Mark room as empty with timestamp for TTL-based cleanup
                # Room state is kept for 5 minutes to allow quick reconnects
                if room_id in self.room_states:
                    self.room_states[room_id]["empty_since"] = time.time()
                    await self._save_room_state(room_id)  # Save state before potential cleanup
    
    async def cleanup_stale_rooms(self, ttl_seconds: int = 300):
        """Remove room states that have been empty for longer than TTL (default 5 min).
        Permanent rooms are never cleaned up."""
        now = time.time()
        self._prune_departed()
        stale_rooms = []
        for rid, state in list(self.room_states.items()):
            # Skip permanent rooms
            if state.get("permanent", False):
                continue
            empty_since = state.get("empty_since")
            if empty_since and (now - empty_since) > ttl_seconds:
                # No one has reconnected within TTL
                if rid not in self.active_connections or not self.active_connections[rid]:
                    stale_rooms.append(rid)

        # Delete stale rooms under _state_lock to prevent TOCTOU with new connections
        async with self._state_lock:
            for rid in stale_rooms:
                if rid not in self.active_connections or not self.active_connections[rid]:
                    if rid in self.room_states:
                        del self.room_states[rid]
                    if rid in self._room_locks:
                        del self._room_locks[rid]
                    self.live_shares.pop(rid, None)
                    share_relay.end(rid)
                    # A room nobody came back to must not keep holding the
                    # instance's one browser away from every other room.
                    self.browser_sessions.pop(rid, None)
                    await delete_room(rid)
                    logger.info(f"Cleaned up stale room: {rid}")

            # Clean orphan locks for rooms that no longer exist in room_states
            orphan_locks = [rid for rid in self._room_locks if rid not in self.room_states]
            for rid in orphan_locks:
                del self._room_locks[rid]
            if orphan_locks:
                logger.info(f"Cleaned up {len(orphan_locks)} orphan room locks")
    
    async def close_room(self, room_id: str) -> bool:
        """Force-close a room: disconnect everyone, drop its state and row.

        Admin operation. Returns False when no such room exists.
        """
        known = room_id in self.room_states or room_id in self.active_connections
        if not known:
            return False
        # Tell every member first: without an explicit notice a client
        # cannot distinguish this from a network drop, reconnects three
        # seconds later, and resurrects the room the admin just closed.
        await self.broadcast({
            "type": "room_closed",
            "payload": {"message": "This room was closed by an administrator"},
        }, room_id)
        for ws in list(self.active_connections.get(room_id, [])):
            try:
                await ws.close(code=4001, reason="Room closed by an administrator")
            except Exception:
                pass
        self.active_connections.pop(room_id, None)
        self.live_shares.pop(room_id, None)
        share_relay.end(room_id)
        self.browser_sessions.pop(room_id, None)
        async with self._state_lock:
            self.room_states.pop(room_id, None)
            self._room_locks.pop(room_id, None)
        await delete_room(room_id)
        logger.info(f"Room {room_id} force-closed by an administrator")
        return True

    async def disconnect_and_notify(self, websocket: WebSocket, room_id: str):
        await self.disconnect(websocket, room_id)
        if room_id in self.room_states:
             await self.broadcast({
                "type": "user_left",
                "payload": {"members": self.room_states[room_id]["members"]}
             }, room_id) 

    async def broadcast(self, message: dict, room_id: str, exclude: WebSocket = None):
        """Broadcast message to all connections in a room, removing dead connections."""
        if room_id not in self.active_connections:
            return

        # Serialised once for the room, not once per member.
        dead_connections = await self._send_to_all(
            [ws for ws in self.active_connections[room_id] if ws != exclude],
            json.dumps(message, separators=(",", ":"), ensure_ascii=False), room_id)
        if not dead_connections:
            return

        for conn in dead_connections:
            try:
                await self.disconnect(conn, room_id)
            except Exception as e:
                logger.warning(f"Error cleaning up dead connection: {e}")

        # Tell whoever is left who is still here. Anyone found dead by this
        # send is cleaned up by the next broadcast.
        if room_id in self.room_states and room_id in self.active_connections:
            await self._send_to_all(
                list(self.active_connections[room_id]),
                json.dumps({"type": "user_left",
                            "payload": {"members": self.room_states[room_id]["members"]}}),
                room_id)

    async def _send_to_all(self, connections: List[WebSocket], text: str,
                           room_id: str) -> List[WebSocket]:
        """Send to every connection at once; returns the ones that are gone.

        One after another, a member whose connection had stalled — a phone
        that lost its signal — held the message back from everyone behind
        them, and the heartbeat of every other room with it.
        """
        async def send(connection: WebSocket) -> bool:
            try:
                await asyncio.wait_for(connection.send_text(text), ROOM_SEND_TIMEOUT_SECONDS)
                return True
            except asyncio.TimeoutError:
                logger.warning(f"Closing a stalled connection in room {room_id}")
                self._close_stalled(connection)
            except Exception as e:
                logger.warning(f"Failed to send to connection in room {room_id}: {e}")
            return False

        delivered = await asyncio.gather(*(send(connection) for connection in connections))
        return [connection for connection, ok in zip(connections, delivered) if not ok]

    def _close_stalled(self, connection: WebSocket) -> None:
        """Close a connection that stopped reading, without waiting for it.

        Dropping it from the room alone would leave its page open, believing
        it is connected and never hearing from the room again. Closed, it
        reconnects and is sent the current state.
        """
        async def close() -> None:
            try:
                await connection.close(code=ROOM_CLOSE_STALLED, reason="Connection stalled")
            except Exception as e:
                logger.debug(f"Stalled connection did not close cleanly: {e}")

        task = asyncio.create_task(close())
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    async def broadcast_queue(self, room_id: str) -> None:
        """Tell the room its queue and which entry is playing."""
        state = self.room_states.get(room_id)
        if state is None:
            return
        await self.broadcast({"type": "queue_update", "payload": {
            "queue": queue_view(state.get("queue", [])),
            "playing_index": state.get("playing_index", -1),
        }}, room_id)

    async def update_state(self, room_id: str, updates: dict):
        """Update room state with proper locking and sync time management."""
        if room_id not in self.room_states:
            return

        async with self._get_room_lock(room_id):
            old_state = self.room_states[room_id]
            old_state.update(updates)

            # Only update last_sync_time when playback state changes (play/pause) or timestamp is explicitly set
            # This prevents drift when seeking - the elapsed time calculation should use the original sync time
            if "is_playing" in updates or "timestamp" in updates:
                old_state["last_sync_time"] = time.time()

            await self._save_room_state(room_id)

    async def record_activity(
        self,
        room_id: str,
        action: str,
        actor: Optional[str] = None,
        video: Optional[dict] = None,
        **details,
    ) -> Optional[dict]:
        """Append one bounded, server-authored room activity entry."""
        if room_id not in self.room_states:
            return None

        entry = {
            "id": uuid.uuid4().hex,
            "action": action,
            "actor": actor,
            "created_at": time.time(),
        }
        if video:
            title = video.get("title")
            original_url = video.get("original_url")
            if isinstance(title, str) and title:
                entry["title"] = title[:300]
            if isinstance(original_url, str) and original_url:
                entry["original_url"] = original_url[:2048]

        allowed_details = {
            "position", "target", "role", "name", "enabled", "timestamp"
        }
        entry.update({key: value for key, value in details.items() if key in allowed_details})

        async with self._get_room_lock(room_id):
            state = self.room_states.get(room_id)
            if state is None:
                return None
            activity_log = state.setdefault("activity_log", [])
            activity_log.append(entry)
            del activity_log[:-self.ACTIVITY_LOG_LIMIT]
            await self._save_room_state(room_id)
        return entry

    async def playback_ready(self, room_id: str, original_url: str) -> bool:
        """Start the room clock once the first viewer actually plays the video."""
        async with self._get_room_lock(room_id):
            state = self.room_states.get(room_id, {})
            if (not state.get("startup_pending") or not state.get("is_playing") or
                    (state.get("video_data") or {}).get("original_url") != original_url):
                return False
            state["startup_pending"] = False
            state["last_sync_time"] = time.time()
            await self._save_room_state(room_id)
            return True

    @staticmethod
    def _take_existing(queue: list, video_data: dict,
                       current: Optional[dict] = None) -> Optional[dict]:
        """Remove and return the queue's entry for this video, if it has one.

        YouTube URL shapes identify the same video by id. If an older queue
        already has duplicates, keep the playing object where possible and
        carry its pin and furthest saved position into the one surviving row.
        """
        url = video_data.get("original_url")
        if not isinstance(url, str) or not url:
            return None
        identity = queue_video_identity(url)
        matches = [item for item in queue
                   if isinstance(item.get("original_url"), str)
                   and queue_video_identity(item["original_url"]) == identity]
        if not matches:
            return None
        existing = next((item for item in matches if item is current), None)
        if existing is None:
            existing = next((item for item in matches
                             if not item.get("pending") and item.get("original_url") == url), None)
        if existing is None:
            existing = next((item for item in matches if not item.get("pending")), None)
        if existing is None:
            existing = next((item for item in matches if item.get("original_url") == url), matches[0])
        if len(matches) > 1:
            existing["pinned"] = any(item.get("pinned", False) for item in matches)
            positions = [item["progress"] for item in matches
                         if isinstance(item.get("progress"), (int, float))
                         and not isinstance(item["progress"], bool)
                         and math.isfinite(item["progress"])
                         and item["progress"] >= 0]
            if positions:
                existing["progress"] = max(positions)
        queue[:] = [item for item in queue if all(item is not match for match in matches)]
        return existing

    async def queue_url(self, room_id: str, url: str, added_by: str):
        """Queue a video by its address, before anything is known about it.

        Returns (queue, pending): `pending` is the placeholder entry the
        caller must now resolve, or None when the address was already queued
        and resolved — it moves to the back keeping everything it had, like
        any re-queue.
        """
        state = self.room_states.get(room_id)
        if state is None:
            return [], None
        queue = state["queue"]
        existing = self._take_existing(queue, {"original_url": url}, state.get("video_data"))
        if existing is not None:
            existing["added_by"] = added_by
            queue.append(existing)
            self._resync_playing_index(state)
            await self._save_room_state(room_id)
            return queue, existing if existing.get("pending") else None
        placeholder = {"original_url": url, "title": url, "pending": True, "added_by": added_by}
        queue.append(placeholder)
        self._resync_playing_index(state)
        await self._save_room_state(room_id)
        return queue, placeholder

    async def queue_playlist_urls(self, room_id: str, requester: str,
                                  urls: list[str]) -> tuple[list[dict], int, list, int]:
        """Commit selected playlist videos in order with one room-state save."""
        async with self._get_room_lock(room_id):
            state = self.room_states.get(room_id)
            if state is None:
                raise KeyError(room_id)
            if state.get("roles", {}).get(requester) not in ("admin", "moderator"):
                raise PermissionError("Room admin or moderator required")
            queue = state["queue"]
            known = {queue_video_identity(entry["original_url"]) for entry in queue
                     if isinstance(entry.get("original_url"), str)}
            added = []
            skipped = 0
            for url in urls:
                identity = queue_video_identity(url)
                if identity in known:
                    skipped += 1
                    continue
                known.add(identity)
                entry = {"original_url": url, "title": url, "pending": True,
                         "added_by": requester}
                queue.append(entry)
                added.append(entry)
            if added:
                self._resync_playing_index(state)
                await self._save_room_state(room_id)
            return added, skipped, queue, state.get("playing_index", -1)

    async def resolve_pending(self, room_id: str, url: str, resolved: dict) -> Optional[dict]:
        """Fill a queued placeholder with its resolve, in place.

        The room's own fields (who added it, the pin, saved progress) are
        kept. Returns the entry, or None if it has left the queue meanwhile.
        An entry that stopped being a placeholder — someone played it, which
        resolves it on the way — is returned as it is.
        """
        state = self.room_states.get(room_id)
        if state is None:
            return None
        for entry in state["queue"]:
            if entry.get("original_url") != url:
                continue
            if entry.get("pending"):
                kept = {key: entry[key] for key in ("original_url", "added_by", "pinned", "progress")
                        if key in entry}
                entry.clear()
                entry.update(resolved)
                entry.update(kept)
                await self._save_room_state(room_id)
            return entry
        return None

    async def drop_pending(self, room_id: str, url: str) -> bool:
        """Remove a placeholder that could not be resolved. True if one was removed.

        The placeholder the room is currently on stays: removing the playing
        entry is refused everywhere else too, and the advance handles it.
        """
        state = self.room_states.get(room_id)
        if state is None:
            return False
        current = state.get("video_data")
        for index, entry in enumerate(state["queue"]):
            if entry.get("original_url") == url and entry.get("pending") and entry is not current:
                state["queue"].pop(index)
                self._resync_playing_index(state)
                await self._save_room_state(room_id)
                return True
        return False

    @staticmethod
    def _resync_playing_index(state: dict) -> None:
        """Point `playing_index` at the entry of the video that is playing."""
        playing = state.get("video_data") or {}
        current = playing.get("original_url")
        if not isinstance(current, str) or not current:
            state["playing_index"] = -1
            return
        for i, item in enumerate(state["queue"]):
            if item is playing:
                state["playing_index"] = i
                return
        identity = queue_video_identity(current)
        for i, item in enumerate(state["queue"]):
            if (isinstance(item.get("original_url"), str)
                    and queue_video_identity(item["original_url"]) == identity):
                state["playing_index"] = i
                return
        state["playing_index"] = -1

    async def prepend_to_queue(self, room_id: str, video_data: dict):
        """Play a video now: it moves to the front of the queue and starts."""
        if room_id in self.room_states:
            state = self.room_states[room_id]
            # Before the room moves on, keep where the outgoing video was.
            self._record_current_progress(state)
            existing = self._take_existing(state["queue"], video_data, state.get("video_data"))
            if existing is not None:
                video_data = {**existing, **video_data, "pinned": existing.get("pinned", False)}
            video_data.pop("pending", None)
            state["queue"].insert(0, video_data)
            state["playing_index"] = 0
            state["video_data"] = video_data
            state["timestamp"] = self._resume_position(video_data)
            state["is_playing"] = True
            state["startup_pending"] = True
            state["last_sync_time"] = time.time()
            await self._save_room_state(room_id)
            return video_data, state["queue"], 0
        return None, [], -1

    async def remove_from_queue(self, room_id: str, index: int):
        if room_id in self.room_states:
            state = self.room_states[room_id]
            queue = state["queue"]
            playing_index = state.get("playing_index", -1)

            if 0 <= index < len(queue):
                # Don't allow removing the currently playing item
                if index == playing_index:
                    return queue

                queue.pop(index)

                # Adjust playing_index if we removed an item before it
                if playing_index > index:
                    state["playing_index"] = playing_index - 1

                await self._save_room_state(room_id)
            return queue
        return []

    async def reorder_queue(self, room_id: str, old_index: int, new_index: int):
        if room_id in self.room_states:
            state = self.room_states[room_id]
            queue = state["queue"]
            playing_index = state.get("playing_index", -1)

            if 0 <= old_index < len(queue) and 0 <= new_index < len(queue):
                item = queue.pop(old_index)
                queue.insert(new_index, item)

                # Update playing_index if the playing item was moved
                if playing_index == old_index:
                    state["playing_index"] = new_index
                elif old_index < playing_index <= new_index:
                    state["playing_index"] = playing_index - 1
                elif new_index <= playing_index < old_index:
                    state["playing_index"] = playing_index + 1

                await self._save_room_state(room_id)
            return queue
        return []

    async def next_video(self, room_id: str, ended_url: Optional[str] = None):
        """A video finished: drop it from the queue (unless pinned) and play the next.

        Every member's player fires `ended` on its own, so this is called
        once per member for one finished video. Only the first call may act:
        the caller says which video ended, and once the room has moved on
        that URL no longer matches, so the stragglers are ignored instead of
        each popping one more video off the queue. A call without a URL (the
        "Play next" button) always advances.

        Returns (next_video, queue, playing_index, advanced).
        """
        if room_id not in self.room_states:
            return None, [], -1, False
        async with self._get_room_lock(room_id):
            state = self.room_states[room_id]
            queue = state["queue"]
            playing_index = state.get("playing_index", -1)
            current = state.get("video_data") or {}

            if ended_url is not None and current.get("original_url") != ended_url:
                logger.info(f"Room {room_id}: ignoring video_ended for {ended_url!r}, "
                            f"playing {current.get('original_url')!r}")
                return current or None, queue, playing_index, False

            # Where the outgoing video was when the room left it. A finished
            # video starts over if it is kept (pinned) and replayed; a video
            # the room skipped keeps its position for a later resume.
            self._record_current_progress(state)
            self._resync_playing_index(state)
            playing_index = state["playing_index"]

            # Check if the finished video is pinned
            was_pinned = False
            if playing_index >= 0 and playing_index < len(queue):
                if ended_url is not None:
                    queue[playing_index]["progress"] = 0
                was_pinned = queue[playing_index].get("pinned", False)
                if not was_pinned:
                    # Remove the finished video from queue only if not pinned
                    queue.pop(playing_index)

            # Calculate next index. A pinned video stays in the queue but is
            # not replayed: reaching the end of the queue stops the room.
            if was_pinned:
                next_index = playing_index + 1 if playing_index + 1 < len(queue) else -1
            elif not queue:
                next_index = -1
            else:
                # Removed, so the next item now sits at the same index. When
                # the finished video was last, everything left is unwatched
                # and the queue starts over from the front.
                next_index = playing_index if 0 <= playing_index < len(queue) else 0

            if queue and next_index >= 0:
                next_v = queue[next_index]
                state["video_data"] = next_v
                state["timestamp"] = self._resume_position(next_v)
                state["last_sync_time"] = time.time()
                state["is_playing"] = True
                state["startup_pending"] = True
                state["playing_index"] = next_index
                await self._save_room_state(room_id)
                return next_v, queue, next_index, True
            else:
                # No more videos in queue
                state["video_data"] = None
                state["startup_pending"] = False
                state["timestamp"] = 0
                state["is_playing"] = False
                state["playing_index"] = -1
                state["last_sync_time"] = time.time()
                await self._save_room_state(room_id)
                return None, queue, -1, True

    def peek_next_video(self, room_id: str) -> Optional[dict]:
        """Which queue entry would play next, without advancing anything.

        Mirrors `next_video`'s choice, and lives beside it for that reason:
        the entry prepared while the current video finishes has to be the
        entry that then plays, or the preparation was spent on the wrong
        video. Read-only — it changes no state and removes nothing.
        """
        state = self.room_states.get(room_id)
        if not state:
            return None
        queue = state.get("queue") or []
        if not queue:
            return None
        playing_index = state.get("playing_index", -1)

        # A pinned video stays in the queue, so the room moves past it.
        if 0 <= playing_index < len(queue) and queue[playing_index].get("pinned", False):
            following = playing_index + 1
            return queue[following] if following < len(queue) else None

        # Otherwise the finished entry is removed and the next one takes its
        # place; when it was the last, the queue starts over from the front.
        remaining = [entry for index, entry in enumerate(queue) if index != playing_index]
        if not remaining:
            return None
        return remaining[playing_index if 0 <= playing_index < len(remaining) else 0]

    async def toggle_pin(self, room_id: str, index: int):
        """Toggle the pinned status of a queue item."""
        if room_id in self.room_states:
            queue = self.room_states[room_id]["queue"]
            if 0 <= index < len(queue):
                queue[index]["pinned"] = not queue[index].get("pinned", False)
                await self._save_room_state(room_id)
            return queue
        return []

    async def play_from_queue(self, room_id: str, index: int):
        """Play a specific item from queue - keeps it in queue until finished."""
        if room_id in self.room_states:
            state = self.room_states[room_id]
            queue = state["queue"]

            if 0 <= index < len(queue):
                # Switching to another entry: store where the current one was
                # before the room's position is repointed.
                self._record_current_progress(state)
                target_v = queue[index]
                state["video_data"] = target_v
                state["timestamp"] = self._resume_position(target_v)
                state["last_sync_time"] = time.time()
                state["is_playing"] = True
                state["startup_pending"] = True
                state["playing_index"] = index
                await self._save_room_state(room_id)
                return target_v, queue, index
        return None, [], -1

manager = ConnectionManager()
