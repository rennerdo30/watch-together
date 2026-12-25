"""
Which member's session a video's stream URLs belong to.

A video is resolved once, with one member's cookies, and the signed stream
URLs that come back are bound to that session. Every fetch of those URLs —
the probes that build the manifest and the segments the proxy serves — has
to carry the same cookies, whoever asks: with another member's cookies (or
none) the CDN refuses, most renditions silently vanish from that member's
manifest, and quality selection "does nothing" for everyone but the person
who added the video.

The identity is recorded with the format cache entry as `resolved_by` and
kept here in memory keyed by the stream's cache-stable identity, so the
proxy can look a segment URL up without a database round trip. Only URLs
that a resolve actually produced are registered, which is what keeps one
member's cookies from being used for arbitrary addresses.
"""

import logging
from collections import OrderedDict
from typing import Iterable, NamedTuple, Optional, Set
from urllib.parse import urlparse

from core.config import STREAM_OWNER_MAX_ENTRIES
from services.cache import stream_identity
from services import user_cookies

logger = logging.getLogger(__name__)

RESOLVED_BY_KEY = "resolved_by"
RESOLVED_EXIT_KEY = "resolved_exit"
RESOLVED_EXIT_COUNTRY_KEY = "resolved_exit_country"
DIRECT_EXIT_ID = "direct"

class Owner(NamedTuple):
    #: The resolving identity (None: resolved anonymously).
    identity: Optional[str]
    #: The page it was resolved from. Cookies only go to that page's site.
    page: Optional[str]


# (host, stream identity) -> who resolved it.
# The host is part of the key: the stream identity ignores it on purpose
# (the same rendition from another edge is the same bytes), but cookies
# must only ever go to the host the resolve actually produced.
_owners: "OrderedDict[tuple, Owner]" = OrderedDict()
# Signed URL -> route used to resolve it. Two URLs can name the same bytes
# while carrying signatures for different egress IPs.
_exits: "OrderedDict[str, str]" = OrderedDict()


def _key(url: str) -> tuple:
    return ((urlparse(url).hostname or "").lower(), stream_identity(url))


def identities(video_data: dict) -> Set[tuple]:
    return {_key(url) for url in stream_urls(video_data)}


def stream_urls(video_data: dict) -> Iterable[str]:
    """Every stream URL a resolved video carries."""
    for key in ("stream_url", "video_url", "audio_url"):
        url = video_data.get(key)
        if isinstance(url, str) and url:
            yield url
    for quality in video_data.get("available_qualities") or []:
        url = quality.get("video_url") if isinstance(quality, dict) else None
        if isinstance(url, str) and url:
            yield url
    for option in video_data.get("audio_options") or []:
        url = option.get("audio_url") if isinstance(option, dict) else None
        if isinstance(url, str) and url:
            yield url


def remember(video_data: Optional[dict]) -> None:
    """Record who resolved this video's URLs and which exit produced them."""
    if not isinstance(video_data, dict):
        return
    has_owner = RESOLVED_BY_KEY in video_data
    has_exit = RESOLVED_EXIT_KEY in video_data
    if not has_owner and not has_exit:
        return
    owner = video_data.get(RESOLVED_BY_KEY)
    owner = owner if isinstance(owner, str) and owner else None
    exit_id = video_data.get(RESOLVED_EXIT_KEY)
    for url in stream_urls(video_data):
        if has_owner:
            _bind(url, Owner(owner, video_data.get("original_url")))
        if isinstance(exit_id, str) and exit_id:
            bind_exit(url, exit_id)


def _bind(url: str, owner: Owner) -> None:
    key = _key(url)
    _owners[key] = owner
    _owners.move_to_end(key)
    while len(_owners) > STREAM_OWNER_MAX_ENTRIES:
        _owners.popitem(last=False)


