"""
YouTube egress routing: server-side VPN / authenticated proxy exit pool,
geo-aware closest-exit selection, automatic geo-block fallback, and per-user
Bring-Your-Own proxy / WireGuard support.

Core invariants:
1. When any exit is configured, YouTube requests NEVER bypass to the hosting
   server's direct IP — even when the submitting user is in the same country
   as the hosting server.
2. Submitting user's IP country selects the exact matching or geographically
   closest configured exit first; geo-blocking or proxy errors automatically
   fall back through the remaining exits (prioritizing any country YouTube
   explicitly reports in `availableCountries`).
3. Stream URLs resolved through an exit are IP-bound by YouTube, so every
   subsequent manifest probe, proxied segment, prewarm, prefetch, and loudness
   measurement for that video rides the same exit.
4. Per-user BYO proxy credentials and WireGuard configs are encrypted at rest
   (Fernet), SSRF-validated against internal/private networks, isolated per
   user, and NEVER returned in cleartext or written to logs.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote, urlparse

import httpx
from cryptography.fernet import Fernet, InvalidToken

from core import config
from services import database, stream_owner
from services.geoip import distance_km, normalize_country_code
from services.http_client import private_client
from services.upstream import UnsafeUpstreamError, _resolve_public_addresses
from services.wireguard import (
    WireGuardConfigError,
    WireproxyManager,
    parse_wireguard_config,
)

logger = logging.getLogger(__name__)

# YouTube page and media hostnames that must route through configured exits.
_YOUTUBE_ROOT_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
    "googlevideo.com",
    "ytimg.com",
    "yt3.ggpht.com",
)

ALLOWED_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})
VALID_USER_EGRESS_MODES = frozenset({"auto", "proxy", "wireguard"})

# Phrases YouTube / yt-dlp emit when a video is blocked in the exit's country.
_GEO_BLOCK_PATTERNS = (
    "not made this video available in your country",
    "blocked it in your country",
    "not available in your country",
    "not available in your location",
    "not available in this country",
    "not available in your region",
    "geo-restricted",
    "geo restricted",
    "geoblocked",
    "geo-blocked",
    "video is not available from your location",
)

# Phrases indicating the exit proxy/VPN itself failed to reach YouTube.
_PROXY_ERROR_PATTERNS = (
    "unable to connect to proxy",
    "cannot connect to proxy",
    "proxyerror",
    "proxy error",
    "socks",
    "tunnel connection failed",
    "connection refused",
    "timed out",
    "timeout",
    "failed to establish a new connection",
    "remote end closed connection",
    "network is unreachable",
    "temporary failure in name resolution",
    "could not resolve proxy",
    "eof occurred in violation of protocol",
    "wireproxy",
)


class EgressValidationError(ValueError):
    """Raised when a user's proxy or WireGuard egress setting is invalid."""


class NoExitAvailableError(RuntimeError):
    """Raised when YouTube egress requires an exit and none is configured."""


@dataclass(frozen=True)
class ExitNode:
    """One configured YouTube egress exit (server-side or per-user BYO)."""
    id: str
    label: str
    country: Optional[str]
    kind: str  # "proxy" | "wireguard"
    proxy_url: Optional[str] = None
    wireguard_config_path: Optional[str] = None
    wireguard_config_inline: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    priority: int = 100
    enabled: bool = True
    is_user_exit: bool = False
    owner_email: Optional[str] = None

    @property
    def coords(self) -> Optional[Tuple[float, float]]:
        if self.lat is not None and self.lon is not None:
            return (self.lat, self.lon)
        return None


@dataclass(frozen=True)
class FailureClassification:
    is_geo_blocked: bool
    is_proxy_error: bool
    available_countries: Tuple[str, ...] = ()
    reason: str = ""


def is_youtube_host(hostname: Optional[str]) -> bool:
    """True for YouTube page, API, and CDN hostnames."""
    if not hostname:
        return False
    host = hostname.strip().lower().rstrip(".")
    for root in _YOUTUBE_ROOT_DOMAINS:
        if host == root or host.endswith("." + root):
            return True
    return False


def is_youtube_url(url: Optional[str]) -> bool:
    """True when `url` targets YouTube or a YouTube media CDN host."""
    if not isinstance(url, str) or not url:
        return False
    try:
        return is_youtube_host(urlparse(url).hostname)
    except ValueError:
        return False


