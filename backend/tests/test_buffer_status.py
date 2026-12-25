import json
from types import SimpleNamespace

import httpx
import pytest

import main
from services import cache, manifest, stream_owner
from services.mp4_index import SegmentTable


@pytest.mark.asyncio
async def test_room_buffer_status_stops_at_the_first_uncached_audio_or_video_span(
    monkeypatch, tmp_path,
):
    original = "https://www.youtube.com/watch?v=buffer"
    video = "https://cdn.test/video.mp4"
    audio = "https://cdn.test/audio.mp4"
    other_audio = "https://cdn.test/other-audio.mp4"
    owner = "buffer-owner@example.com"
    item = {
        "original_url": original,
        "stream_type": "dash",
        "available_qualities": [{"format_id": "v1", "video_url": video}],
        "audio_options": [
            {"format_id": "140", "audio_url": audio, "language": "ja"},
            {"format_id": "140", "audio_url": other_audio, "language": "en"},
        ],
        "resolved_by": owner,
    }
    monkeypatch.setitem(main.manager.room_states, "buffer-room", {"video_data": item})
    monkeypatch.setitem(main.manager.active_connections, "buffer-room", [SimpleNamespace(user_email=owner)])

    async def no_cached_formats(_url):
        return None

    monkeypatch.setattr(main, "get_cached_format", no_cached_formats)
    monkeypatch.setattr(stream_owner.user_cookies, "get_cookie_header", lambda *_: "cookie=1")
    monkeypatch.setattr(stream_owner.user_cookies, "belongs_to_page", lambda *_: True)
    stream_owner.remember(item)
    memory = cache.MemoryCache()
    monkeypatch.setattr(cache, "memory_cache", memory)
    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    table = SegmentTable(
        offsets=tuple(range(0, 480, 10)),
        starts=tuple(float(i) for i in range(0, 96, 2)),
        duration=96.0,
        sizes=(10,) * 48,
    )
    tables = {video: table, audio: table, other_audio: table}
    monkeypatch.setattr(manifest, "segment_table_for", tables.get)

    async def store(url: str, start: int, end: int, identity: str | None) -> None:
        await memory.put(
            cache.get_segment_cache_key(url, start, end, identity),
            b"x" * (end - start + 1), "video/mp4", content_range=f"bytes {start}-{end}/480",
        )

    # One memory entry serves every video segment. The audio's opening
    # segment is on disk, then a memory span covers past the former limit.
    # The next segment is under the wrong identity, and a hit beyond the
    # gap must not inflate the number.
    await store(video, 0, 479, owner)
    await store(audio, 10, 389, owner)
    await store(audio, 390, 399, None)
    await store(audio, 400, 479, owner)
    key, _ = cache.get_segment_disk_key(audio, 0, 9, owner)
    (tmp_path / key).write_bytes(b"x" * 10)
    (tmp_path / f"{key}.meta").write_text(json.dumps({"content_range": "bytes 0-9/480", "size": 10}))

    video_formats, audio_formats = manifest.manifest_formats(item)
    params = {"url": original, "room": "buffer-room", "t": 0.5,
              "video": video_formats[0]["id"], "audio": audio_formats[0]["id"]}
    alternate_params = {**params, "audio": audio_formats[1]["id"]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
        resp = await client.get("/api/buffer-status", params={**params, "user": owner})
        assert resp.status_code == 200
        assert resp.json() == {"seconds": 77.5}
        assert "no-store" in resp.headers["cache-control"]

        alternate = await client.get("/api/buffer-status", params={**alternate_params, "user": owner})
        assert alternate.json() == {"seconds": 0.0}

        tables.pop(other_audio)
        unindexed = await client.get("/api/buffer-status", params={**alternate_params, "user": owner})
        assert unindexed.json()["seconds"] is None

        outside = await client.get("/api/buffer-status", params={**params, "user": "outsider@example.com"})
        assert outside.status_code == 403

        async def refreshed_formats(_url):
            return {
                **item,
                "audio_options": [{**track, "audio_url": track["audio_url"] + "?refresh=1"}
                                  for track in item["audio_options"]],
            }

        monkeypatch.setattr(main, "get_cached_format", refreshed_formats)
        old_manifest = await client.get("/api/buffer-status", params={**params, "user": owner})
        assert old_manifest.json() == resp.json()

        await store(audio, 390, 399, owner)
        complete = await client.get("/api/buffer-status", params={**params, "user": owner})
        assert complete.json() == {"seconds": 95.5}

    assert memory.get_stats()["hits"] == 0