def bind_child(url: str, playlist_url: str) -> None:
    """A segment or playlist named by a playlist belongs to whoever resolved that.

    Recorded only where it matters — the owner has cookies for the address —
    so a long live playlist does not push resolved streams out of the table.
    """
    owner = _owners.get(_key(playlist_url))
    if owner and owner.identity and not is_known(url) and _cookie(owner, url):
        _bind(url, owner)


def _cookie(owner: Owner, url: str) -> Optional[str]:
    if not owner.identity or not owner.page or not user_cookies.belongs_to_page(owner.identity, owner.page, url):
        return None
    return user_cookies.get_cookie_header(owner.identity, url)


def owner_of(url: str) -> Optional[str]:
    """The identity whose cookies fetched this stream, if it is known at all."""
    owner = _owners.get(_key(url))
    return owner.identity if owner else None


def exit_of(url: str) -> Optional[str]:
    """The resolved route, including direct egress, if known."""
    return _exits.get(url)


def bind_exit(url: str, exit_id: str) -> None:
    """Record the route for a signed URL obtained from an upstream response."""
    _exits[url] = exit_id
    _exits.move_to_end(url)
    if len(_exits) > STREAM_OWNER_MAX_ENTRIES:
        _exits.popitem(last=False)


def is_known(url: str) -> bool:
    return _key(url) in _owners


class Fetcher(NamedTuple):
    """Who a fetch of one URL runs as, and where its bytes may be cached."""
    #: Whose cookies the fetch carries (None for anonymous).
    identity: Optional[str]
    #: The identity to hand `open_upstream_stream`, and to cache the response
    #: under: set only when cookies are actually sent, so an anonymous body
    #: stays shareable and an authenticated one never is.
    cache_identity: Optional[str]


def fetcher_for(url: str) -> Fetcher:
    """How any fetch of `url` has to be made — by a viewer, a warm or a probe.

    A stream URL a resolve produced is fetched as whoever resolved it; any
    other URL anonymously, never as the requester: which address a player asks
    for is decided by the room's video, and any member can set that. Every
    path that fetches or caches stream bytes goes through this one rule, so
    a warm lands under exactly the key the viewer's request looks up.
    """
    owner = _owners.get(_key(url))
    if owner is None:
        return Fetcher(None, None)
    return Fetcher(owner.identity, owner.identity if _cookie(owner, url) else None)


def sanitize_client_video(video_data: dict, cached: Optional[dict]) -> None:
    """A client's copy of a video must not decide whose cookies are used.

    The resolving identity comes from the server's own cache entry for the
    same video, never from the message body — and only if the copy's stream
    URLs are the ones that resolve produced. A copy carrying other URLs
    under a known video's address would otherwise have those URLs fetched
    with the resolver's cookies.
    """
    video_data.pop(RESOLVED_BY_KEY, None)
    video_data.pop(RESOLVED_EXIT_KEY, None)
    video_data.pop(RESOLVED_EXIT_COUNTRY_KEY, None)
    # Watch progress is the server's record of the room's own playback, never
    # something the message body gets to assert.
    video_data.pop("progress", None)
    if not cached or (RESOLVED_BY_KEY not in cached and RESOLVED_EXIT_KEY not in cached):
        return
    if identities(video_data) <= identities(cached):
        if RESOLVED_BY_KEY in cached:
            video_data[RESOLVED_BY_KEY] = cached.get(RESOLVED_BY_KEY)
        if RESOLVED_EXIT_KEY in cached and set(stream_urls(video_data)) <= set(stream_urls(cached)):
            video_data[RESOLVED_EXIT_KEY] = cached[RESOLVED_EXIT_KEY]
            if RESOLVED_EXIT_COUNTRY_KEY in cached:
                video_data[RESOLVED_EXIT_COUNTRY_KEY] = cached[RESOLVED_EXIT_COUNTRY_KEY]
    else:
        logger.warning("Client copy of %s carries stream URLs the resolve did not produce; "
                       "it will be fetched without the resolver's cookies or bound exit",
                       video_data.get("original_url"))


def forget_all() -> None:
    _owners.clear()
    _exits.clear()
