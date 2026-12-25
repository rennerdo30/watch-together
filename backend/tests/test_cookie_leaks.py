"""
Ways a member's cookies could reach someone they do not belong to.

Each test plays one of them against a fake internet that records which host
was sent which cookies. A cookie is only ever for the site that set it, over
TLS, on behalf of the member whose session produced the address being fetched.
"""
import json
import logging
import re
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import main
from services import manifest, stream_owner, upstream, user_cookies
from services.cache import clear_disk_cache, memory_cache

REPO = Path(__file__).resolve().parents[2]
VICTIM, OTHER = "victim@example.com", "other@example.com"
SECRET = "s3cret-session"
JAR = ("# Netscape HTTP Cookie File\n"
       f".youtube.com\tTRUE\t/\tTRUE\t0\tLOGIN_INFO\t{SECRET}\n"
       ".youtube.com\tTRUE\t/\tFALSE\t0\tPREF\tplain-pref\n")
YOUTUBE_URL = "https://www.youtube.com/anything"
EVIL_URL = "https://evil.example/collect"


@pytest.fixture
async def internet(monkeypatch):
    """Every request the server makes, as (host, scheme, cookie header)."""
    seen = []
    replies = {}

    def answer(request: httpx.Request) -> httpx.Response:
        host = request.headers["host"]
        seen.append((host, request.url.scheme, request.headers.get("cookie")))
        reply = replies.get(host)
        return reply() if reply else httpx.Response(200, content=b"x" * 64, headers={"content-type": "video/mp4"})

    monkeypatch.setattr(upstream, "_resolve_public_addresses", lambda host, port: ["93.184.216.34"])
    client = await main.get_proxy_client()
    client._transport = httpx.MockTransport(answer)
    client._mounts = {}
    user_cookies.clear_all()
    stream_owner.forget_all()
    manifest.clear_index_cache()
    await memory_cache.clear()
    clear_disk_cache()
    user_cookies.store(VICTIM, JAR)
    yield type("Internet", (), {"seen": seen, "replies": replies, "client": client})
    user_cookies.clear_all()
    stream_owner.forget_all()
    manifest.clear_index_cache()
    await memory_cache.clear()
    clear_disk_cache()


def _sent_to(internet, host):
    return [cookie for seen_host, _scheme, cookie in internet.seen if seen_host == host]


def _app():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")


def _redirect(location):
    return lambda: httpx.Response(302, headers={"location": location})


async def _proxy(url, user=VICTIM, **headers):
    async with _app() as app:
        return await app.get("/api/proxy", params={"url": url, "user": user}, headers=headers)


def _owned(url):
    """Register `url` as a stream the victim's session resolved."""
    stream_owner.remember({"original_url": "https://youtu.be/page", "stream_url": url, stream_owner.RESOLVED_BY_KEY: VICTIM})


class TestCookiesStayWithTheirSite:

    async def test_the_site_itself_does_get_them(self, internet):
        _owned(YOUTUBE_URL)
        await _proxy(YOUTUBE_URL)
        assert SECRET in _sent_to(internet, "www.youtube.com")[0]

    async def test_a_redirect_does_not_carry_them_to_another_site(self, internet):
        _owned(YOUTUBE_URL)
        internet.replies["www.youtube.com"] = _redirect(EVIL_URL)
        await _proxy(YOUTUBE_URL)
        assert _sent_to(internet, "evil.example") == [None]

    async def test_a_redirect_to_plain_http_does_not_carry_them(self, internet):
        _owned(YOUTUBE_URL)
        internet.replies["www.youtube.com"] = _redirect("http://m.youtube.com/x")
        await _proxy(YOUTUBE_URL)
        assert _sent_to(internet, "m.youtube.com") == [None]

    async def test_nothing_is_ever_sent_over_plain_http(self):
        user_cookies.store(VICTIM, JAR)
        assert user_cookies.get_cookie_header(VICTIM, "http://www.youtube.com/") is None

    async def test_one_ladder_on_two_sites_does_not_share_a_header(self, internet, monkeypatch):
        """A member can hand the room a video whose renditions they made up."""
        from services.database import cache_format
        original = "https://www.youtube.com/watch?v=poisoned001"
        await cache_format(original, {
            "original_url": original, "stream_type": "dash", "duration": 60, "is_live": False,
            "stream_url": YOUTUBE_URL, "video_url": YOUTUBE_URL, "audio_url": EVIL_URL,
            "available_qualities": [{"height": 720, "video_url": YOUTUBE_URL, "format_id": "1", "vcodec": "avc1"}],
            "audio_options": [{"audio_url": EVIL_URL, "format_id": "2", "acodec": "mp4a"}],
        })

        async def as_it_is(url, known, room_id, **kwargs):
            return known

        monkeypatch.setattr(main, "_playable_source", as_it_is)
        async with _app() as app:
            await app.get("/api/dash-manifest", params={"url": original, "user": VICTIM})
        assert _sent_to(internet, "evil.example"), "the made-up rendition was probed"
        assert not any(_sent_to(internet, "evil.example"))


