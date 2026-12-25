"""
Work on the paths every segment and every room message takes.

Each of these once made one viewer wait for something that was none of
their business: another member's dead connection, the disk, a directory
scan, a second download of bytes already on their way.
"""
import asyncio
import json
import os
import threading
import time

import httpx
import pytest

import main
from connection_manager import ConnectionManager
from services import cache as cache_module, database, inflight, prefetcher
from services.cache import memory_cache

PLAYLIST_URL = "https://video.example.com/live/index.m3u8"
SEGMENT_URL = "https://video.example.com/live/first.ts"
SEGMENT = b"live-media" * 100


class Socket:
    """A member's connection; a stalled one never finishes a send."""

    def __init__(self, stalled: bool = False):
        self.stalled = stalled
        self.received: list[str] = []
        self.got_message = asyncio.Event()
        self.close_code = None

    async def send_text(self, text: str) -> None:
        if self.stalled:
            await asyncio.Event().wait()
        self.received.append(json.loads(text)["type"])
        self.got_message.set()

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.close_code = code


class TestAStalledMemberHoldsNobodyUp:

    async def test_the_others_are_sent_the_message_at_once(self, monkeypatch):
        import connection_manager
        monkeypatch.setattr(connection_manager, "ROOM_SEND_TIMEOUT_SECONDS", 0.3, raising=False)
        manager = ConnectionManager()
        stalled, healthy = Socket(stalled=True), Socket()
        manager.active_connections["r"] = [stalled, healthy]

        broadcast = asyncio.create_task(manager.broadcast({"type": "seek"}, "r"))
        try:
            await asyncio.wait_for(healthy.got_message.wait(), 0.2)
            await asyncio.wait_for(broadcast, 2)
        finally:
            broadcast.cancel()
        await asyncio.sleep(0)

        assert healthy.received[0] == "seek"
        assert manager.active_connections["r"] == [healthy]
        # Closed rather than only forgotten: its page has to notice, or it
        # sits there believing it is still in the room.
        assert stalled.close_code == 1013

    async def test_messages_arrive_in_the_order_they_were_sent(self):
        manager = ConnectionManager()
        member = Socket()
        manager.active_connections["r"] = [member]
        await asyncio.gather(*(manager.broadcast({"type": str(n)}, "r") for n in range(20)))
        assert member.received == [str(n) for n in range(20)]


@pytest.fixture
async def live_origin(monkeypatch):
    """An origin serving one HLS segment slowly, counting what it is asked for."""
    fetches = []

    class Pinned:
        hostname = "video.example.com"
        url = SEGMENT_URL

    async def open_stream(client, url, headers=None, *args, **kwargs):
        fetches.append(url)
        await asyncio.sleep(0.1)
        # A stream, as the real one is: the prefetcher reads it raw.
        return httpx.Response(200, stream=httpx.ByteStream(SEGMENT),
                              headers={"content-type": "video/mp2t"}), Pinned

    monkeypatch.setattr(main, "open_upstream_stream", open_stream)
    monkeypatch.setattr(prefetcher, "open_upstream_stream", open_stream)
    await memory_cache.clear()
    cache_module.clear_disk_cache()
    # A single-segment playlist, so nothing after it is prefetched.
    session = await prefetcher.get_or_create_session(PLAYLIST_URL)
    await session.parse_hls_manifest("#EXTM3U\n#EXTINF:2,\nfirst.ts\n", PLAYLIST_URL)
    yield fetches
    await prefetcher.shutdown_prefetch()
    await memory_cache.clear()
    cache_module.clear_disk_cache()


def _viewer() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")


class TestALiveSegmentIsDownloadedOnce:

    async def test_a_room_asking_together_costs_one_fetch(self, live_origin):
        async with _viewer() as client:
            answers = await asyncio.gather(*(
                client.get("/api/proxy", params={"url": SEGMENT_URL}) for _ in range(4)))
        assert [answer.status_code for answer in answers] == [200] * 4
        assert all(answer.content == SEGMENT for answer in answers)
        assert live_origin == [SEGMENT_URL]

    async def test_a_viewer_joins_the_prefetch_of_the_segment(self, live_origin):
        session = await prefetcher.get_or_create_session(PLAYLIST_URL)
        prefetch = asyncio.create_task(session._prefetch_next())
        await asyncio.sleep(0.02)
        async with _viewer() as client:
            answer = await client.get("/api/proxy", params={"url": SEGMENT_URL})
        await prefetch
        assert answer.content == SEGMENT
        assert live_origin == [SEGMENT_URL]

    async def test_a_playlist_resolved_by_a_member_is_shared_too(self, live_origin):
        from services import stream_owner
        stream_owner.remember({"original_url": "https://www.twitch.tv/x", "stream_url": PLAYLIST_URL,
                               "resolved_by": "member@example.com"})
        try:
            assert await prefetcher.notify_segment_for_url(SEGMENT_URL) is True
        finally:
            stream_owner.forget_all()

    async def test_a_whole_fetch_does_not_stand_in_for_a_range(self):
        """It is cached without a Content-Range, so no slice could be served."""
        with inflight.fetching(SEGMENT_URL, 0, None, None):
            assert inflight.is_fetching(SEGMENT_URL, 0, None, None)
            assert not inflight.is_fetching(SEGMENT_URL, 0, 99, None)
        with inflight.fetching(SEGMENT_URL, 0, 99, None):
            assert not inflight.is_fetching(SEGMENT_URL, 0, None, None)


