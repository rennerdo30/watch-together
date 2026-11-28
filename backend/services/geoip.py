"""
Client IP geolocation and country-distance calculation for smart YouTube exit
routing.

Cloudflare Tunnel supplies `CF-IPCountry` on every HTTP request and WebSocket
upgrade, making country lookup instant and zero-network in production. When
that header is absent (direct reverse proxy, non-Cloudflare deployment, or
local testing with a public client IP), this module falls back to a cached,
short-timeout GeoIP API lookup while never sending private or loopback IPs
off-host.
"""

from __future__ import annotations

import ipaddress
import logging
import math
import time
from collections import OrderedDict
from typing import Mapping, Optional, Tuple

import httpx

from core.config import (
    GEOIP_CACHE_MAX_ENTRIES,
    GEOIP_CACHE_TTL_SECONDS,
    GEOIP_LOOKUP_URL,
    GEOIP_TIMEOUT_SECONDS,
)
from services.upstream import _is_public_ip

logger = logging.getLogger(__name__)

# Special Cloudflare country codes that do not represent a real country.
_NON_GEO_COUNTRY_CODES = frozenset({"XX", "T1", "A1", "A2"})

# Approximate geographic centroids (latitude, longitude in degrees) for ISO
# 3166-1 alpha-2 country codes so any user location can be matched to the
# closest configured exit without needing an external geocoding database.
COUNTRY_CENTROIDS: dict[str, Tuple[float, float]] = {
    # Europe
    "AL": (41.15, 20.17), "AD": (42.55, 1.60), "AT": (47.52, 14.55),
    "BY": (53.71, 27.95), "BE": (50.50, 4.47), "BA": (43.92, 17.68),
    "BG": (42.73, 25.49), "HR": (45.10, 15.20), "CY": (35.13, 33.43),
    "CZ": (49.82, 15.47), "DK": (56.26, 9.50), "EE": (58.60, 25.01),
    "FI": (61.92, 25.75), "FR": (46.23, 2.21), "DE": (51.17, 10.45),
    "GR": (39.07, 21.82), "HU": (47.16, 19.50), "IS": (64.96, -19.02),
    "IE": (53.14, -7.69), "IT": (41.87, 12.57), "LV": (56.88, 24.60),
    "LI": (47.17, 9.56), "LT": (55.17, 23.88), "LU": (49.82, 6.13),
    "MT": (35.94, 14.38), "MD": (47.41, 28.37), "MC": (43.75, 7.41),
    "ME": (42.71, 19.37), "NL": (52.13, 5.29), "MK": (41.61, 21.75),
    "NO": (60.47, 8.47), "PL": (51.92, 19.15), "PT": (39.40, -8.22),
    "RO": (45.94, 24.97), "RU": (61.52, 105.32), "RS": (44.02, 21.01),
    "SK": (48.67, 19.70), "SI": (46.15, 15.00), "ES": (40.46, -3.75),
    "SE": (60.13, 18.64), "CH": (46.82, 8.23), "UA": (48.38, 31.17),
    "GB": (55.38, -3.44),
    # Asia-Pacific
    "AU": (-25.27, 133.78), "BD": (23.68, 90.36), "BN": (4.54, 114.73),
    "KH": (12.57, 104.99), "CN": (35.86, 104.20), "HK": (22.40, 114.11),
    "IN": (20.59, 78.96), "ID": (-0.79, 113.92), "JP": (36.20, 138.25),
    "KZ": (48.02, 66.92), "KR": (35.91, 127.77), "LA": (19.86, 102.50),
    "MO": (22.20, 113.54), "MY": (4.21, 101.98), "MN": (46.86, 103.85),
    "MM": (21.91, 95.96), "NP": (28.39, 84.12), "NZ": (-40.90, 174.89),
    "PK": (30.38, 69.35), "PH": (12.88, 121.77), "SG": (1.35, 103.82),
    "LK": (7.87, 80.77), "TW": (23.70, 120.96), "TH": (15.87, 100.99),
    "UZ": (41.38, 64.59), "VN": (14.06, 108.28),
    # Americas
    "AR": (-38.42, -63.62), "BO": (-16.29, -63.59), "BR": (-14.24, -51.93),
    "CA": (56.13, -106.35), "CL": (-35.68, -71.54), "CO": (4.57, -74.30),
    "CR": (9.75, -83.75), "DO": (18.74, -70.16), "EC": (-1.83, -78.18),
    "SV": (13.79, -88.90), "GT": (15.78, -90.23), "HN": (15.20, -86.24),
    "JM": (18.11, -77.30), "MX": (23.63, -102.55), "NI": (12.87, -85.21),
    "PA": (8.54, -80.78), "PY": (-23.44, -58.44), "PE": (-9.19, -75.02),
    "PR": (18.22, -66.59), "US": (37.09, -95.71), "UY": (-32.52, -55.77),
    "VE": (6.42, -66.59),
    # Middle East & Africa
    "DZ": (28.03, 1.66), "BH": (26.07, 50.56), "EG": (26.82, 30.80),
    "ET": (9.15, 40.49), "GE": (42.32, 43.36), "GH": (7.95, -1.02),
    "IL": (31.05, 34.85), "IQ": (33.22, 43.68), "JO": (30.59, 36.24),
    "KE": (-0.02, 37.91), "KW": (29.31, 47.48), "LB": (33.85, 35.86),
    "MA": (31.79, -7.09), "NG": (9.08, 8.68), "OM": (21.47, 55.98),
    "QA": (25.35, 51.18), "SA": (23.89, 45.08), "ZA": (-30.56, 22.94),
    "TN": (33.89, 9.54), "TR": (38.96, 35.24), "AE": (23.42, 53.85),
    "AM": (40.07, 45.04), "AZ": (40.14, 47.58),
}


