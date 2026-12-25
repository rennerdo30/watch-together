"""
SQLite database service for Watch Together.

Handles persistent storage for:
- Room state (video, queue, roles, permanent flag)

Includes automatic migration from legacy JSON/file storage.
"""
import os
import json
import shutil
import sqlite3
import logging
import aiosqlite
from typing import Optional, Dict, List, Any
from contextlib import asynccontextmanager

logger = logging.getLogger(__name__)

# Database configuration
DB_DIR = "data"
DB_FILE = os.path.join(DB_DIR, "watchtogether.db")
LEGACY_ROOMS_FILE = os.path.join(DB_DIR, "rooms.json")
# Earlier versions kept every member's cookies on disk and in the database.
# Cookies are memory-only now, so whatever a previous version left behind is
# removed at startup rather than carried along.
PERSISTED_COOKIE_DIRS = (os.path.join(DB_DIR, "cookies"), os.path.join(DB_DIR, "cookies.bak"))

# Ensure data directory exists
if not os.path.exists(DB_DIR):
    os.makedirs(DB_DIR)


def get_db_connection() -> sqlite3.Connection:
    """Get a synchronous database connection (for init/migration)."""
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


@asynccontextmanager
async def get_async_db():
    """Get an async database connection."""
    db = await aiosqlite.connect(DB_FILE)
    db.row_factory = aiosqlite.Row
    # Per connection, unlike the journal mode set in init_database. With WAL
    # this cannot corrupt the database; a power cut may lose the last commits.
    await db.execute("PRAGMA synchronous = NORMAL")
    try:
        yield db
    finally:
        await db.close()


