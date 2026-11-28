"""
Strict WireGuard configuration validation and supervised userspace `wireproxy`
tunnel management.

Why `wireproxy`:
- Runs completely in userspace (wireguard-go + gVisor netstack), so it needs
  no root privileges, no CAP_NET_ADMIN, no /dev/net/tun, and makes zero host
  routing table changes.
- Exposes an authenticated local SOCKS5 proxy per tunnel, cleanly consumed by
  both yt-dlp and httpx (with `socksio`).

Security invariants for user-uploaded configs:
1. Allowlist-only INI parsing: only `[Interface]` and `[Peer]` (one each) and
   a tight set of keys. `PreUp`/`PostUp`/`PreDown`/`PostDown`/`Table`/
   `SaveConfig`/`FwMark`/`WGConfig`/tunnel sections are rejected outright.
2. Environment variable expansion (`$VAR`) supported by wireproxy is blocked
   by rejecting `$` in any field and validating key formats strictly.
3. Endpoint SSRF protection: user WireGuard endpoints must resolve strictly to
   public IP addresses (no localhost, RFC1918, Docker bridge, link-local, or
   cloud metadata) and are pinned to their validated IP when rendered.
4. Secret hygiene: validation errors never echo private/preshared keys, and
   runtime wireproxy configs are written to RAM-backed `/dev/shm` scratch dirs
   (mode 0700/0600) and removed when the tunnel stops.
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import logging
import os
import secrets
import shutil
import socket
import tempfile
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from core.config import (
    COOKIE_FILE_MODE,
    COOKIE_SCRATCH_DIR,
    USER_WG_ADVERTISE_HOST,
    USER_WG_BIND_HOST,
    USER_WG_IDLE_TTL_SECONDS,
    USER_WG_MAX_ACTIVE_TUNNELS,
    USER_WG_MAX_BYTES,
    USER_WG_STARTUP_TIMEOUT_SECONDS,
    WIREPROXY_BINARY,
)
from services.upstream import UnsafeUpstreamError, _resolve_public_addresses

logger = logging.getLogger(__name__)

_ALLOWED_INTERFACE_KEYS = frozenset({"privatekey", "address", "dns", "mtu"})
_ALLOWED_PEER_KEYS = frozenset({
    "publickey",
    "presharedkey",
    "endpoint",
    "allowedips",
    "persistentkeepalive",
})
_FORBIDDEN_KEYS = frozenset({
    "preup", "postup", "predown", "postdown", "table", "saveconfig",
    "fwmark", "listenport", "wgconfig", "checkalive", "checkaliveinterval",
})


class WireGuardConfigError(ValueError):
    """Raised when a WireGuard configuration is malformed or unsafe."""


@dataclass(frozen=True)
class ParsedWireGuardConfig:
    """Validated, normalized WireGuard configuration ready for wireproxy."""
    private_key: str
    addresses: Tuple[str, ...]
    dns: Tuple[str, ...]
    mtu: Optional[int]
    public_key: str
    preshared_key: Optional[str]
    endpoint_host: str
    endpoint_port: int
    endpoint_ip: str
    allowed_ips: Tuple[str, ...]
    persistent_keepalive: int

    @property
    def endpoint_display(self) -> str:
        if ":" in self.endpoint_host:
            return f"[{self.endpoint_host}]:{self.endpoint_port}"
        return f"{self.endpoint_host}:{self.endpoint_port}"

    @property
    def public_key_prefix(self) -> str:
        return f"{self.public_key[:8]}…"


def _validate_wg_key(value: str, field_name: str) -> str:
    """WireGuard keys are 32 raw bytes encoded as 44-char standard base64."""
    cleaned = value.strip()
    if "$" in cleaned or len(cleaned) != 44:
        raise WireGuardConfigError(f"Invalid WireGuard {field_name} format")
    try:
        raw = base64.b64decode(cleaned, validate=True)
    except Exception as exc:
        raise WireGuardConfigError(f"Invalid WireGuard {field_name} encoding") from exc
    if len(raw) != 32:
        raise WireGuardConfigError(f"Invalid WireGuard {field_name} length")
    return cleaned


def _normalize_interface_addresses(value: str) -> Tuple[str, ...]:
    """Normalize interface addresses to host prefixes (/32 or /128) for wireproxy."""
    if "$" in value:
        raise WireGuardConfigError("Invalid Address value")
    addresses: list[str] = []
    for raw_part in value.split(","):
        part = raw_part.strip()
        if not part:
            continue
        try:
            iface = ipaddress.ip_interface(part)
        except ValueError as exc:
            raise WireGuardConfigError(f"Invalid interface Address: {part}") from exc
        if iface.ip.is_unspecified or iface.ip.is_multicast or iface.ip.is_loopback:
            raise WireGuardConfigError("Interface Address must be a unicast tunnel IP")
        prefix = 128 if iface.version == 6 else 32
        normalized = f"{iface.ip}/{prefix}"
        if normalized not in addresses:
            addresses.append(normalized)
    if not addresses or len(addresses) > 4:
        raise WireGuardConfigError("WireGuard config must specify 1 to 4 valid Address entries")
    return tuple(addresses)


def _validate_dns(value: str) -> Tuple[str, ...]:
    """Validate optional DNS servers used inside the WireGuard tunnel."""
    if "$" in value:
        raise WireGuardConfigError("Invalid DNS value")
    servers: list[str] = []
    for raw_part in value.split(","):
        part = raw_part.strip()
        if not part:
            continue
        try:
            addr = ipaddress.ip_address(part)
        except ValueError as exc:
            raise WireGuardConfigError(f"Invalid DNS IP address: {part}") from exc
        if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
            raise WireGuardConfigError(f"Disallowed DNS IP address: {part}")
        servers.append(str(addr))
    if len(servers) > 4:
        raise WireGuardConfigError("Too many DNS servers (maximum 4)")
    return tuple(servers)


def _validate_allowed_ips(value: str) -> Tuple[str, ...]:
    if "$" in value:
        raise WireGuardConfigError("Invalid AllowedIPs value")
    cidrs: list[str] = []
    for raw_part in value.split(","):
        part = raw_part.strip()
        if not part:
            continue
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError as exc:
            raise WireGuardConfigError(f"Invalid AllowedIPs CIDR: {part}") from exc
        cidrs.append(str(net))
    if not cidrs:
        raise WireGuardConfigError("AllowedIPs must not be empty")
    return tuple(cidrs)


def _split_endpoint(value: str) -> Tuple[str, int]:
    cleaned = value.strip()
    if not cleaned or "$" in cleaned or any(ch.isspace() for ch in cleaned):
        raise WireGuardConfigError("Invalid Peer Endpoint")
    if cleaned.startswith("["):
        end_bracket = cleaned.find("]")
        if end_bracket == -1 or end_bracket + 2 > len(cleaned) or cleaned[end_bracket + 1] != ":":
            raise WireGuardConfigError("Invalid IPv6 Peer Endpoint")
        host = cleaned[1:end_bracket]
        port_str = cleaned[end_bracket + 2:]
    else:
        if ":" not in cleaned:
            raise WireGuardConfigError("Peer Endpoint must be host:port")
        host, port_str = cleaned.rsplit(":", 1)
    if not host or len(host) > 255:
        raise WireGuardConfigError("Invalid Peer Endpoint hostname")
    try:
        port = int(port_str)
    except ValueError as exc:
        raise WireGuardConfigError("Invalid Peer Endpoint port") from exc
    if not (1 <= port <= 65535):
        raise WireGuardConfigError("Peer Endpoint port must be between 1 and 65535")
    return host, port


def parse_wireguard_config(
    raw: str,
    *,
    validate_public_endpoint: bool = True,
) -> ParsedWireGuardConfig:
    """Strictly parse and validate a standard WireGuard `.conf` file."""
    if not isinstance(raw, str) or not raw.strip():
        raise WireGuardConfigError("WireGuard configuration is empty")
    encoded = raw.encode("utf-8", errors="strict")
    if len(encoded) > USER_WG_MAX_BYTES:
        raise WireGuardConfigError(
            f"WireGuard configuration exceeds {USER_WG_MAX_BYTES} byte limit"
        )
    if "\x00" in raw:
        raise WireGuardConfigError("WireGuard configuration contains invalid bytes")

    interface: Dict[str, str] = {}
    peer: Dict[str, str] = {}
    section: Optional[str] = None
    seen_sections: set[str] = set()

    for line_no, raw_line in enumerate(raw.splitlines(), start=1):
        # Strip inline comments (WireGuard base64 keys never contain `#`).
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            sec_name = line[1:-1].strip()
            sec_lower = sec_name.lower()
            if sec_lower not in ("interface", "peer"):
                raise WireGuardConfigError(
                    f"Disallowed section [{sec_name}] on line {line_no}; "
                    "only [Interface] and [Peer] are supported"
                )
            if sec_lower in seen_sections:
                raise WireGuardConfigError(
                    f"Duplicate [{sec_name}] section on line {line_no}; "
                    "exactly one [Interface] and one [Peer] are allowed"
                )
            seen_sections.add(sec_lower)
            section = sec_lower
            continue

        if section is None:
            raise WireGuardConfigError(f"Setting outside [Interface]/[Peer] on line {line_no}")
        if "=" not in line:
            raise WireGuardConfigError(f"Malformed line {line_no} in WireGuard configuration")

        key, value = line.split("=", 1)
        lkey = key.strip().lower()
        val = value.strip()

        if lkey in _FORBIDDEN_KEYS:
            raise WireGuardConfigError(
                f"Disallowed WireGuard directive '{key.strip()}' on line {line_no}"
            )
        if section == "interface":
            if lkey not in _ALLOWED_INTERFACE_KEYS:
                raise WireGuardConfigError(
                    f"Unsupported [Interface] directive '{key.strip()}' on line {line_no}"
                )
            interface[lkey] = val
        else:
            if lkey not in _ALLOWED_PEER_KEYS:
                raise WireGuardConfigError(
                    f"Unsupported [Peer] directive '{key.strip()}' on line {line_no}"
                )
            peer[lkey] = val

    if "interface" not in seen_sections or "peer" not in seen_sections:
        raise WireGuardConfigError("WireGuard configuration must contain both [Interface] and [Peer]")

    if "privatekey" not in interface:
        raise WireGuardConfigError("[Interface] PrivateKey is required")
    if "address" not in interface:
        raise WireGuardConfigError("[Interface] Address is required")
    if "publickey" not in peer:
        raise WireGuardConfigError("[Peer] PublicKey is required")
    if "endpoint" not in peer:
        raise WireGuardConfigError("[Peer] Endpoint is required")

    private_key = _validate_wg_key(interface["privatekey"], "PrivateKey")
    addresses = _normalize_interface_addresses(interface["address"])
    dns = _validate_dns(interface["dns"]) if interface.get("dns") else ("1.1.1.1",)

    mtu: Optional[int] = None
    if interface.get("mtu"):
        if "$" in interface["mtu"]:
            raise WireGuardConfigError("Invalid MTU value")
        try:
            mtu = int(interface["mtu"])
        except ValueError as exc:
            raise WireGuardConfigError("MTU must be an integer") from exc
        if not (1280 <= mtu <= 1500):
            raise WireGuardConfigError("MTU must be between 1280 and 1500")

    public_key = _validate_wg_key(peer["publickey"], "PublicKey")
    preshared_key = (
        _validate_wg_key(peer["presharedkey"], "PresharedKey")
        if peer.get("presharedkey")
        else None
    )

    endpoint_host, endpoint_port = _split_endpoint(peer["endpoint"])
    if validate_public_endpoint:
        try:
            public_ips = _resolve_public_addresses(endpoint_host, endpoint_port)
        except UnsafeUpstreamError as exc:
            raise WireGuardConfigError(
                f"WireGuard Endpoint is not allowed: {exc}"
            ) from exc
        endpoint_ip = public_ips[0]
    else:
        endpoint_ip = endpoint_host

    allowed_ips = (
        _validate_allowed_ips(peer["allowedips"])
        if peer.get("allowedips")
        else ("0.0.0.0/0", "::/0")
    )

    keepalive = 25
    if peer.get("persistentkeepalive"):
        if "$" in peer["persistentkeepalive"]:
            raise WireGuardConfigError("Invalid PersistentKeepalive value")
        try:
            keepalive = int(peer["persistentkeepalive"])
        except ValueError as exc:
            raise WireGuardConfigError("PersistentKeepalive must be an integer") from exc
        if not (0 <= keepalive <= 300):
            raise WireGuardConfigError("PersistentKeepalive must be between 0 and 300")

    return ParsedWireGuardConfig(
        private_key=private_key,
        addresses=addresses,
        dns=dns,
        mtu=mtu,
        public_key=public_key,
        preshared_key=preshared_key,
        endpoint_host=endpoint_host,
        endpoint_port=endpoint_port,
        endpoint_ip=endpoint_ip,
        allowed_ips=allowed_ips,
        persistent_keepalive=keepalive,
    )


def render_wireproxy_config(
    parsed: ParsedWireGuardConfig,
    *,
    bind_address: str,
    username: str,
    password: str,
    pin_endpoint_ip: bool = True,
) -> str:
    """Render a sanitized `wireproxy` config from a validated ParsedWireGuardConfig."""
    endpoint_target = parsed.endpoint_ip if pin_endpoint_ip else parsed.endpoint_host
    if ":" in endpoint_target:
        endpoint = f"[{endpoint_target}]:{parsed.endpoint_port}"
    else:
        endpoint = f"{endpoint_target}:{parsed.endpoint_port}"

    lines = [
        "[Interface]",
        f"PrivateKey = {parsed.private_key}",
        f"Address = {', '.join(parsed.addresses)}",
        f"DNS = {', '.join(parsed.dns)}",
    ]
    if parsed.mtu is not None:
        lines.append(f"MTU = {parsed.mtu}")
    lines.extend([
        "",
        "[Peer]",
        f"PublicKey = {parsed.public_key}",
    ])
    if parsed.preshared_key:
        lines.append(f"PresharedKey = {parsed.preshared_key}")
    lines.extend([
        f"Endpoint = {endpoint}",
        f"AllowedIPs = {', '.join(parsed.allowed_ips)}",
        f"PersistentKeepalive = {parsed.persistent_keepalive}",
        "",
        "[Socks5]",
        f"BindAddress = {bind_address}",
        f"Username = {username}",
        f"Password = {password}",
        "",
    ])
    return "\n".join(lines)


def _pick_ephemeral_port(bind_host: str) -> int:
    family = socket.AF_INET6 if ":" in bind_host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.bind((bind_host, 0))
        return int(sock.getsockname()[1])


async def _wait_for_port(host: str, port: int, timeout: float, proc: asyncio.subprocess.Process) -> None:
    deadline = time.monotonic() + timeout
    connect_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    while time.monotonic() < deadline:
        if proc.returncode is not None:
            stderr = ""
            if proc.stderr:
                try:
                    stderr = (await proc.stderr.read()).decode("utf-8", "replace").strip()[:300]
                except Exception:
                    pass
            raise RuntimeError(f"wireproxy exited early (code {proc.returncode}): {stderr}")
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(connect_host, port), timeout=0.5
            )
            writer.close()
            await writer.wait_closed()
            return
        except OSError:
            await asyncio.sleep(0.08)
    raise RuntimeError(f"wireproxy did not open SOCKS5 port {port} within {timeout}s")


@dataclass
class _RunningTunnel:
    key: str
    config_hash: str
    process: asyncio.subprocess.Process
    scratch_dir: str
    proxy_url: str
    port: int
    last_used_at: float
    is_user_tunnel: bool


class WireproxyManager:
    """Supervises on-demand userspace `wireproxy` subprocesses."""

    def __init__(
        self,
        *,
        binary: str = WIREPROXY_BINARY,
        bind_host: str = USER_WG_BIND_HOST,
        advertise_host: str = USER_WG_ADVERTISE_HOST,
        max_user_tunnels: int = USER_WG_MAX_ACTIVE_TUNNELS,
        idle_ttl_seconds: float = USER_WG_IDLE_TTL_SECONDS,
    ):
        self._binary = binary
        self._bind_host = bind_host
        self._advertise_host = advertise_host
        self._max_user_tunnels = max_user_tunnels
        self._idle_ttl_seconds = idle_ttl_seconds
        self._tunnels: "OrderedDict[str, _RunningTunnel]" = OrderedDict()
        self._locks: Dict[str, asyncio.Lock] = {}

    def status_of(self, key: str) -> str:
        tunnel = self._tunnels.get(key)
        if tunnel is None:
            return "idle"
        if tunnel.process.returncode is not None:
            return "error"
        return "running"

    def active_user_tunnel_count(self) -> int:
        return sum(
            1 for t in self._tunnels.values()
            if t.is_user_tunnel and t.process.returncode is None
        )

    async def ensure_tunnel(
        self,
        key: str,
        raw_config: str,
        *,
        is_user_tunnel: bool = True,
        validate_public_endpoint: bool = True,
    ) -> str:
        """Start (or reuse) a wireproxy SOCKS5 tunnel for `key` and return its proxy URL."""
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            import hashlib
            config_hash = hashlib.sha256(raw_config.encode("utf-8")).hexdigest()
            existing = self._tunnels.get(key)
            if (
                existing is not None
                and existing.config_hash == config_hash
                and existing.process.returncode is None
            ):
                existing.last_used_at = time.monotonic()
                self._tunnels.move_to_end(key)
                return existing.proxy_url

            if existing is not None:
                await self._terminate_tunnel(existing)
                self._tunnels.pop(key, None)

            if is_user_tunnel:
                await self._evict_if_full()

            if not shutil.which(self._binary):
                raise RuntimeError(
                    f"WireGuard runtime '{self._binary}' is not installed on this server"
                )

            parsed = await asyncio.to_thread(
                parse_wireguard_config,
                raw_config,
                validate_public_endpoint=validate_public_endpoint,
            )

            bind_host = self._bind_host or "127.0.0.1"
            advertise_host = self._advertise_host or "127.0.0.1"
            port = _pick_ephemeral_port(bind_host)
            username = secrets.token_hex(12)
            password = secrets.token_hex(24)

            bind_addr = f"[{bind_host}]:{port}" if ":" in bind_host else f"{bind_host}:{port}"
            adv_host = f"[{advertise_host}]" if ":" in advertise_host else advertise_host

            rendered = render_wireproxy_config(
                parsed,
                bind_address=bind_addr,
                username=username,
                password=password,
                pin_endpoint_ip=validate_public_endpoint,
            )

            scratch_dir = tempfile.mkdtemp(prefix="wt-wg-", dir=COOKIE_SCRATCH_DIR)
            os.chmod(scratch_dir, 0o700)
            conf_path = os.path.join(scratch_dir, "wireproxy.conf")
            fd = os.open(conf_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, COOKIE_FILE_MODE)
            try:
                os.write(fd, rendered.encode("utf-8"))
            finally:
                os.close(fd)

            proc = await asyncio.create_subprocess_exec(
                self._binary, "-c", conf_path, "-s",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                await _wait_for_port(
                    bind_host, port, USER_WG_STARTUP_TIMEOUT_SECONDS, proc
                )
            except Exception:
                await self._terminate_process(proc)
                shutil.rmtree(scratch_dir, ignore_errors=True)
                raise

            proxy_url = f"socks5://{username}:{password}@{adv_host}:{port}"
            tunnel = _RunningTunnel(
                key=key,
                config_hash=config_hash,
                process=proc,
                scratch_dir=scratch_dir,
                proxy_url=proxy_url,
                port=port,
                last_used_at=time.monotonic(),
                is_user_tunnel=is_user_tunnel,
            )
            self._tunnels[key] = tunnel
            self._tunnels.move_to_end(key)
            logger.info(
                "Started wireproxy tunnel %s (endpoint=%s, port=%d)",
                key, parsed.endpoint_display, port,
            )
            return proxy_url

    async def _evict_if_full(self) -> None:
        user_keys = [k for k, t in self._tunnels.items() if t.is_user_tunnel]
        while len(user_keys) >= self._max_user_tunnels:
            oldest_key = user_keys.pop(0)
            oldest = self._tunnels.pop(oldest_key, None)
            if oldest is not None:
                logger.info("Evicting least-recently-used user WireGuard tunnel %s", oldest_key)
                await self._terminate_tunnel(oldest)

    async def stop(self, key: str) -> None:
        tunnel = self._tunnels.pop(key, None)
        if tunnel is not None:
            await self._terminate_tunnel(tunnel)

    async def reap_idle(self) -> int:
        now = time.monotonic()
        reaped = 0
        for key, tunnel in list(self._tunnels.items()):
            if not tunnel.is_user_tunnel:
                continue
            dead = tunnel.process.returncode is not None
            idle = (now - tunnel.last_used_at) > self._idle_ttl_seconds
            if dead or idle:
                self._tunnels.pop(key, None)
                await self._terminate_tunnel(tunnel)
                reaped += 1
        if reaped:
            logger.info("Reaped %d idle/stopped user WireGuard tunnel(s)", reaped)
        return reaped

    async def stop_all(self) -> None:
        for key in list(self._tunnels.keys()):
            tunnel = self._tunnels.pop(key, None)
            if tunnel is not None:
                await self._terminate_tunnel(tunnel)

    @staticmethod
    async def _terminate_process(proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
            except ProcessLookupError:
                pass

    async def _terminate_tunnel(self, tunnel: _RunningTunnel) -> None:
        await self._terminate_process(tunnel.process)
        shutil.rmtree(tunnel.scratch_dir, ignore_errors=True)
        logger.info("Stopped wireproxy tunnel %s", tunnel.key)