class TestCookiesServeOnlyWhatTheirOwnerResolved:

    async def test_a_viewer_is_not_made_to_fetch_a_made_up_address_as_themselves(self, internet):
        """Their player asks for whatever address the room's video names."""
        await _proxy(YOUTUBE_URL)
        assert _sent_to(internet, "www.youtube.com") == [None]

    async def test_a_playlist_hands_its_owner_down_to_its_segments(self, internet):
        playlist = "https://www.youtube.com/live/index.m3u8"
        segment = "https://www.youtube.com/live/seg1.ts"
        _owned(playlist)
        internet.replies["www.youtube.com"] = lambda: httpx.Response(
            200, text="#EXTM3U\n#EXTINF:2,\nseg1.ts\n", headers={"content-type": "application/vnd.apple.mpegurl"})
        await _proxy(playlist, user=OTHER)
        internet.seen.clear()
        await _proxy(segment, user=OTHER)
        assert SECRET in _sent_to(internet, "www.youtube.com")[0]

    async def test_a_page_cannot_have_another_sites_private_page_fetched(self, internet):
        """Anyone can write the page a member pastes, and name any address there."""
        stream_owner.remember({"original_url": "https://evil.example/video", "stream_url": YOUTUBE_URL,
                               stream_owner.RESOLVED_BY_KEY: VICTIM})
        await _proxy(YOUTUBE_URL, user=OTHER)
        assert _sent_to(internet, "www.youtube.com") == [None]

    def test_a_message_cannot_name_whose_cookies_to_use(self):
        room = "cookie-owner-claim"
        with TestClient(main.app) as client, client.websocket_connect(f"/ws/{room}?user={OTHER}") as socket:
            socket.receive_json()
            socket.send_json({"type": "set_video", "payload": {"video_data": {
                "stream_url": YOUTUBE_URL, "title": "no address", stream_owner.RESOLVED_BY_KEY: VICTIM}}})
            while socket.receive_json()["type"] != "set_video":
                pass
            assert stream_owner.RESOLVED_BY_KEY not in main.manager.room_states[room]["video_data"]


async def test_a_refreshed_session_is_not_kept_for_the_next_member(internet):
    """Sites rotate a session by setting cookies on an answer. An HTTP client
    that keeps them sends one member's session along with the next request."""
    from services.http_client import private_client
    for client in (internet.client, private_client(transport=httpx.MockTransport(lambda r: None))):
        client._transport = httpx.MockTransport(lambda request: httpx.Response(
            200, headers={"set-cookie": f"LOGIN_INFO={SECRET}; Path=/"}, text=request.headers.get("cookie", "none")))
        client._mounts = {}
        await client.get("https://www.youtube.com/")
        assert (await client.get("https://www.youtube.com/")).text == "none"


def test_every_client_that_carries_cookies_forgets_what_it_is_sent():
    """New clients on these paths have to come from `private_client`."""
    backend = REPO / "backend"
    for name in ("main.py", "services/egress.py", "services/prefetcher.py", "services/watch_history.py"):
        assert "httpx.AsyncClient(" not in (backend / name).read_text(encoding="utf-8"), name