def init_database():
    """Initialize database schema and run migrations."""
    conn = get_db_connection()
    cursor = conn.cursor()

    # Write-ahead logging, remembered by the file itself. Every play, pause
    # and seek saves the room before it is announced to the other members, and
    # the default journal waits for several disk flushes per save — on
    # replicated network storage, longer than the announcement itself takes.
    cursor.execute("PRAGMA journal_mode = WAL")

    # Create schema_version table first (for tracking migrations)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER PRIMARY KEY,
            applied_at REAL
        )
    """)
    
    # Get current schema version
    cursor.execute("SELECT MAX(version) FROM schema_version")
    row = cursor.fetchone()
    current_version = row[0] if row and row[0] else 0
    
    # Run migrations
    migrations = [
        # Version 1: Initial schema
        """
        CREATE TABLE IF NOT EXISTS rooms (
            id TEXT PRIMARY KEY,
            video_data TEXT,
            is_playing INTEGER DEFAULT 0,
            timestamp REAL DEFAULT 0,
            queue TEXT DEFAULT '[]',
            playing_index INTEGER DEFAULT -1,
            roles TEXT DEFAULT '{}',
            permanent INTEGER DEFAULT 0,
            created_at REAL,
            updated_at REAL
        )
        """,
        # Version 2 once created user_cookies. Cookies are never persisted
        # any more; version 9 drops the table wherever it exists.
        """
        -- no-op
        """,
        # Version 3: Format cache
        """
        CREATE TABLE IF NOT EXISTS format_cache (
            original_url TEXT PRIMARY KEY,
            video_data TEXT NOT NULL,
            expires_at REAL,
            created_at REAL
        )
        """,
        # Version 4: API tokens for browser extension
        """
        CREATE TABLE IF NOT EXISTS api_tokens (
            id TEXT PRIMARY KEY,
            user_email TEXT NOT NULL,
            name TEXT DEFAULT 'default',
            created_at REAL,
            last_used_at REAL,
            last_sync_at REAL,
            revoked INTEGER DEFAULT 0,
            sync_count INTEGER DEFAULT 0
        )
        """,
        # Version 5: Index for api_tokens user lookup
        """
        CREATE INDEX IF NOT EXISTS idx_api_tokens_user ON api_tokens(user_email)
        """,
        # Version 6: Admin-set room display name; the id remains the address
        """
        ALTER TABLE rooms ADD COLUMN name TEXT DEFAULT ''
        """,
        # Version 7: Admin-set room settings as one JSON object (SponsorBlock)
        """
        ALTER TABLE rooms ADD COLUMN settings TEXT DEFAULT '{}'
        """,
        # Version 8: Per-user preferences as one JSON object (YouTube history)
        """
        CREATE TABLE IF NOT EXISTS user_settings (
            user_email TEXT PRIMARY KEY,
            settings TEXT NOT NULL DEFAULT '{}',
            updated_at REAL
        )
        """,
        # Version 9: Stored cookies are gone for good. They are live session
        # credentials and now exist only in memory while the extension keeps
        # refreshing them.
        """
        DROP TABLE IF EXISTS user_cookies
        """,
        # Version 10: Per-user Bring-Your-Own YouTube proxy / WireGuard config.
        # Sensitive fields (proxy credentials, WireGuard private/preshared keys)
        # live encrypted in `config_encrypted`; `meta` holds only redacted display
        # summaries (endpoint host, address, public key prefix).
        """
        CREATE TABLE IF NOT EXISTS user_egress (
            user_email TEXT PRIMARY KEY,
            mode TEXT NOT NULL DEFAULT 'auto',
            fallback_to_server INTEGER NOT NULL DEFAULT 1,
            config_encrypted TEXT NOT NULL DEFAULT '',
            meta TEXT NOT NULL DEFAULT '{}',
            updated_at REAL
        )
        """,
    ]
    
    import time
    now = time.time()
    
    for i, migration_sql in enumerate(migrations, start=1):
        if i > current_version:
            logger.info(f"Running database migration v{i}...")
            cursor.execute(migration_sql)
            cursor.execute(
                "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
                (i, now)
            )
            conn.commit()
            logger.info(f"Migration v{i} complete")
    
    conn.close()
    
    logger.info(f"Database initialized: {DB_FILE} (schema v{len(migrations)})")
    
    # Run data migrations from legacy storage
    _migrate_legacy_data()


def _migrate_legacy_data():
    """Migrate data from legacy JSON/file storage to SQLite."""
    _migrate_legacy_rooms()
    _purge_persisted_cookies()


def _purge_persisted_cookies():
    """Remove cookie files an earlier version wrote under the data directory."""
    for directory in PERSISTED_COOKIE_DIRS:
        if os.path.isdir(directory):
            shutil.rmtree(directory, ignore_errors=True)
            logger.warning(f"Removed persisted cookies at {directory}; cookies are held in memory only")


def _migrate_legacy_rooms():
    """Migrate rooms from legacy rooms.json to SQLite."""
    if not os.path.exists(LEGACY_ROOMS_FILE):
        return
    
    try:
        with open(LEGACY_ROOMS_FILE, 'r') as f:
            legacy_rooms = json.load(f)
        
        if not legacy_rooms:
            return
        
        conn = get_db_connection()
        cursor = conn.cursor()
        
        import time
        now = time.time()
        migrated = 0
        
        for room_id, state in legacy_rooms.items():
            # Check if room already exists
            cursor.execute("SELECT id FROM rooms WHERE id = ?", (room_id,))
            if cursor.fetchone():
                continue
            
            cursor.execute("""
                INSERT INTO rooms (id, video_data, is_playing, timestamp, queue, 
                                   playing_index, roles, permanent, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                room_id,
                json.dumps(state.get("video_data")),
                1 if state.get("is_playing") else 0,
                state.get("timestamp", 0),
                json.dumps(state.get("queue", [])),
                state.get("playing_index", -1),
                json.dumps(state.get("roles", {})),
                1 if state.get("permanent") else 0,
                state.get("saved_at", now),
                now
            ))
            migrated += 1
        
        conn.commit()
        conn.close()
        
        if migrated > 0:
            logger.info(f"Migrated {migrated} rooms from legacy JSON")
            # Backup the old file
            backup_path = LEGACY_ROOMS_FILE + ".bak"
            os.rename(LEGACY_ROOMS_FILE, backup_path)
            logger.info(f"Legacy rooms.json backed up to {backup_path}")
    
    except Exception as e:
        logger.error(f"Error migrating legacy rooms: {e}")


# ============================================================================
# Room Operations
# ============================================================================