class TestAViewerNeverWaitsForTheDisk:

    async def test_a_second_viewer_is_answered_while_the_disk_is_busy(self, live_origin, monkeypatch):
        disk_ready = threading.Event()
        write = cache_module._write_segment

        def slow_write(*args):
            disk_ready.wait(5)
            write(*args)

        monkeypatch.setattr(cache_module, "_write_segment", slow_write)
        try:
            async with _viewer() as client:
                first = asyncio.create_task(client.get("/api/proxy", params={"url": SEGMENT_URL}))
                await asyncio.sleep(0.02)
                second = await asyncio.wait_for(
                    client.get("/api/proxy", params={"url": SEGMENT_URL}), 2)
                assert second.content == SEGMENT
                assert not first.done(), "the segment is meant to be still on its way to disk"
                disk_ready.set()
                await first
        finally:
            disk_ready.set()
        assert len(live_origin) == 1

    async def test_a_write_outlives_the_viewer_that_caused_it(self, tmp_path, monkeypatch):
        started, finish = threading.Event(), threading.Event()
        write = cache_module._write_segment

        def slow_write(*args):
            started.set()
            finish.wait(5)
            write(*args)

        monkeypatch.setattr(cache_module, "_write_segment", slow_write)
        path = str(tmp_path / "seg_x_0-9")
        store = asyncio.create_task(
            cache_module.store_segment(path, [b"01234", b"56789"], {"size": 10}, 10))
        await asyncio.to_thread(started.wait, 5)
        store.cancel()
        with pytest.raises(asyncio.CancelledError):
            await store
        finish.set()
        await asyncio.gather(*cache_module._segment_writes)
        assert (tmp_path / "seg_x_0-9").read_bytes() == b"0123456789"
        assert json.loads((tmp_path / "seg_x_0-9.meta").read_text()) == {"size": 10}

    async def test_a_failed_write_returns_its_reservation(self, tmp_path, monkeypatch):
        monkeypatch.setattr(cache_module, "_cache_size_measurement", (100, time.time()))
        path = tmp_path / "missing" / "seg_x_0-9"
        await cache_module.store_segment(str(path), [b"0123456789"], {"size": 10}, 10)
        assert cache_module._cache_size_measurement[0] == 90
        assert list(tmp_path.iterdir()) == []


class TestDirectoryScansStayOffTheEventLoop:

    @pytest.fixture
    def scans(self, tmp_path, monkeypatch):
        """The threads the cache directory was listed from."""
        monkeypatch.setattr(cache_module, "CACHE_DIR", str(tmp_path))
        monkeypatch.setattr(cache_module, "_cache_size_measurement", (0, 0.0))
        threads = []
        listdir = os.listdir

        def recording(path="."):
            if str(path) == str(tmp_path):
                threads.append(threading.get_ident())
            return listdir(path)

        monkeypatch.setattr(cache_module.os, "listdir", recording)
        return threads

    async def test_making_room(self, scans, tmp_path, monkeypatch):
        monkeypatch.setattr(cache_module, "MAX_CACHE_SIZE_BYTES", 250)
        monkeypatch.setattr(cache_module, "CACHE_EVICTION_BATCH_BYTES", 100)
        for name in ("seg_a_0-99", "seg_b_0-99"):
            (tmp_path / name).write_bytes(b"x" * 100)
        assert await cache_module.make_room(100) is True
        assert len(scans) == 2, "one listing to measure, one to evict"
        assert threading.get_ident() not in scans

    async def test_concurrent_writes_share_one_eviction(self, scans, tmp_path, monkeypatch):
        monkeypatch.setattr(cache_module, "MAX_CACHE_SIZE_BYTES", 1000)
        monkeypatch.setattr(cache_module, "CACHE_EVICTION_BATCH_BYTES", 500)
        for n in range(10):
            (tmp_path / f"seg_{n}_0-99").write_bytes(b"x" * 100)
        assert await asyncio.gather(*(cache_module.make_room(10) for _ in range(10))) == [True] * 10
        assert len(scans) == 2
        assert cache_module._cache_size_measurement[0] == cache_module.measure_cache_size() + 100

    async def test_the_janitor(self, scans, monkeypatch):
        sleeps = 0

        async def one_pass(_seconds):
            nonlocal sleeps
            sleeps += 1
            if sleeps > 1:
                raise asyncio.CancelledError

        monkeypatch.setattr(cache_module.asyncio, "sleep", one_pass)
        with pytest.raises(asyncio.CancelledError):
            await cache_module.cache_cleanup_task()
        assert scans and threading.get_ident() not in scans


async def test_cdn_connections_outlive_the_gap_between_segments():
    """A player with a full buffer asks about every five seconds, which is
    exactly when httpx drops an idle connection unless told otherwise."""
    client = await main.get_proxy_client()
    try:
        assert client._transport._pool._keepalive_expiry >= 30
    finally:
        await client.aclose()


async def test_saving_a_room_does_not_wait_for_a_disk_flush():
    """The other members hear of a seek only after the room is saved."""
    synchronous_normal = 1
    async with database.get_async_db() as db:
        assert (await (await db.execute("PRAGMA journal_mode")).fetchone())[0] == "wal"
        assert (await (await db.execute("PRAGMA synchronous")).fetchone())[0] == synchronous_normal