def test_extraction_checks_certificates():
    """It logs in as the member, at times through someone else's proxy."""
    from services.resolver import build_ydl_opts
    assert not build_ydl_opts("cookies.txt").get("nocheckcertificate")
    for source in (REPO / "backend").glob("**/*.py"):
        if "tests" not in source.parts:
            assert not re.search(r"nocheckcertificate['\"]?\s*[:=\]]+\s*=?\s*True|verify\s*=\s*False",
                                 source.read_text(encoding="utf-8")), source.name


class TestCookiesStayOutOfErrorsAndLogs:

    async def test_a_failed_request_does_not_quote_them(self, internet, caplog):
        """h11 names the header value it refused: the whole Cookie header."""
        _owned(YOUTUBE_URL)

        def refuse():
            raise httpx.LocalProtocolError(f"Illegal header value b'LOGIN_INFO={SECRET}'")

        internet.replies["www.youtube.com"] = refuse
        with caplog.at_level(logging.DEBUG):
            answer = await _proxy(YOUTUBE_URL, user=OTHER)
        assert answer.status_code == 500
        assert SECRET not in answer.text
        assert SECRET not in caplog.text
        assert SECRET not in json.dumps(await main.proxy_metrics.snapshot(include_identity=True), default=str)

    def test_a_cookie_that_cannot_be_a_header_is_left_out(self):
        user_cookies.store(VICTIM, JAR + ".youtube.com\tTRUE\t/\tTRUE\t0\tBAD\tvalue\x01more\n")
        header = user_cookies.get_cookie_header(VICTIM, YOUTUBE_URL)
        assert SECRET in header and "BAD" not in header

    def test_debug_logging_does_not_print_headers_or_tokens(self):
        """These libraries log every header or SQL parameter at DEBUG."""
        for name in ("httpx", "httpcore", "hpack", "websockets", "aiosqlite"):
            assert logging.getLogger(name).level >= logging.WARNING, name


class TestThePageCannotBeTurnedAgainstTheMember:

    @pytest.mark.parametrize("kind", ["text/html", "application/xhtml+xml", "image/svg+xml", "text/javascript"])
    async def test_a_proxied_page_does_not_run_on_our_origin(self, internet, kind):
        """There it could read the member's token and use their session."""
        internet.replies["evil.example"] = lambda: httpx.Response(
            200, text="<script>steal()</script>", headers={"content-type": kind})
        answer = await _proxy(EVIL_URL)
        assert answer.headers["content-type"] == "application/octet-stream"
        assert answer.headers["x-content-type-options"] == "nosniff"
        assert "sandbox" in answer.headers["content-security-policy"]

    async def test_media_keeps_its_type(self, internet):
        assert (await _proxy("https://cdn.example/seg.mp4", Range="bytes=0-63")).headers["content-type"] == "video/mp4"


def test_the_sync_request_is_not_written_to_disk_by_nginx():
    """A body over 16 KB goes to a temporary file unless the buffer holds it."""
    config = (REPO / "nginx/nginx.conf").read_text(encoding="utf-8")
    block = re.search(r"location = /api/extension/sync \{(.*?)\n        \}", config, re.S)
    assert block, "the sync endpoint needs a location of its own"
    buffer, limit = (re.search(rf"{name} (\d+)m;", block[1]) for name in ("client_body_buffer_size", "client_max_body_size"))
    assert buffer and limit and int(buffer[1]) >= int(limit[1]) >= 2


def test_a_cookie_path_does_not_match_a_longer_name():
    now = int(time.time()) + 1000
    user_cookies.store(VICTIM, f".example.com\tTRUE\t/account\tTRUE\t{now}\tA\t1\n")
    assert user_cookies.get_cookie_header(VICTIM, "https://example.com/account/x") == "A=1"
    assert user_cookies.get_cookie_header(VICTIM, "https://example.com/account") == "A=1"
    assert user_cookies.get_cookie_header(VICTIM, "https://example.com/accounting") is None