def _room_settings(row) -> Dict[str, Any]:
    """The per-room settings object, tolerant of rows written before it existed."""
    try:
        raw = row["settings"]
    except (IndexError, KeyError):
        return {}
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _settings_column(state: Dict[str, Any]) -> str:
    return json.dumps({
        "sponsorblock": state.get("sponsorblock"),
        "activity_log": state.get("activity_log", []),
    })


async def get_room(room_id: str) -> Optional[Dict[str, Any]]:
    """Get room state from database."""
    async with get_async_db() as db:
        cursor = await db.execute(
            "SELECT * FROM rooms WHERE id = ?", (room_id,)
        )
        row = await cursor.fetchone()
        
        if not row:
            return None
        
        settings = _room_settings(row)
        return {
            "id": row["id"],
            "video_data": json.loads(row["video_data"]) if row["video_data"] else None,
            "is_playing": bool(row["is_playing"]),
            "timestamp": row["timestamp"],
            "queue": json.loads(row["queue"]) if row["queue"] else [],
            "playing_index": row["playing_index"],
            "roles": json.loads(row["roles"]) if row["roles"] else {},
            "permanent": bool(row["permanent"]),
            "name": row["name"] or "",
            "sponsorblock": settings.get("sponsorblock"),
            "activity_log": settings.get("activity_log", []),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }


async def save_room(room_id: str, state: Dict[str, Any]) -> None:
    """Save room state to database."""
    import time
    now = time.time()
    
    async with get_async_db() as db:
        await db.execute("""
            INSERT INTO rooms (id, video_data, is_playing, timestamp, queue, 
                               playing_index, roles, permanent, name, settings, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                video_data = excluded.video_data,
                is_playing = excluded.is_playing,
                timestamp = excluded.timestamp,
                queue = excluded.queue,
                playing_index = excluded.playing_index,
                roles = excluded.roles,
                permanent = excluded.permanent,
                name = excluded.name,
                settings = excluded.settings,
                updated_at = excluded.updated_at
        """, (
            room_id,
            json.dumps(state.get("video_data")),
            1 if state.get("is_playing") else 0,
            state.get("timestamp", 0),
            json.dumps(state.get("queue", [])),
            state.get("playing_index", -1),
            json.dumps(state.get("roles", {})),
            1 if state.get("permanent") else 0,
            state.get("name", ""),
            _settings_column(state),
            now,
            now
        ))
        await db.commit()


async def delete_room(room_id: str) -> None:
    """Delete room from database."""
    async with get_async_db() as db:
        await db.execute("DELETE FROM rooms WHERE id = ?", (room_id,))
        await db.commit()


async def get_all_rooms() -> Dict[str, Dict[str, Any]]:
    """Get all rooms from database."""
    async with get_async_db() as db:
        cursor = await db.execute("SELECT * FROM rooms")
        rows = await cursor.fetchall()
        
        rooms = {}
        for row in rows:
            settings = _room_settings(row)
            rooms[row["id"]] = {
                "video_data": json.loads(row["video_data"]) if row["video_data"] else None,
                "is_playing": bool(row["is_playing"]),
                "timestamp": row["timestamp"],
                "queue": json.loads(row["queue"]) if row["queue"] else [],
                "playing_index": row["playing_index"],
                "roles": json.loads(row["roles"]) if row["roles"] else {},
                "permanent": bool(row["permanent"]),
                "name": row["name"] or "",
                "sponsorblock": settings.get("sponsorblock"),
                "activity_log": settings.get("activity_log", []),
            }
        return rooms


# ============================================================================
# User Settings Operations
# ============================================================================

async def get_user_settings(user_email: str) -> Dict[str, Any]:
    """The stored preferences of a user; empty when none were saved."""
    async with get_async_db() as db:
        cursor = await db.execute(
            "SELECT settings FROM user_settings WHERE user_email = ?", (user_email,)
        )
        row = await cursor.fetchone()
    if not row or not row["settings"]:
        return {}
    try:
        parsed = json.loads(row["settings"])
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