def redact_proxy_url(url: Optional[str]) -> str:
    """Strip any username/password from a proxy URL for logs and UI summaries."""
    if not url:
        return ""
    try:
        parsed = urlparse(url)
    except ValueError:
        return "<invalid-proxy-url>"
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parsed.port}" if parsed.port else ""
    auth = "***@" if (parsed.username or parsed.password) else ""
    return f"{parsed.scheme}://{auth}{host}{port}"


def ytdlp_proxy_url(proxy_url: str) -> str:
    """Use remote DNS (`socks5h://`) for SOCKS5 proxies in yt-dlp."""
    if proxy_url.startswith("socks5://"):
        return "socks5h://" + proxy_url[len("socks5://"):]
    return proxy_url


def httpx_proxy_url(proxy_url: str) -> str:
    """Normalize `socks5h://` to `socks5://` for httpx/httpcore."""
    if proxy_url.startswith("socks5h://"):
        return "socks5://" + proxy_url[len("socks5h://"):]
    return proxy_url


def validate_egress_proxy_url(url: str, *, allow_private_host: bool = False) -> str:
    """Validate scheme, host, port, and public IP for a proxy URL."""
    if not isinstance(url, str):
        raise EgressValidationError("Proxy URL must be a string")
    cleaned = url.strip()
    if not cleaned:
        raise EgressValidationError("Proxy URL is required")
    if len(cleaned) > config.USER_EGRESS_PROXY_MAX_LENGTH:
        raise EgressValidationError("Proxy URL is too long")
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise EgressValidationError("Proxy URL must not contain whitespace or control characters")

    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_PROXY_SCHEMES:
        raise EgressValidationError(
            "Proxy scheme must be http, https, socks5, or socks5h"
        )
    if not parsed.hostname:
        raise EgressValidationError("Proxy URL must include a hostname")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise EgressValidationError("Proxy URL must not contain a path, query, or fragment")

    default_port = 1080 if scheme.startswith("socks5") else (443 if scheme == "https" else 8080)
    try:
        port = parsed.port or default_port
    except ValueError as exc:
        raise EgressValidationError("Invalid proxy port") from exc
    if not (1 <= port <= 65535):
        raise EgressValidationError("Proxy port must be between 1 and 65535")

    if not allow_private_host:
        try:
            _resolve_public_addresses(parsed.hostname, port)
        except UnsafeUpstreamError as exc:
            raise EgressValidationError(f"Proxy host is not allowed: {exc}") from exc

    return cleaned


def classify_ytdlp_failure(
    exc: Optional[BaseException] = None,
    error_text: str = "",
    warnings: Sequence[str] = (),
) -> FailureClassification:
    """Determine whether a yt-dlp failure was a geo-block or exit proxy error."""
    from yt_dlp.utils import GeoRestrictedError

    available_countries: list[str] = []
    is_geo = False

    # Inspect exception chain (DownloadError often wraps GeoRestrictedError in exc_info[1]).
    candidates: list[BaseException] = []
    if exc is not None:
        candidates.append(exc)
        exc_info = getattr(exc, "exc_info", None)
        if isinstance(exc_info, tuple) and len(exc_info) >= 2 and isinstance(exc_info[1], BaseException):
            candidates.append(exc_info[1])
        if getattr(exc, "__cause__", None) is not None:
            candidates.append(exc.__cause__)

    for item in candidates:
        if isinstance(item, GeoRestrictedError):
            is_geo = True
            for code in (getattr(item, "countries", None) or ()):
                norm = normalize_country_code(code)
                if norm and norm not in available_countries:
                    available_countries.append(norm)

    combined = "\n".join(part for part in [error_text, *warnings] if part)
    lowered = combined.lower()

    if not is_geo and any(pat in lowered for pat in _GEO_BLOCK_PATTERNS):
        is_geo = True

    is_proxy = not is_geo and any(pat in lowered for pat in _PROXY_ERROR_PATTERNS)

    return FailureClassification(
        is_geo_blocked=is_geo,
        is_proxy_error=is_proxy,
        available_countries=tuple(available_countries),
        reason=combined.strip()[:240],
    )