def normalize_country_code(code: Optional[str]) -> Optional[str]:
    """Return an uppercase ISO-2 country code, or None when invalid/non-geo."""
    if not isinstance(code, str):
        return None
    cleaned = code.strip().upper()
    if len(cleaned) != 2 or not cleaned.isascii() or not cleaned.isalpha():
        return None
    if cleaned in _NON_GEO_COUNTRY_CODES:
        return None
    return cleaned


def country_coords(country: Optional[str]) -> Optional[Tuple[float, float]]:
    """Return (lat, lon) centroid for a country code, if known."""
    code = normalize_country_code(country)
    return COUNTRY_CENTROIDS.get(code) if code else None


def haversine_km(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    """Great-circle distance in kilometers between two (lat, lon) pairs."""
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * 6371.0 * math.asin(min(1.0, math.sqrt(h)))


def distance_km(
    country_a: Optional[str],
    country_b: Optional[str],
    *,
    coords_b: Optional[Tuple[float, float]] = None,
) -> float:
    """Geographic distance between a user's country and an exit location.

    An exact ISO-2 match always returns 0.0 so a matching regional exit always
    wins even when a neighbouring exit has explicit city coordinates.
    """
    norm_a = normalize_country_code(country_a)
    norm_b = normalize_country_code(country_b)
    if norm_a and norm_b and norm_a == norm_b:
        return 0.0
    pos_a = country_coords(norm_a)
    pos_b = coords_b if coords_b is not None else country_coords(norm_b)
    if pos_a is None or pos_b is None:
        return float("inf")
    return haversine_km(pos_a, pos_b)


def _header(headers: Mapping[str, str], name: str) -> Optional[str]:
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target and value:
            return value
    return None


def _valid_ip(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    candidate = raw.strip()
    if candidate.startswith("[") and "]" in candidate:
        candidate = candidate[1:candidate.index("]")]
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def extract_client_country_header(headers: Mapping[str, str]) -> Optional[str]:
    """Read Cloudflare's verified edge country header when present."""
    return normalize_country_code(_header(headers, "cf-ipcountry"))


def extract_client_ip(headers: Mapping[str, str], direct_host: Optional[str] = None) -> Optional[str]:
    """Return the client's IP address, preferring Cloudflare/proxy headers.

    When multiple addresses appear in `X-Forwarded-For`, the first public IP
    wins so internal reverse-proxy hops (nginx, docker bridge) do not mask the
    viewer's real address.
    """
    cf_ip = _valid_ip(_header(headers, "cf-connecting-ip"))
    if cf_ip:
        return cf_ip

    xff = _header(headers, "x-forwarded-for")
    if xff:
        first_valid = None
        for part in xff.split(","):
            ip = _valid_ip(part)
            if not ip:
                continue
            if first_valid is None:
                first_valid = ip
            if _is_public_ip(ip):
                return ip
        if first_valid:
            return first_valid

    real_ip = _valid_ip(_header(headers, "x-real-ip"))
    if real_ip:
        return real_ip

    return _valid_ip(direct_host)


class GeoIPLookup:
    """Cached, short-timeout IP -> ISO-2 country lookup."""

    def __init__(
        self,
        *,
        url_template: str = GEOIP_LOOKUP_URL,
        timeout: float = GEOIP_TIMEOUT_SECONDS,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self._url_template = url_template
        self._timeout = timeout
        self._transport = transport
        self._client: Optional[httpx.AsyncClient] = None
        self._cache: "OrderedDict[str, Tuple[Optional[str], float]]" = OrderedDict()

    def configure(
        self,
        *,
        url_template: Optional[str] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        if url_template is not None:
            self._url_template = url_template
        self._transport = transport
        self._client = None
        self._cache.clear()

    def clear_cache(self) -> None:
        self._cache.clear()

    async def aclose(self) -> None:
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception as exc:
                logger.debug("GeoIP client close error: %s", exc)
            finally:
                self._client = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=False,
                transport=self._transport,
            )
        return self._client

    def _get_cached(self, ip: str) -> Tuple[bool, Optional[str]]:
        entry = self._cache.get(ip)
        if entry is None:
            return False, None
        country, cached_at = entry
        if time.time() - cached_at > GEOIP_CACHE_TTL_SECONDS:
            self._cache.pop(ip, None)
            return False, None
        self._cache.move_to_end(ip)
        return True, country

    def _put_cached(self, ip: str, country: Optional[str]) -> None:
        self._cache[ip] = (country, time.time())
        self._cache.move_to_end(ip)
        while len(self._cache) > GEOIP_CACHE_MAX_ENTRIES:
            self._cache.popitem(last=False)

    async def lookup_ip(self, ip: Optional[str]) -> Optional[str]:
        """Resolve a public IP address to an ISO-2 country code."""
        valid = _valid_ip(ip)
        if not valid or not _is_public_ip(valid):
            return None
        hit, cached = self._get_cached(valid)
        if hit:
            return cached
        if not self._url_template:
            return None
        url = self._url_template.replace("{ip}", valid)
        country: Optional[str] = None
        try:
            response = await self._http().get(url)
            if response.status_code == 200:
                payload = response.json()
                if isinstance(payload, dict):
                    raw = (
                        payload.get("country")
                        or payload.get("country_code")
                        or payload.get("countryCode")
                    )
                    country = normalize_country_code(raw)
        except Exception as exc:
            logger.debug("GeoIP lookup failed for %s: %s", valid, exc)
            return None
        self._put_cached(valid, country)
        return country

    async def country_from_headers(
        self,
        headers: Mapping[str, str],
        direct_host: Optional[str] = None,
    ) -> Optional[str]:
        """Determine the submitting client's country from headers or IP lookup."""
        from_header = extract_client_country_header(headers)
        if from_header:
            return from_header
        ip = extract_client_ip(headers, direct_host)
        if not ip:
            return None
        return await self.lookup_ip(ip)

    async def country_from_request(self, request) -> Optional[str]:
        """Determine the submitting client's country from a FastAPI Request or WebSocket."""
        if request is None:
            return None
        direct_host = request.client.host if getattr(request, "client", None) else None
        return await self.country_from_headers(request.headers, direct_host)


geoip = GeoIPLookup()