async def save_user_settings(user_email: str, settings: Dict[str, Any]) -> None:
    """Store a user's preferences, replacing what was there."""
    import time
    now = time.time()
    async with get_async_db() as db:
        await db.execute("""
            INSERT INTO user_settings (user_email, settings, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_email) DO UPDATE SET
                settings = excluded.settings,
                updated_at = excluded.updated_at
        """, (user_email, json.dumps(settings), now))
        await db.commit()


# ============================================================================
# User Egress (BYO Proxy / WireGuard) Operations
# ============================================================================

async def get_user_egress(user_email: str) -> Optional[Dict[str, Any]]:
    """Return a user's stored BYO egress record, or None if unset."""
    async with get_async_db() as db:
        cursor = await db.execute(
            "SELECT mode, fallback_to_server, config_encrypted, meta, updated_at "
            "FROM user_egress WHERE user_email = ?",
            (user_email,),
        )
        row = await cursor.fetchone()
    if not row:
        return None
    try:
        meta = json.loads(row["meta"]) if row["meta"] else {}
    except (TypeError, ValueError):
        meta = {}
    return {
        "mode": row["mode"] or "auto",
        "fallback_to_server": bool(row["fallback_to_server"]),
        "config_encrypted": row["config_encrypted"] or "",
        "meta": meta if isinstance(meta, dict) else {},
        "updated_at": row["updated_at"],
    }


async def save_user_egress(
    user_email: str,
    *,
    mode: str,
    fallback_to_server: bool,
    config_encrypted: str,
    meta: Dict[str, Any],
) -> None:
    """Upsert a user's encrypted BYO egress record."""
    import time
    now = time.time()
    async with get_async_db() as db:
        await db.execute("""
            INSERT INTO user_egress (user_email, mode, fallback_to_server, config_encrypted, meta, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_email) DO UPDATE SET
                mode = excluded.mode,
                fallback_to_server = excluded.fallback_to_server,
                config_encrypted = excluded.config_encrypted,
                meta = excluded.meta,
                updated_at = excluded.updated_at
        """, (
            user_email,
            mode,
            1 if fallback_to_server else 0,
            config_encrypted,
            json.dumps(meta),
            now,
        ))
        await db.commit()


async def delete_user_egress(user_email: str) -> None:
    """Remove a user's stored BYO egress record."""
    async with get_async_db() as db:
        await db.execute("DELETE FROM user_egress WHERE user_email = ?", (user_email,))
        await db.commit()


# ============================================================================
# Format Cache Operations
# ============================================================================

# Stored inside each entry; compared against FORMAT_CACHE_SCHEMA_VERSION on read.
FORMAT_CACHE_SCHEMA_KEY = "format_cache_schema"

async def get_cached_format(original_url: str) -> Optional[Dict[str, Any]]:
    """Get cached format if available and not expired."""
    import time
    now = time.time()
    
    from core.config import FORMAT_CACHE_LIVE_TTL_SECONDS, FORMAT_CACHE_SCHEMA_VERSION

    async with get_async_db() as db:
        cursor = await db.execute(
            "SELECT video_data, expires_at, created_at FROM format_cache WHERE original_url = ?",
            (original_url,)
        )
        row = await cursor.fetchone()

        if not row:
            return None

        # Check if expired
        if row["expires_at"] and now > row["expires_at"]:
            # Expired, delete and return None
            await db.execute("DELETE FROM format_cache WHERE original_url = ?", (original_url,))
            await db.commit()
            logger.info(f"Format cache expired for: {original_url[:60]}...")
            return None

        try:
            data = json.loads(row["video_data"])
        except (json.JSONDecodeError, TypeError) as e:
            logger.error(f"Corrupt format cache entry for {original_url[:60]}: {e}")
            return None

        # Written under an older response shape: a miss, so the next resolve
        # produces the fields this deployment's client renders.
        if data.get(FORMAT_CACHE_SCHEMA_KEY) != FORMAT_CACHE_SCHEMA_VERSION:
            await db.execute("DELETE FROM format_cache WHERE original_url = ?", (original_url,))
            await db.commit()
            logger.info(f"Format cache entry from an older schema discarded: {original_url[:60]}...")
            return None

        # The live TTL is enforced on read as well as write: an entry written
        # with the long VOD TTL (before the writer knew better, or by an old
        # deployment) must not keep serving a live URL whose signed token has
        # already died upstream.
        if data.get("is_live") and row["created_at"] is not None:
            age = now - row["created_at"]
            if age > FORMAT_CACHE_LIVE_TTL_SECONDS:
                await db.execute("DELETE FROM format_cache WHERE original_url = ?", (original_url,))
                await db.commit()
                logger.info(f"Live format cache entry too old ({age:.0f}s), discarded: {original_url[:60]}...")
                return None

        logger.info(f"Format cache HIT for: {original_url[:60]}...")
        return data