# ---------------------------------------------------------------------------
# Encryption at rest for per-user BYO proxy credentials & WireGuard configs
# ---------------------------------------------------------------------------

_cached_fernet: Optional[Fernet] = None
_cached_fernet_source: Optional[str] = None


def _get_fernet() -> Fernet:
    """Return the Fernet cipher for encrypting user egress secrets at rest."""
    global _cached_fernet, _cached_fernet_source

    secret_env = config.USER_EGRESS_SECRET
    key_file = config.USER_EGRESS_KEY_FILE
    source_id = f"env:{secret_env}" if secret_env else f"file:{key_file}"
    if _cached_fernet is not None and _cached_fernet_source == source_id:
        return _cached_fernet

    if secret_env:
        derived = base64.urlsafe_b64encode(hashlib.sha256(secret_env.encode("utf-8")).digest())
        _cached_fernet = Fernet(derived)
        _cached_fernet_source = source_id
        return _cached_fernet

    key_dir = os.path.dirname(key_file)
    if key_dir:
        os.makedirs(key_dir, exist_ok=True)
    if os.path.exists(key_file):
        with open(key_file, "rb") as handle:
            raw_key = handle.read().strip()
    else:
        raw_key = Fernet.generate_key()
        fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, raw_key + b"\n")
        finally:
            os.close(fd)
        logger.info("Generated local encryption key for per-user egress secrets at %s", key_file)

    _cached_fernet = Fernet(raw_key)
    _cached_fernet_source = source_id
    return _cached_fernet


def _encrypt_secrets(payload: dict) -> str:
    return _get_fernet().encrypt(json.dumps(payload).encode("utf-8")).decode("ascii")


def _decrypt_secrets(token: Optional[str]) -> dict:
    if not token:
        return {}
    try:
        raw = _get_fernet().decrypt(token.encode("ascii"))
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except (InvalidToken, ValueError, TypeError) as exc:
        logger.warning("Could not decrypt stored user egress config: %s", exc)
        return {}


def reset_encryption_cache() -> None:
    """Clear the cached Fernet instance (tests)."""
    global _cached_fernet, _cached_fernet_source
    _cached_fernet = None
    _cached_fernet_source = None


# ---------------------------------------------------------------------------
# Egress manager: server exit pool + per-user BYO + pooled HTTP clients
# ---------------------------------------------------------------------------

def _build_sidecar_proxy_url(host: str, port: int, user: str, password: str) -> str:
    if user and password:
        return f"socks5://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"
    return f"socks5://{host}:{port}"


def _parse_server_exits_list(raw_items: Any) -> List[ExitNode]:
    if not isinstance(raw_items, list):
        raise ValueError("YOUTUBE_EXITS must be a JSON array")
    exits: List[ExitNode] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            continue
        if item.get("enabled", True) is False:
            continue
        exit_id = str(item.get("id") or f"exit-{idx + 1}").strip()
        if (not exit_id or exit_id == stream_owner.DIRECT_EXIT_ID
                or exit_id.startswith("user:") or exit_id in seen_ids):
            logger.warning("Skipping invalid or duplicate server exit id: %r", exit_id)
            continue
        kind = str(item.get("kind") or "proxy").strip().lower()
        if kind not in ("proxy", "wireguard"):
            logger.warning("Skipping server exit %s with unknown kind %r", exit_id, kind)
            continue
        country = normalize_country_code(item.get("country"))
        label = str(item.get("label") or (f"{country} ({kind})" if country else exit_id)).strip()[:80]
        proxy_url = str(item.get("proxy_url") or "").strip() or None
        wg_path = str(item.get("wireguard_config_path") or "").strip() or None
        if proxy_url:
            try:
                proxy_url = validate_egress_proxy_url(proxy_url, allow_private_host=True)
            except EgressValidationError as exc:
                logger.warning("Skipping server exit %s with invalid proxy_url: %s", exit_id, exc)
                continue
        elif not (kind == "wireguard" and wg_path):
            logger.warning("Skipping server exit %s: requires proxy_url or wireguard_config_path", exit_id)
            continue

        lat = item.get("lat")
        lon = item.get("lon")
        lat_val = float(lat) if isinstance(lat, (int, float)) else None
        lon_val = float(lon) if isinstance(lon, (int, float)) else None
        priority = int(item.get("priority", 100))

        seen_ids.add(exit_id)
        exits.append(ExitNode(
            id=exit_id,
            label=label,
            country=country,
            kind=kind,
            proxy_url=proxy_url,
            wireguard_config_path=wg_path,
            lat=lat_val,
            lon=lon_val,
            priority=priority,
            enabled=True,
        ))
    return exits