async def get_all_cached_formats() -> list:
    """Inspect every format cache entry. Admin panel use."""
    import time
    now = time.time()
    async with get_async_db() as db:
        cursor = await db.execute(
            "SELECT original_url, video_data, expires_at, created_at "
            "FROM format_cache ORDER BY created_at DESC"
        )
        rows = await cursor.fetchall()

    entries = []
    for row in rows:
        try:
            data = json.loads(row["video_data"])
        except (json.JSONDecodeError, TypeError):
            data = {}
        created_at = row["created_at"]
        expires_at = row["expires_at"]
        entries.append({
            "original_url": row["original_url"],
            "title": data.get("title"),
            "is_live": bool(data.get("is_live")),
            "stream_type": data.get("stream_type"),
            "created_at": created_at,
            "expires_at": expires_at,
            "age_seconds": round(now - created_at, 1) if created_at else None,
            "expires_in_seconds": round(expires_at - now, 1) if expires_at else None,
        })
    return entries


async def clear_format_cache() -> int:
    """Drop every format cache entry. Returns how many were removed."""
    async with get_async_db() as db:
        cursor = await db.execute("DELETE FROM format_cache")
        await db.commit()
        return cursor.rowcount


async def cache_format(original_url: str, video_data: Dict[str, Any], ttl_seconds: int = None,
                       *, preserve_expiry: bool = False) -> None:
    """Cache video format with TTL. Default uses FORMAT_CACHE_TTL_SECONDS from config (2 hours).

    Queue metadata writes preserve_expiry so replaying a signed URL does not renew it.
    Live formats default to the much shorter FORMAT_CACHE_LIVE_TTL_SECONDS:
    their playlist URLs carry signed tokens that expire on the CDN's clock,
    and a long-lived cache entry keeps serving the dead URL to every viewer.
    """
    from core.config import (
        FORMAT_CACHE_TTL_SECONDS, FORMAT_CACHE_LIVE_TTL_SECONDS, FORMAT_CACHE_SCHEMA_VERSION,
    )
    video_data = {**video_data, FORMAT_CACHE_SCHEMA_KEY: FORMAT_CACHE_SCHEMA_VERSION}
    if ttl_seconds is None:
        ttl_seconds = (
            FORMAT_CACHE_LIVE_TTL_SECONDS
            if video_data.get("is_live")
            else FORMAT_CACHE_TTL_SECONDS
        )
    import time
    now = time.time()
    expires_at = now + ttl_seconds
    
    async with get_async_db() as db:
        await db.execute("""
            INSERT INTO format_cache (original_url, video_data, expires_at, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(original_url) DO UPDATE SET
                video_data = excluded.video_data,
                expires_at = CASE WHEN ? THEN format_cache.expires_at ELSE excluded.expires_at END,
                created_at = CASE WHEN ? THEN format_cache.created_at ELSE excluded.created_at END
        """, (original_url, json.dumps(video_data), expires_at, now, preserve_expiry, preserve_expiry))
        await db.commit()
    
    logger.info(f"Cached format for: {original_url[:60]}... (expires in {ttl_seconds}s)")


async def cleanup_expired_format_cache() -> int:
    """Clean expired format cache entries. Returns count of cleaned entries."""
    import time
    now = time.time()

    async with get_async_db() as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM format_cache WHERE expires_at < ?", (now,)
        )
        row = await cursor.fetchone()
        count = row[0] if row else 0

        if count > 0:
            await db.execute("DELETE FROM format_cache WHERE expires_at < ?", (now,))
            await db.commit()

        return count


# ============================================================================
# API Token Operations (Browser Extension)
# ============================================================================