def load_server_exits_from_config() -> List[ExitNode]:
    """Load configured server-side YouTube exits from env/file or VPN sidecars."""
    if config.YOUTUBE_EXITS_FILE:
        try:
            with open(config.YOUTUBE_EXITS_FILE, "r", encoding="utf-8") as handle:
                return _parse_server_exits_list(json.load(handle))
        except Exception as exc:
            logger.error("Failed to load YOUTUBE_EXITS_FILE (%s): %s", config.YOUTUBE_EXITS_FILE, exc)
            return []

    if config.YOUTUBE_EXITS_JSON:
        try:
            return _parse_server_exits_list(json.loads(config.YOUTUBE_EXITS_JSON))
        except Exception as exc:
            logger.error("Failed to parse YOUTUBE_EXITS JSON: %s", exc)
            return []

    if config.YOUTUBE_VPN_ENABLED:
        user, password = config.WG_EXIT_PROXY_USER, config.WG_EXIT_PROXY_PASS
        return [
            ExitNode(
                id="de",
                label="Germany (WireGuard)",
                country="DE",
                kind="wireguard",
                proxy_url=_build_sidecar_proxy_url(
                    config.WG_EXIT_DE_HOST, config.WG_EXIT_DE_PORT, user, password
                ),
                priority=10,
            ),
            ExitNode(
                id="jp",
                label="Japan (WireGuard)",
                country="JP",
                kind="wireguard",
                proxy_url=_build_sidecar_proxy_url(
                    config.WG_EXIT_JP_HOST, config.WG_EXIT_JP_PORT, user, password
                ),
                priority=10,
            ),
        ]

    return []