def generate_token_id() -> str:
    """Generate a unique API token ID."""
    import secrets
    return f"wt_ext_{secrets.token_urlsafe(32)}"


async def create_token(user_email: str, name: str = "default") -> Dict[str, Any]:
    """Create a new API token for user."""
    import time
    now = time.time()
    token_id = generate_token_id()

    async with get_async_db() as db:
        await db.execute("""
            INSERT INTO api_tokens (id, user_email, name, created_at, last_used_at, revoked, sync_count)
            VALUES (?, ?, ?, ?, ?, 0, 0)
        """, (token_id, user_email, name, now, now))
        await db.commit()

    logger.info(f"Created API token for user: {user_email}")
    return {
        "id": token_id,
        "user_email": user_email,
        "name": name,
        "created_at": now,
        "last_used_at": now,
        "last_sync_at": None,
        "revoked": False,
        "sync_count": 0,
    }


async def get_token(token_id: str) -> Optional[Dict[str, Any]]:
    """Get token by ID."""
    async with get_async_db() as db:
        cursor = await db.execute(
            "SELECT * FROM api_tokens WHERE id = ? AND revoked = 0", (token_id,)
        )
        row = await cursor.fetchone()

        if not row:
            return None

        return {
            "id": row["id"],
            "user_email": row["user_email"],
            "name": row["name"],
            "created_at": row["created_at"],
            "last_used_at": row["last_used_at"],
            "last_sync_at": row["last_sync_at"],
            "revoked": bool(row["revoked"]),
            "sync_count": row["sync_count"],
        }


async def get_user_token(user_email: str) -> Optional[Dict[str, Any]]:
    """Get active token for user (most recent non-revoked)."""
    async with get_async_db() as db:
        cursor = await db.execute(
            """SELECT * FROM api_tokens
               WHERE user_email = ? AND revoked = 0
               ORDER BY created_at DESC LIMIT 1""",
            (user_email,)
        )
        row = await cursor.fetchone()

        if not row:
            return None

        return {
            "id": row["id"],
            "user_email": row["user_email"],
            "name": row["name"],
            "created_at": row["created_at"],
            "last_used_at": row["last_used_at"],
            "last_sync_at": row["last_sync_at"],
            "revoked": bool(row["revoked"]),
            "sync_count": row["sync_count"],
        }


async def validate_token(token_id: str) -> Optional[str]:
    """Validate token and return user_email if valid. Updates last_used_at."""
    import time
    now = time.time()

    async with get_async_db() as db:
        cursor = await db.execute(
            "SELECT user_email FROM api_tokens WHERE id = ? AND revoked = 0",
            (token_id,)
        )
        row = await cursor.fetchone()

        if not row:
            return None

        # Update last_used_at
        await db.execute(
            "UPDATE api_tokens SET last_used_at = ? WHERE id = ?",
            (now, token_id)
        )
        await db.commit()

        return row["user_email"]


async def update_token_sync(token_id: str) -> None:
    """Update token's last_sync_at and increment sync_count."""
    import time
    now = time.time()

    async with get_async_db() as db:
        await db.execute(
            """UPDATE api_tokens
               SET last_sync_at = ?, sync_count = sync_count + 1
               WHERE id = ?""",
            (now, token_id)
        )
        await db.commit()


async def revoke_token(token_id: str) -> bool:
    """Revoke a token. Returns True if token was found and revoked."""
    async with get_async_db() as db:
        cursor = await db.execute(
            "UPDATE api_tokens SET revoked = 1 WHERE id = ? AND revoked = 0",
            (token_id,)
        )
        await db.commit()
        return cursor.rowcount > 0


async def revoke_user_tokens(user_email: str) -> int:
    """Revoke all tokens for a user. Returns count of revoked tokens."""
    async with get_async_db() as db:
        cursor = await db.execute(
            "UPDATE api_tokens SET revoked = 1 WHERE user_email = ? AND revoked = 0",
            (user_email,)
        )
        await db.commit()
        return cursor.rowcount


async def get_or_create_token(user_email: str) -> Dict[str, Any]:
    """Get existing token or create new one for user."""
    token = await get_user_token(user_email)
    if token:
        return token
    return await create_token(user_email)