class EgressManager:
    """Coordinates server exits, per-user BYO exits, and pooled proxy HTTP clients."""

    def __init__(self, wireproxy: Optional[WireproxyManager] = None):
        self._server_exits: List[ExitNode] = load_server_exits_from_config()
        self._require_exit: bool = config.YOUTUBE_REQUIRE_EXIT
        self._wireproxy = wireproxy or WireproxyManager()
        self._http_clients: Dict[str, Tuple[str, httpx.AsyncClient]] = {}
        self._user_cache: Dict[str, Optional[dict]] = {}
        self._health: Dict[str, dict] = {}

    @property
    def require_exit(self) -> bool:
        return self._require_exit

    def configure(
        self,
        server_exits: Optional[Sequence[ExitNode]] = None,
        *,
        require_exit: Optional[bool] = None,
    ) -> None:
        """Replace configured server exits (used at startup and in tests)."""
        if server_exits is not None:
            self._server_exits = [e for e in server_exits if e.enabled]
        if require_exit is not None:
            self._require_exit = require_exit
        self._health.clear()
        self._user_cache.clear()

    def reload_from_env(self) -> None:
        self._server_exits = load_server_exits_from_config()
        self._require_exit = config.YOUTUBE_REQUIRE_EXIT

    def server_exits(self) -> List[ExitNode]:
        return list(self._server_exits)

    def server_exit_by_id(self, exit_id: str) -> Optional[ExitNode]:
        for node in self._server_exits:
            if node.id == exit_id:
                return node
        return None

    def public_server_exits(self) -> List[dict]:
        """Non-sensitive exit metadata safe to show to signed-in users."""
        return [
            {
                "id": node.id,
                "label": node.label,
                "country": node.country,
                "kind": node.kind,
            }
            for node in self._server_exits
        ]

    def log_configuration(self) -> None:
        if self._server_exits:
            summary = ", ".join(
                f"{e.id}({e.country or '?'}, {e.kind})" for e in self._server_exits
            )
            logger.info(
                "YouTube exit routing enabled (%d server exit(s)): %s (%s)",
                len(self._server_exits), summary,
                "exit required" if self.require_exit else "direct playback preferred",
            )
        elif self._require_exit:
            logger.warning(
                "YOUTUBE_REQUIRE_EXIT is enabled but no server exits are configured"
            )
        else:
            logger.info("YouTube server exit pool is empty; direct egress allowed")

    # ----- Per-user BYO egress persistence & validation ---------------------

    async def _load_user_record(self, user_email: Optional[str]) -> Optional[dict]:
        if not user_email or user_email == config.GUEST_IDENTITY:
            return None
        if user_email in self._user_cache:
            return self._user_cache[user_email]
        row = await database.get_user_egress(user_email)
        self._user_cache[user_email] = row
        return row

    async def has_personal_exit(self, user_email: Optional[str]) -> bool:
        node = await self.user_exit_node(user_email)
        return node is not None

    async def user_exit_node(self, user_email: Optional[str]) -> Optional[ExitNode]:
        row = await self._load_user_record(user_email)
        if not row:
            return None
        mode = row.get("mode")
        if mode not in ("proxy", "wireguard"):
            return None
        secrets_data = _decrypt_secrets(row.get("config_encrypted"))
        if mode == "proxy":
            proxy_url = secrets_data.get("proxy_url")
            if not proxy_url:
                return None
            return ExitNode(
                id=f"user:{user_email}",
                label="Personal proxy",
                country=None,
                kind="proxy",
                proxy_url=proxy_url,
                priority=0,
                is_user_exit=True,
                owner_email=user_email,
            )
        if mode == "wireguard":
            wg_conf = secrets_data.get("wireguard_config")
            if not wg_conf:
                return None
            return ExitNode(
                id=f"user:{user_email}",
                label="Personal WireGuard",
                country=None,
                kind="wireguard",
                wireguard_config_inline=wg_conf,
                priority=0,
                is_user_exit=True,
                owner_email=user_email,
            )
        return None

    async def get_user_egress_status(self, user_email: str) -> dict:
        row = await self._load_user_record(user_email)
        if not row:
            return {
                "mode": "auto",
                "fallback_to_server": True,
                "configured": False,
                "has_proxy": False,
                "has_wireguard": False,
                "proxy_display": None,
                "wireguard_endpoint": None,
                "wireguard_address": None,
                "wireguard_public_key_prefix": None,
                "tunnel_status": "idle",
                "updated_at": None,
                "server_exits": self.public_server_exits(),
            }
        meta = row.get("meta") or {}
        mode = row.get("mode") if row.get("mode") in VALID_USER_EGRESS_MODES else "auto"
        has_proxy = bool(meta.get("has_proxy"))
        has_wg = bool(meta.get("has_wireguard"))
        tunnel_status = (
            self._wireproxy.status_of(f"user:{user_email}")
            if mode == "wireguard" and has_wg
            else "idle"
        )
        return {
            "mode": mode,
            "fallback_to_server": bool(row.get("fallback_to_server", True)),
            "configured": (mode == "proxy" and has_proxy) or (mode == "wireguard" and has_wg),
            "has_proxy": has_proxy,
            "has_wireguard": has_wg,
            "proxy_display": meta.get("proxy_display"),
            "wireguard_endpoint": meta.get("wireguard_endpoint"),
            "wireguard_address": meta.get("wireguard_address"),
            "wireguard_public_key_prefix": meta.get("wireguard_public_key_prefix"),
            "tunnel_status": tunnel_status,
            "updated_at": row.get("updated_at"),
            "server_exits": self.public_server_exits(),
        }

    async def update_user_egress(
        self,
        user_email: str,
        *,
        mode: Optional[str] = None,
        fallback_to_server: Optional[bool] = None,
        proxy_url: Optional[str] = None,
        wireguard_config: Optional[str] = None,
    ) -> dict:
        """Validate, encrypt, and persist a user's personal proxy/WireGuard config."""
        existing = await self._load_user_record(user_email) or {}
        secrets_data = _decrypt_secrets(existing.get("config_encrypted"))
        meta = dict(existing.get("meta") or {})

        new_mode = mode if mode is not None else existing.get("mode", "auto")
        if new_mode not in VALID_USER_EGRESS_MODES:
            raise EgressValidationError("Mode must be 'auto', 'proxy', or 'wireguard'")

        new_fallback = (
            bool(fallback_to_server)
            if fallback_to_server is not None
            else bool(existing.get("fallback_to_server", True))
        )

        tunnel_changed = False
        client_changed = False

        if proxy_url is not None:
            cleaned_proxy = await asyncio.to_thread(
                validate_egress_proxy_url, proxy_url, allow_private_host=False
            )
            secrets_data["proxy_url"] = cleaned_proxy
            meta["has_proxy"] = True
            meta["proxy_display"] = redact_proxy_url(cleaned_proxy)
            client_changed = True

        if wireguard_config is not None:
            try:
                parsed_wg = await asyncio.to_thread(
                    parse_wireguard_config,
                    wireguard_config,
                    validate_public_endpoint=True,
                )
            except WireGuardConfigError as exc:
                raise EgressValidationError(str(exc)) from exc
            secrets_data["wireguard_config"] = wireguard_config
            meta["has_wireguard"] = True
            meta["wireguard_endpoint"] = parsed_wg.endpoint_display
            meta["wireguard_address"] = ", ".join(parsed_wg.addresses)
            meta["wireguard_public_key_prefix"] = parsed_wg.public_key_prefix
            tunnel_changed = True
            client_changed = True

        if new_mode == "proxy" and not secrets_data.get("proxy_url"):
            raise EgressValidationError("Provide a proxy URL before switching to proxy mode")
        if new_mode == "wireguard" and not secrets_data.get("wireguard_config"):
            raise EgressValidationError("Upload a WireGuard .conf before switching to WireGuard mode")

        encrypted = _encrypt_secrets(secrets_data) if secrets_data else ""
        await database.save_user_egress(
            user_email,
            mode=new_mode,
            fallback_to_server=new_fallback,
            config_encrypted=encrypted,
            meta=meta,
        )
        self._user_cache.pop(user_email, None)

        exit_id = f"user:{user_email}"
        if tunnel_changed or new_mode != "wireguard":
            await self._wireproxy.stop(exit_id)
        if client_changed or new_mode != existing.get("mode"):
            await self._close_client(exit_id)

        logger.info(
            "Updated personal YouTube egress for %s: mode=%s fallback=%s",
            user_email, new_mode, new_fallback,
        )
        return await self.get_user_egress_status(user_email)

    async def delete_user_egress(self, user_email: str) -> dict:
        """Delete a user's stored personal proxy & WireGuard config and stop tunnels."""
        await database.delete_user_egress(user_email)
        self._user_cache.pop(user_email, None)
        exit_id = f"user:{user_email}"
        await self._wireproxy.stop(exit_id)
        await self._close_client(exit_id)
        logger.info("Cleared personal YouTube egress for %s", user_email)
        return await self.get_user_egress_status(user_email)

    async def test_user_egress(self, user_email: str) -> dict:
        """Test connectivity through the user's configured personal proxy/WireGuard."""
        node = await self.user_exit_node(user_email)
        if node is None:
            raise EgressValidationError("No personal proxy or WireGuard config is active")
        started = time.monotonic()
        try:
            proxy_url = await self.runtime_proxy_url(node)
            async with private_client(
                proxy=httpx_proxy_url(proxy_url),
                follow_redirects=False,
                timeout=httpx.Timeout(config.YOUTUBE_EGRESS_TEST_TIMEOUT_SECONDS),
            ) as client:
                response = await client.get(config.YOUTUBE_EGRESS_TEST_URL)
            latency_ms = round((time.monotonic() - started) * 1000, 1)
            ok = 200 <= response.status_code < 400
            return {
                "ok": ok,
                "status_code": response.status_code,
                "latency_ms": latency_ms,
                "detail": "Connected successfully" if ok else f"Upstream returned HTTP {response.status_code}",
            }
        except Exception as exc:
            latency_ms = round((time.monotonic() - started) * 1000, 1)
            return {
                "ok": False,
                "status_code": None,
                "latency_ms": latency_ms,
                "detail": f"Connection failed: {type(exc).__name__}",
            }

    # ----- Exit planning & geo-aware ordering -------------------------------

    def _is_in_cooldown(self, exit_id: str) -> bool:
        entry = self._health.get(exit_id)
        if not entry or entry.get("healthy", True):
            return False
        failed_at = entry.get("last_failure_at", 0.0)
        return (time.monotonic() - failed_at) < config.YOUTUBE_EXIT_FAILURE_COOLDOWN_SECONDS

    def rank_server_exits(self, client_country: Optional[str]) -> List[ExitNode]:
        """Order server exits by health, exact country match, distance, then priority."""
        norm_country = normalize_country_code(client_country)
        indexed = list(enumerate(self._server_exits))

        def sort_key(pair: Tuple[int, ExitNode]) -> Tuple[int, float, int, int]:
            idx, node = pair
            unhealthy = 1 if self._is_in_cooldown(node.id) else 0
            dist = (
                distance_km(norm_country, node.country, coords_b=node.coords)
                if norm_country
                else 0.0
            )
            return (unhealthy, dist, node.priority, idx)

        indexed.sort(key=sort_key)
        return [node for _idx, node in indexed]

    async def plan_exits(
        self,
        *,
        user_email: Optional[str] = None,
        client_country: Optional[str] = None,
    ) -> List[ExitNode]:
        """Build the ordered list of exits to try for a YouTube request.

        1. If the submitting user has a personal BYO proxy/WireGuard active,
           put it first.
        2. Unless the user explicitly disabled `fallback_to_server`, append
           the server exit pool ordered closest to `client_country`.
        3. Never inserts a direct/unproxied fallback when exits are configured.
        """
        planned: List[ExitNode] = []
        include_server = True

        user_node = await self.user_exit_node(user_email)
        if user_node is not None:
            planned.append(user_node)
            row = await self._load_user_record(user_email)
            if row and not row.get("fallback_to_server", True):
                include_server = False

        if include_server:
            planned.extend(self.rank_server_exits(client_country))

        return planned

    async def video_routes(self, *, user_email: Optional[str],
                           client_country: Optional[str]) -> list[Optional[ExitNode]]:
        """Try the host first for automatic video routing. None means direct."""
        exits = await self.plan_exits(user_email=user_email, client_country=client_country)
        if self.require_exit or (exits and exits[0].is_user_exit):
            return list(exits)
        return [None, *exits]

    async def resolve_exit_by_id(self, exit_id: Optional[str]) -> Optional[ExitNode]:
        if not exit_id:
            return None
        server = self.server_exit_by_id(exit_id)
        if server is not None:
            return server
        if exit_id.startswith("user:"):
            owner = exit_id[len("user:"):]
            return await self.user_exit_node(owner)
        return None

    async def runtime_proxy_url(self, node: ExitNode) -> str:
        """Return the concrete proxy URL for `node`, starting wireproxy if needed."""
        if node.proxy_url:
            if node.is_user_exit:
                # Re-validate user proxy host against DNS rebinding before use.
                await asyncio.to_thread(
                    validate_egress_proxy_url, node.proxy_url, allow_private_host=False
                )
            return node.proxy_url
        if node.kind == "wireguard":
            if node.wireguard_config_inline:
                return await self._wireproxy.ensure_tunnel(
                    node.id,
                    node.wireguard_config_inline,
                    is_user_tunnel=node.is_user_exit,
                    validate_public_endpoint=node.is_user_exit,
                )
            if node.wireguard_config_path:
                with open(node.wireguard_config_path, "r", encoding="utf-8") as handle:
                    raw = handle.read()
                return await self._wireproxy.ensure_tunnel(
                    node.id,
                    raw,
                    is_user_tunnel=False,
                    validate_public_endpoint=False,
                )
        raise RuntimeError(f"Exit {node.id} has no usable proxy or WireGuard configuration")

    def record_exit_result(
        self,
        exit_id: str,
        *,
        ok: bool,
        reason: Optional[str] = None,
    ) -> None:
        now = time.monotonic()
        entry = self._health.setdefault(exit_id, {
            "healthy": True,
            "successes": 0,
            "failures": 0,
            "last_failure_at": 0.0,
            "last_error": None,
        })
        if ok:
            entry["healthy"] = True
            entry["successes"] += 1
            entry["last_error"] = None
        else:
            entry["healthy"] = False
            entry["failures"] += 1
            entry["last_failure_at"] = now
            entry["last_error"] = (reason or "")[:200]

    # ----- Pooled HTTP clients per exit -------------------------------------

    async def get_http_client(self, exit_id: str) -> Optional[httpx.AsyncClient]:
        """Return a pooled httpx.AsyncClient routed through `exit_id`."""
        node = await self.resolve_exit_by_id(exit_id)
        if node is None:
            return None
        proxy_url = httpx_proxy_url(await self.runtime_proxy_url(node))
        existing = self._http_clients.get(exit_id)
        if existing is not None and existing[0] == proxy_url:
            return existing[1]
        if existing is not None:
            await self._close_client(exit_id)

        client = private_client(
            proxy=proxy_url,
            follow_redirects=False,
            timeout=httpx.Timeout(connect=10.0, read=300.0, write=10.0, pool=None),
            limits=httpx.Limits(
                max_connections=config.UPSTREAM_MAX_CONNECTIONS,
                max_keepalive_connections=config.UPSTREAM_MAX_KEEPALIVE_CONNECTIONS,
                keepalive_expiry=config.UPSTREAM_KEEPALIVE_SECONDS),
        )
        # Tag HTTP/HTTPS proxies so services/upstream.py knows httpcore's
        # AsyncHTTPProxy requires the hostname URL for CONNECT + TLS SNI.
        client._wt_http_proxy = proxy_url.startswith(("http://", "https://"))  # type: ignore[attr-defined]
        client._wt_exit_id = exit_id  # type: ignore[attr-defined]
        self._http_clients[exit_id] = (proxy_url, client)
        return client

    async def http_client_for_url(
        self,
        url: str,
        fallback_client: httpx.AsyncClient,
        *,
        exit_id: Optional[str] = None,
        user_email: Optional[str] = None,
        client_country: Optional[str] = None,
    ) -> httpx.AsyncClient:
        """Use the URL's bound route, or the configured pool for unbound YouTube URLs."""
        chosen_id = exit_id or stream_owner.exit_of(url)
        if chosen_id == stream_owner.DIRECT_EXIT_ID:
            if self.require_exit:
                raise NoExitAvailableError("Direct YouTube playback is disabled")
            return fallback_client
        if chosen_id:
            try:
                client = await self.get_http_client(chosen_id)
            except Exception as exc:
                raise NoExitAvailableError("The video's YouTube exit is unavailable") from exc
            if client is not None:
                return client
            raise NoExitAvailableError("The video's YouTube exit is unavailable")

        if is_youtube_url(url):
            planned = await self.plan_exits(
                user_email=user_email,
                client_country=client_country,
            )
            for node in planned:
                try:
                    client = await self.get_http_client(node.id)
                    if client is not None:
                        return client
                except Exception as exc:
                    logger.warning("Could not open HTTP client for exit %s: %s", node.id, exc)
            if planned or self.require_exit:
                raise NoExitAvailableError("No YouTube proxy/VPN exit is available")

        return fallback_client

    async def _close_client(self, exit_id: str) -> None:
        existing = self._http_clients.pop(exit_id, None)
        if existing is not None:
            try:
                await existing[1].aclose()
            except Exception as exc:
                logger.debug("Error closing HTTP client for exit %s: %s", exit_id, exc)

    async def reap_idle_tunnels(self) -> int:
        return await self._wireproxy.reap_idle()

    async def aclose_all(self) -> None:
        for exit_id in list(self._http_clients.keys()):
            await self._close_client(exit_id)
        await self._wireproxy.stop_all()

    def admin_snapshot(self) -> dict:
        """Redacted exit pool status for `/api/admin/overview`."""
        exits_view = []
        for node in self._server_exits:
            health = self._health.get(node.id) or {}
            exits_view.append({
                "id": node.id,
                "label": node.label,
                "country": node.country,
                "kind": node.kind,
                "endpoint": redact_proxy_url(node.proxy_url) if node.proxy_url else (
                    os.path.basename(node.wireguard_config_path) if node.wireguard_config_path else None
                ),
                "healthy": not self._is_in_cooldown(node.id),
                "successes": health.get("successes", 0),
                "failures": health.get("failures", 0),
                "last_error": health.get("last_error"),
            })
        return {
            "enabled": bool(self._server_exits),
            "require_exit": self.require_exit,
            "exits": exits_view,
            "active_user_tunnels": self._wireproxy.active_user_tunnel_count(),
        }


egress = EgressManager()
