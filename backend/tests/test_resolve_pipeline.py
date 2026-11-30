"""
Regression tests for the YouTube resolution pipeline.

Each test here corresponds to a fault that took production down and left
no trace in the test suite at the time:

- the PO token provider address was never passed, so YouTube answered
  "Sign in to confirm you're not a bot" with zero formats;
- every extraction pinned a player client, and the pinned clients return
  storyboard images only;
- `remote_components` was passed in a form yt-dlp silently ignores;
- /api/resolve did not cache its result, so /api/dash-manifest — which
  reads that cache — returned 404 for a freshly pasted link.
"""
import os
import sys
import pathlib
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DEVELOPMENT_MODE", "true")

from fastapi.testclient import TestClient

BACKEND_ROOT = pathlib.Path(__file__).resolve().parent.parent

# A minimal yt-dlp info dict with one video and one audio rendition.
FAKE_INFO = {
    "title": "Test Video",
    "duration": 120,
    "is_live": False,
    "thumbnail": "https://example.com/thumb.jpg",
    "formats": [
        {
            "format_id": "137", "url": "https://cdn.example.com/v.mp4?itag=137&clen=1000",
            "vcodec": "avc1.640028", "acodec": "none",
            "height": 1080, "width": 1920, "tbr": 4500,
        },
        {
            "format_id": "140", "url": "https://cdn.example.com/a.m4a?itag=140&clen=500",
            "vcodec": "none", "acodec": "mp4a.40.2", "abr": 128,
        },
    ],
}


@pytest.fixture
def captured_options(monkeypatch):
    """Record the yt-dlp options each resolve attempt would use."""
    import main as main_module

    seen = []

    def fake_extract(url, ydl_opts):
        seen.append(ydl_opts)
        return FAKE_INFO

    monkeypatch.setattr(main_module, "_extract_with_options", fake_extract)
    return seen


@pytest.fixture
def client():
    from main import app
    return TestClient(app)


class TestPoTokenProvider:
    """Without the provider address YouTube serves no playable formats."""

    def test_provider_address_is_passed_on_every_attempt(self, client, captured_options):
        response = client.get("/api/resolve",
                              params={"url": "https://youtu.be/abc", "user": "a@example.com"})
        assert response.status_code == 200
        assert captured_options, "no extraction attempt was made"

        for opts in captured_options:
            args = opts.get("extractor_args", {})
            provider = args.get("youtubepot-bgutilhttp")
            assert provider, "the bgutil provider address was not passed"
            assert provider["base_url"], "the provider base_url is empty"

    def test_provider_url_comes_from_the_environment(self):
        """The provider is a separate service, so it must be configurable."""
        from core.config import POT_PROVIDER_EXTRACTOR_ARGS, POT_PROVIDER_URL

        assert POT_PROVIDER_EXTRACTOR_ARGS["youtubepot-bgutilhttp"]["base_url"] == [POT_PROVIDER_URL]


class TestPlayerClientIsNotPinned:
    """Pinned clients return storyboard images and no media."""

    def test_no_attempt_pins_a_player_client(self, client, captured_options):
        client.get("/api/resolve", params={"url": "https://youtu.be/abc", "user": "a@example.com"})

        for opts in captured_options:
            youtube_args = opts.get("extractor_args", {}).get("youtube", {})
            assert "player_client" not in youtube_args, (
                "a player client is pinned again; yt-dlp's own selection is "
                "the one that keeps working as YouTube changes"
            )

    @pytest.mark.parametrize("source", ["main.py", "services/resolver.py"])
    def test_sources_do_not_pin_clients_or_use_a_fake_option(self, source):
        """`ytdl_hook` is not a yt-dlp option; it silently did nothing."""
        text = (BACKEND_ROOT / source).read_text()
        assert "player_client" not in text
        assert "ytdl_hook" not in text


class TestRemoteComponents:
    """yt-dlp runs `set(params['remote_components'])`, so it must be an iterable of strings."""

    def test_fallback_asks_for_remote_components_in_the_accepted_form(
        self, client, monkeypatch
    ):
        """The first attempt uses the local runtime; only the retry sets this."""
        import yt_dlp
        import main as main_module

        seen = []

        def fake_extract(url, ydl_opts):
            seen.append(ydl_opts)
            # Fail the first attempt so the fallback runs too.
            if len(seen) == 1:
                return {"title": "t", "duration": 1, "formats": []}
            return FAKE_INFO

        monkeypatch.setattr(main_module, "_extract_with_options", fake_extract)

        response = client.get("/api/resolve",
                              params={"url": "https://youtu.be/fallback", "user": "a@example.com"})
        assert response.status_code == 200
        assert len(seen) == 2, "the fallback attempt did not run"

        assert "remote_components" not in seen[0], (
            "the first attempt should use the runtime in the image"
        )
        # A bare string ('ejs:github') splits into single letters when yt-dlp
        # builds set(remote_components) and is silently ignored. Verify against
        # a real YoutubeDL instance so yt-dlp's own parser pins the format.
        assert seen[1]["remote_components"] == ["ejs:github"]
        assert not isinstance(seen[1]["remote_components"], str)
        with yt_dlp.YoutubeDL({**seen[1], "quiet": True}) as ydl:
            assert ydl.params["remote_components"] == {"ejs:github"}

    def test_both_attempts_still_pass_the_provider(self, client, monkeypatch):
        import main as main_module

        seen = []

        def fake_extract(url, ydl_opts):
            seen.append(ydl_opts)
            if len(seen) == 1:
                return {"title": "t", "duration": 1, "formats": []}
            return FAKE_INFO

        monkeypatch.setattr(main_module, "_extract_with_options", fake_extract)
        client.get("/api/resolve",
                   params={"url": "https://youtu.be/fallback2", "user": "a@example.com"})

        for opts in seen:
            assert opts["extractor_args"].get("youtubepot-bgutilhttp")


class TestYtDlpCache:
    """yt-dlp reads `cachedir` (no underscore); `cache_dir` was silently ignored."""

    def test_resolve_and_helper_pass_cachedir_recognized_by_ytdlp(self, client, captured_options):
        import yt_dlp
        from core.config import YTDLP_CACHE_DIR
        from services.resolver import build_ydl_opts

        response = client.get("/api/resolve",
                              params={"url": "https://youtu.be/cachedir-check", "user": "a@example.com"})
        assert response.status_code == 200
        assert captured_options

        expected = os.path.abspath(YTDLP_CACHE_DIR)
        for opts in (captured_options[0], build_ydl_opts(None)):
            assert "cache_dir" not in opts
            assert opts.get("cachedir") == YTDLP_CACHE_DIR
            with yt_dlp.YoutubeDL({**opts, "quiet": True}) as ydl:
                assert os.path.abspath(ydl.cache._get_root_dir()) == expected

    @pytest.mark.parametrize("rel_path", [
        "backend/main.py",
        "backend/services/resolver.py",
        "backend/services/playlists.py",
        "deploy/host-status.sh",
    ])
    def test_no_source_passes_misspelled_cache_dir_to_ytdlp(self, rel_path):
        text = (BACKEND_ROOT.parent / rel_path).read_text()
        assert "'cache_dir'" not in text and '"cache_dir"' not in text

    def test_ejs_preprocessed_player_cache_is_enabled(self):
        from yt_dlp.extractor.youtube.jsc._builtin.ejs import EJSBaseJCP
        from services.resolver import enable_ejs_player_cache

        assert enable_ejs_player_cache() is True
        assert EJSBaseJCP._ENABLE_PREPROCESSED_PLAYER_CACHE is True

    def test_prune_ytdlp_cache_drops_expired_and_oversized_entries(self, tmp_path):
        import time
        from services.resolver import prune_ytdlp_cache

        sub = tmp_path / "challenge-solver"
        sub.mkdir()
        expired = sub / "old.json"
        oldest = sub / "first.json"
        newest = sub / "second.json"
        expired.write_bytes(b"a" * 100)
        oldest.write_bytes(b"b" * 100)
        newest.write_bytes(b"c" * 100)
        now = time.time()
        os.utime(expired, (now - 1000, now - 1000))
        os.utime(oldest, (now - 100, now - 100))
        os.utime(newest, (now - 10, now - 10))

        removed = prune_ytdlp_cache(str(tmp_path), max_bytes=150, max_age_seconds=500)
        assert removed == 2
        assert not expired.exists()
        assert not oldest.exists()
        assert newest.exists()

    def test_resolve_endpoint_starts_background_manifest_probe(self, client, captured_options, monkeypatch):
        import main as main_module

        probed = []

        async def fake_probe(http_client, formats, headers=None):
            probed.extend(fmt["url"] for fmt in formats)
            return len(formats)

        monkeypatch.setattr(main_module, "_proxy_client", object())
        monkeypatch.setattr(main_module, "probe_formats", fake_probe)

        response = client.get("/api/resolve",
                              params={"url": "https://youtu.be/bg-probe", "user": "a@example.com"})
        assert response.status_code == 200
        assert len(probed) == 2

    def test_signed_in_youtube_resolve_captures_watch_history_urls(self, client, monkeypatch, tmp_path):
        from contextlib import asynccontextmanager
        import main as main_module
        from services.watch_history import CAPTURE_PARAM, PLAYBACK_URL_KEY, WATCHTIME_URL_KEY

        cookie_path = tmp_path / "cookies.txt"
        cookie_path.write_text("# Netscape HTTP Cookie File\n")

        @asynccontextmanager
        async def fake_cookie_file(email):
            yield str(cookie_path) if email == "a@example.com" else None

        remembered = []
        monkeypatch.setattr(main_module, "choose_cookie_source", lambda *a, **kw: "a@example.com")
        monkeypatch.setattr(main_module, "cookie_file", fake_cookie_file)
        monkeypatch.setattr(
            main_module.history_reporter,
            "remember_captured",
            lambda email, url, sink, *, exit_id: remembered.append((email, url, dict(sink), exit_id)) or True,
        )

        seen = []

        def fake_extract(url, ydl_opts):
            seen.append(ydl_opts)
            if CAPTURE_PARAM in ydl_opts:
                ydl_opts[CAPTURE_PARAM][PLAYBACK_URL_KEY] = "https://s.youtube.com/api/stats/playback?x=1"
                ydl_opts[CAPTURE_PARAM][WATCHTIME_URL_KEY] = "https://s.youtube.com/api/stats/watchtime?x=1"
            return FAKE_INFO

        monkeypatch.setattr(main_module, "_extract_with_options", fake_extract)

        # YouTube video attaches the capture sink and caches the URLs.
        yt_url = "https://www.youtube.com/watch?v=histCapt001"
        assert client.get("/api/resolve", params={"url": yt_url, "user": "a@example.com"}).status_code == 200
        assert seen[0].get("mark_watched") is True
        assert CAPTURE_PARAM in seen[0]
        assert len(remembered) == 1 and remembered[0][0] == "a@example.com"
        assert remembered[0][3] == "direct"

        # Non-YouTube sites must not have mark_watched enabled.
        other_url = "https://www.twitch.tv/videos/123456"
        assert client.get("/api/resolve", params={"url": other_url, "user": "a@example.com"}).status_code == 200
        assert "mark_watched" not in seen[1]
        assert CAPTURE_PARAM not in seen[1]


class TestResolveCachesItsResult:
    """/api/dash-manifest builds from this cache; nothing else fills it."""

    async def test_resolved_format_is_cached(self, client, captured_options):
        from services.database import get_cached_format

        url = "https://youtu.be/cache-me"
        response = client.get("/api/resolve", params={"url": url, "user": "a@example.com"})
        assert response.status_code == 200

        cached = await get_cached_format(url)
        assert cached is not None, "resolve did not cache its result"
        assert cached.get("duration") == FAKE_INFO["duration"]
        assert cached.get("stream_type") == "dash"
        assert cached.get("available_qualities")
        assert cached.get("audio_options")

    def test_duration_is_reported(self, client, captured_options):
        """The manifest needs a duration; without one it returns 422."""
        response = client.get("/api/resolve",
                              params={"url": "https://youtu.be/abc", "user": "a@example.com"})
        assert response.json()["duration"] == FAKE_INFO["duration"]

    def test_manifest_is_available_right_after_resolving(self, client, captured_options, monkeypatch):
        """The 404 that broke playback on a freshly pasted link."""
        import main as main_module
        from services.mp4_index import Mp4Index

        async def fake_build(client_, duration_seconds, video_formats, audio_formats,
                             proxy_base, headers=None, **_):
            assert duration_seconds == FAKE_INFO["duration"]
            assert video_formats and audio_formats
            return "<MPD/>"

        monkeypatch.setattr(main_module, "build_manifest_for_formats", fake_build)

        url = "https://youtu.be/manifest-me"
        assert client.get("/api/resolve",
                          params={"url": url, "user": "a@example.com"}).status_code == 200

        manifest = client.get("/api/dash-manifest",
                              params={"url": url, "user": "a@example.com"})
        assert manifest.status_code == 200
        assert manifest.headers["content-type"].startswith("application/dash+xml")


class TestManifestResolvesOnDemand:
    """A room's queue outlives the resolved formats behind it.

    Stream URLs expire after a couple of hours and the format cache lives
    in process memory, so pressing play on an older queue item — or on
    anything at all after a restart — reaches the manifest endpoint with
    nothing cached. It used to answer

        404 {"detail": "Video has not been resolved yet. Call /api/resolve first."}

    which the player reported as "the video could not be loaded" (Shaka
    1001). The page does re-resolve, but the manifest was requested before
    that finished, and the failure stuck.
    """

    @pytest.fixture
    def stub_manifest(self, monkeypatch):
        import main as main_module

        async def fake_build(client_, duration_seconds, video_formats, audio_formats,
                             proxy_base, headers=None, **_):
            return "<MPD/>"

        monkeypatch.setattr(main_module, "build_manifest_for_formats", fake_build)

    async def test_manifest_resolves_a_video_nobody_resolved(
            self, client, captured_options, stub_manifest):
        url = "https://youtu.be/never-resolved"
        from services.database import get_cached_format
        assert await get_cached_format(url) is None

        manifest = client.get("/api/dash-manifest",
                              params={"url": url, "user": "a@example.com"})

        assert manifest.status_code == 200
        assert manifest.headers["content-type"].startswith("application/dash+xml")
        assert captured_options, "the manifest endpoint did not resolve anything"

    async def test_the_resolve_it_triggers_is_cached(
            self, client, captured_options, stub_manifest):
        """Otherwise every segment request re-resolves the whole video."""
        url = "https://youtu.be/cache-me-too"
        client.get("/api/dash-manifest", params={"url": url, "user": "a@example.com"})

        from services.database import get_cached_format
        assert await get_cached_format(url) is not None

    async def test_a_cached_video_is_not_resolved_again(
            self, client, captured_options, stub_manifest):
        url = "https://youtu.be/already-resolved"
        client.get("/api/resolve", params={"url": url, "user": "a@example.com"})
        attempts_after_resolve = len(captured_options)

        client.get("/api/dash-manifest", params={"url": url, "user": "a@example.com"})

        assert len(captured_options) == attempts_after_resolve

    async def test_a_cached_video_whose_urls_expired_is_resolved_again(
            self, client, captured_options, stub_manifest):
        """A cache entry outlives the signature on the URLs it holds.

        Every URL states an `expire`; past it the CDN answers 403 to every
        probe, and the manifest that comes back describes nothing. Serving
        the entry as it stands makes the cache the reason playback fails.
        """
        import time
        from services.database import cache_format

        url = "https://youtu.be/expired-urls"
        dead = int(time.time()) - 3600
        signed = f"https://cdn.example.com/v.mp4?expire={dead}&itag=137&clen=1000"
        await cache_format(url, {
            "original_url": url, "duration": 120, "stream_type": "dash",
            "stream_url": signed, "video_url": signed,
            "audio_url": f"https://cdn.example.com/a.m4a?expire={dead}&itag=140&clen=500",
            "available_qualities": [{"video_url": signed, "format_id": "137"}],
            "audio_options": [{"audio_url": f"https://cdn.example.com/a.m4a?expire={dead}"
                                            "&itag=140&clen=500", "format_id": "140"}],
        })
        before = len(captured_options)

        response = client.get("/api/dash-manifest",
                              params={"url": url, "user": "a@example.com"})

        assert response.status_code == 200
        assert len(captured_options) > before, "the dead URLs were used as they stood"

    async def test_short_lived_urls_are_served_rather_than_replaced(
            self, client, captured_options, monkeypatch):
        """A player is waiting, so what is still signed is what it gets.

        Requiring the margin that speculation uses would make every source
        that issues short-lived URLs permanently unplayable through the
        generated manifest, instead of merely fetched early. The player asks
        for a fresh resolve when a fetch is actually refused.
        """
        import main as main_module
        import time
        from services.database import cache_format

        served = []

        async def fake_build(client_, duration_seconds, video_formats, audio_formats,
                             proxy_base, headers=None, **_):
            served.extend(fmt["url"] for fmt in video_formats + audio_formats)
            return "<MPD/>"

        monkeypatch.setattr(main_module, "build_manifest_for_formats", fake_build)

        url = "https://youtu.be/short-lived-urls"
        soon = int(time.time()) + 60
        video = f"https://cdn.example.com/v.mp4?expire={soon}&itag=137&clen=1000"
        audio = f"https://cdn.example.com/a.m4a?expire={soon}&itag=140&clen=500"
        await cache_format(url, {
            "original_url": url, "duration": 120, "stream_type": "dash",
            "stream_url": video, "video_url": video, "audio_url": audio,
            "available_qualities": [{"video_url": video, "format_id": "137"}],
            "audio_options": [{"audio_url": audio, "format_id": "140"}],
        })
        before = len(captured_options)

        response = client.get("/api/dash-manifest",
                              params={"url": url, "user": "a@example.com"})

        assert response.status_code == 200
        assert len(captured_options) == before, "a signed URL was thrown away for being short"
        assert set(served) == {video, audio}

    async def test_a_failed_refresh_reports_the_resolvers_own_reason(
            self, client, monkeypatch, stub_manifest):
        """Same contract as the not-cached branch beside it: an
        age-restricted video says so, rather than becoming a generic 422
        about URLs that could not be refreshed."""
        import main as main_module
        import time
        from services.database import cache_format

        url = "https://youtu.be/expired-and-age-restricted"
        dead = int(time.time()) - 3600
        signed = f"https://cdn.example.com/v.mp4?expire={dead}&itag=137&clen=1000"
        audio = f"https://cdn.example.com/a.m4a?expire={dead}&itag=140&clen=500"
        await cache_format(url, {
            "original_url": url, "duration": 120, "stream_type": "dash",
            "stream_url": signed, "video_url": signed, "audio_url": audio,
            "available_qualities": [{"video_url": signed, "format_id": "137"}],
            "audio_options": [{"audio_url": audio, "format_id": "140"}],
        })

        def age_restricted(url_, ydl_opts):
            raise RuntimeError("ERROR: Sign in to confirm your age")

        monkeypatch.setattr(main_module, "_extract_with_options", age_restricted)

        response = client.get("/api/dash-manifest",
                              params={"url": url, "user": "a@example.com"})

        assert response.status_code == 403
        assert "age-restricted" in response.json()["detail"].lower()

    async def test_an_unresolvable_video_still_reports_the_real_reason(
            self, client, monkeypatch, stub_manifest):
        """A 404 saying "call /api/resolve first" is not actionable."""
        import main as main_module

        def no_formats(url, ydl_opts):
            return {"title": "Gone", "formats": []}

        monkeypatch.setattr(main_module, "_extract_with_options", no_formats)

        response = client.get("/api/dash-manifest",
                              params={"url": "https://youtu.be/gone",
                                      "user": "a@example.com"})

        # 400 with the resolver's own reason, not a 404 telling the caller
        # to do something it just did on their behalf.
        assert response.status_code == 400
        assert "playable" in response.json()["detail"].lower()


class TestQualityLadder:
    """A viewer on a slow link needs the low rungs most.

    The candidate list arrives sorted by height descending, and the code took
    a slice off the front. On a video with several 1080p variants that kept
    only the largest renditions, so there was no 480p or 360p to fall back to
    — the quality menu offered nothing below 720p.
    """

    LADDER = [
        (1080, {"vcodec": "avc1.640028", "format_id": "137"}),
        (1080, {"vcodec": "av01.0.08M.08", "format_id": "399"}),
        (1080, {"vcodec": "vp9", "format_id": "248"}),
        (720, {"vcodec": "avc1.4d401f", "format_id": "136"}),
        (720, {"vcodec": "vp9", "format_id": "247"}),
        (480, {"vcodec": "avc1", "format_id": "135"}),
        (360, {"vcodec": "avc1", "format_id": "134"}),
        (240, {"vcodec": "avc1", "format_id": "133"}),
        (144, {"vcodec": "avc1", "format_id": "160"}),
    ]

    def heights(self, limit):
        from services.resolver import _select_quality_ladder
        return [h for h, _ in _select_quality_ladder(self.LADDER, limit)]

    def test_each_codec_family_gets_a_complete_ladder(self):
        """A player commits to one codec, so gaps in it are unrecoverable.

        Spreading the budget across codecs gave AV1 only 2160p and 1440p, so
        a player that chose AV1 had nothing lower to drop to — which looks
        exactly like ABR refusing to switch down.
        """
        from services.resolver import _select_quality_ladder

        candidates = []
        for height in (2160, 1440, 1080, 720, 480, 360, 240, 144):
            candidates.append((height, {"vcodec": "av01.0.08M.08"}))
            if height <= 1080:
                candidates.append((height, {"vcodec": "avc1.640028"}))

        picked = _select_quality_ladder(candidates, 8)
        per_codec = {}
        for height, fmt in picked:
            per_codec.setdefault(fmt["vcodec"].split(".")[0], []).append(height)

        for family, heights in per_codec.items():
            assert min(heights) <= 360, f"{family} has no low rung: {heights}"
            assert len(heights) >= 4, f"{family} ladder is too sparse: {heights}"

    def test_low_renditions_survive(self):
        heights = self.heights(10)
        assert 360 in heights, "no 360p to fall back to"
        assert min(heights) <= 240

    def test_highest_and_lowest_are_both_kept_when_trimming(self):
        heights = self.heights(4)
        assert max(heights) == 1080
        assert min(heights) == 144

    def test_result_stays_sorted_by_height_descending(self):
        heights = self.heights(6)
        assert heights == sorted(heights, reverse=True)

    def test_both_codecs_of_one_height_can_survive(self):
        """AV1 at the same resolution is far cheaper to stream."""
        from services.resolver import _select_quality_ladder
        picked = _select_quality_ladder(self.LADDER, 10)
        codecs_1080 = {f["vcodec"].split(".")[0] for h, f in picked if h == 1080}
        assert len(codecs_1080) > 1

    def test_duplicate_height_and_codec_is_not_repeated(self):
        from services.resolver import _select_quality_ladder
        duplicated = self.LADDER + [(360, {"vcodec": "avc1", "format_id": "134-dup"})]
        picked = _select_quality_ladder(duplicated, 10)
        keys = [(h, f["vcodec"].split(".")[0]) for h, f in picked]
        assert len(keys) == len(set(keys))

    def test_the_configured_ladder_is_big_enough_for_low_rungs(self):
        from core.config import QUALITY_LADDER_SIZE, MANIFEST_MAX_VIDEO_REPRESENTATIONS
        assert QUALITY_LADDER_SIZE >= 8
        # The manifest must not re-truncate what the ladder deliberately kept.
        assert MANIFEST_MAX_VIDEO_REPRESENTATIONS >= QUALITY_LADDER_SIZE


class TestUnindexableRenditionsAreNotOffered:
    """A WebM rendition can never be described by a SegmentBase manifest.

    The DASH manifest points at each rendition's `sidx` box, which exists
    only in fragmented MP4. Matroska keys its segments in a Cues element
    this project does not index, so every WebM rendition offered cost a
    64 KB probe and was then dropped — and if the whole ladder happened
    to be WebM, the manifest came out with sound and no picture.
    """

    def indexable(self, **fields):
        from services.resolver import _is_indexable
        return _is_indexable(fields)

    def test_webm_is_excluded_by_extension(self):
        assert not self.indexable(ext="webm", url="https://cdn/x")
        assert not self.indexable(ext="mkv", url="https://cdn/x")

    def test_fragmented_mp4_is_kept(self):
        assert self.indexable(ext="mp4", url="https://cdn/x")
        assert self.indexable(ext="m4a", url="https://cdn/x")

    def test_googlevideo_mime_decides_when_no_extension_is_recorded(self):
        assert not self.indexable(
            url="https://r1.googlevideo.com/videoplayback?itag=278&mime=video%2Fwebm")
        assert self.indexable(
            url="https://r1.googlevideo.com/videoplayback?itag=137&mime=video%2Fmp4")

    def test_an_unlabelled_container_is_left_for_the_probe(self):
        """Guessing would drop renditions from sources that do not say."""
        assert self.indexable(url="https://cdn.example.com/media/video")
        assert self.indexable(url="")

    def test_webm_never_reaches_the_quality_ladder(self):
        from services.resolver import _extract_stream_url

        info = {
            "title": "Mixed containers",
            "formats": [
                {"format_id": "137", "url": "https://cdn/v.mp4?mime=video%2Fmp4",
                 "ext": "mp4", "vcodec": "avc1.640028", "acodec": "none",
                 "height": 1080, "width": 1920, "tbr": 4500},
                {"format_id": "248", "url": "https://cdn/v.webm?mime=video%2Fwebm",
                 "ext": "webm", "vcodec": "vp9", "acodec": "none",
                 "height": 1080, "width": 1920, "tbr": 4000},
                {"format_id": "140", "url": "https://cdn/a.m4a?mime=audio%2Fmp4",
                 "ext": "m4a", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 128},
                {"format_id": "251", "url": "https://cdn/a.webm?mime=audio%2Fwebm",
                 "ext": "webm", "vcodec": "none", "acodec": "opus", "abr": 160},
            ],
        }

        selected = _extract_stream_url(info)

        assert selected["type"] == "dash"
        offered = {q["format_id"] for q in selected["available_qualities"]}
        assert offered == {"137"}, f"a rendition that cannot be indexed was offered: {offered}"
        assert {a["format_id"] for a in selected["audio_options"]} == {"140"}


class TestResolveServesFromCache:
    """Re-resolving a fresh URL must not pay another extraction.

    Extraction costs seconds of yt-dlp work, and the room multiplies it:
    the sender resolves once to paste, then the set_video broadcast makes
    every member — sender included — resolve the same URL again. Within
    the cache TTL those are all the same answer, so a room of three paid
    roughly four extractions for one video and the viewer stared at
    "Resolving..." for each of them.
    """

    def test_expired_source_refresh_bypasses_a_fresh_cached_token(self, client, monkeypatch):
        import main
        calls = []

        def extract(url, opts):
            calls.append(url)
            return {"title": "Live", "is_live": True, "formats": [{
                "format_id": "live", "vcodec": "avc1", "acodec": "mp4a",
                "url": f"https://cdn.example.com/live.m3u8?token={len(calls)}",
                "height": 720,
            }]}

        monkeypatch.setattr(main, "_extract_with_options", extract)
        url = "https://www.twitch.tv/refresh-expired-token"
        first = client.get("/api/resolve", params={"url": url}).json()
        fresh = client.get("/api/resolve", params={"url": url, "refresh": "true"}).json()
        assert len(calls) == 2
        assert first["stream_url"] != fresh["stream_url"]
        assert client.get("/api/resolve", params={"url": url}).json()["stream_url"] == fresh["stream_url"]
        assert len(calls) == 2

    def test_second_resolve_does_not_extract_again(self, client, captured_options):
        url = "https://youtu.be/resolve-cache-hit"

        first = client.get("/api/resolve", params={"url": url, "user": "a@example.com"})
        extractions_after_first = len(captured_options)
        second = client.get("/api/resolve", params={"url": url, "user": "b@example.com"})

        assert first.status_code == second.status_code == 200
        assert second.json()["stream_url"] == first.json()["stream_url"]
        assert len(captured_options) == extractions_after_first, (
            "a cached resolution was extracted again"
        )

    def test_a_new_url_still_extracts(self, client, captured_options):
        client.get("/api/resolve",
                   params={"url": "https://youtu.be/resolve-cache-a", "user": "a@example.com"})
        before = len(captured_options)
        client.get("/api/resolve",
                   params={"url": "https://youtu.be/resolve-cache-b", "user": "a@example.com"})
        assert len(captured_options) > before


class TestStoryboard:
    """Seek-bar previews come from yt-dlp's storyboard formats."""

    @staticmethod
    def _sb(i, width, height, rows, cols, sheets, sheet_seconds):
        return {
            "format_id": f"sb{i}", "format_note": "storyboard", "ext": "mhtml",
            "vcodec": "none", "acodec": "none", "width": width, "height": height,
            "rows": rows, "columns": cols,
            "fragments": [{"url": f"https://i.ytimg.com/sb/{i}/M{j}.jpg", "duration": sheet_seconds}
                          for j in range(sheets)],
        }

    def test_the_sheet_nearest_the_preferred_width_is_chosen(self):
        from services.resolver import extract_storyboard
        info = {"formats": [
            self._sb(0, 48, 27, 10, 10, 1, 600),
            self._sb(1, 160, 90, 5, 5, 3, 250),
            self._sb(2, 320, 180, 5, 5, 3, 250),
            {"format_id": "137", "height": 1080, "vcodec": "avc1", "acodec": "none"},
        ]}
        board = extract_storyboard(info)
        assert board == {
            "width": 320, "height": 180, "rows": 5, "columns": 5,
            "frame_duration": 10.0,
            "sheets": [f"https://i.ytimg.com/sb/2/M{j}.jpg" for j in range(3)],
        }

    def test_no_storyboard_means_no_field(self):
        from services.resolver import extract_storyboard
        assert extract_storyboard({"formats": [{"format_id": "137"}]}) is None
        assert extract_storyboard({}) is None
        # Malformed entries are skipped, not fatal.
        broken = self._sb(0, 160, 90, 5, 5, 2, 0)
        assert extract_storyboard({"formats": [broken]}) is None

    def test_resolve_response_carries_the_storyboard(self):
        from main import _build_resolve_response
        info = {"title": "T", "duration": 30, "formats": [self._sb(0, 320, 180, 2, 2, 1, 30)]}
        response = _build_resolve_response("https://youtu.be/x", info, {"url": "https://cdn/v", "type": "dash"})
        assert response["storyboard"]["frame_duration"] == 7.5
        assert "storyboard" not in _build_resolve_response("https://youtu.be/x", {"formats": []}, {"url": "u"})


def test_resolved_video_identifies_self_hosted_chat_provider():
    from services.resolver import _build_resolve_response
    response = _build_resolve_response(
        'https://short.example/live',
        {'extractor_key': 'Owncast', 'webpage_url': 'https://stream.example/', 'is_live': True},
        {'url': 'https://stream.example/hls/stream.m3u8'},
    )
    assert response['extractor_key'] == 'Owncast'
    assert response['webpage_url'] == 'https://stream.example/'


class TestRoomMembersLendCookies:
    """A member without the extension pastes a link; someone in the room is signed in.

    Most members never install the extension, so the requester usually has
    no cookies and YouTube answers the server's datacenter address with
    "Sign in to confirm you're not a bot". A member connected to the same
    room who *is* signed in to the site lends their cookies for that one
    resolve — and only for a single-video page of an allowlisted site, so
    nobody can read a lender's feeds or history through the room.
    """

    REQUESTER = "no-extension@example.com"
    LENDER = "signed-in@example.com"
    ROOM = "lend-room"
    WATCH = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    @pytest.fixture
    def extraction(self, monkeypatch):
        """Record the cookie file content each attempt would use, and its fate."""
        import main as main_module
        seen = {"paths": [], "contents": []}

        def fake_extract(url, ydl_opts):
            path = ydl_opts.get("cookiefile")
            seen["paths"].append(path)
            seen["contents"].append(open(path, encoding="utf-8").read() if path else None)
            return FAKE_INFO

        monkeypatch.setattr(main_module, "_extract_with_options", fake_extract)
        return seen

    @pytest.fixture
    def app_client(self):
        from main import app
        with TestClient(app) as c:
            yield c

    def _hold(self, email, domain, value, name="SID"):
        from tests.test_user_cookies import hold_cookies
        hold_cookies(email, [(domain, name, value)])

    def _resolve(self, client, url, user=REQUESTER, room=ROOM):
        params = {"url": url, "user": user}
        if room is not None:
            params["room"] = room
        return client.get("/api/resolve", params=params)

    def test_a_connected_member_lends_cookies_for_a_video(self, app_client, extraction):
        from services import stream_owner
        self._hold(self.LENDER, ".youtube.com", "lender-secret")

        with app_client.websocket_connect(f"/ws/{self.ROOM}?user={self.LENDER}") as ws:
            ws.receive_json()
            response = self._resolve(app_client, self.WATCH)

        assert response.status_code == 200, response.text
        assert "lender-secret" in extraction["contents"][0]
        assert response.json()["resolved_by"] == self.LENDER
        # The stream URLs are bound to the lender's session, as for any resolve.
        assert stream_owner.owner_of(response.json()["video_url"]) == self.LENDER
        # The cookie file did not outlive the extraction.
        assert not os.path.exists(extraction["paths"][0])

    def test_nobody_lends_to_a_room_they_are_not_in(self, app_client, extraction):
        self._hold(self.LENDER, ".youtube.com", "lender-secret")

        with app_client.websocket_connect(f"/ws/another-room?user={self.LENDER}") as ws:
            ws.receive_json()
            response = self._resolve(app_client, "https://youtu.be/not-in-room")
        assert response.json()["resolved_by"] is None
        assert extraction["contents"] == [None]

        # Nor after leaving, nor when no room is named at all.
        assert self._resolve(app_client, "https://youtu.be/left-room").json()["resolved_by"] is None
        assert self._resolve(app_client, "https://youtu.be/no-room", room=None).json()["resolved_by"] is None

    def test_a_lender_whose_tab_dropped_still_lends_for_a_while(self, app_client, extraction):
        """The room is left open all day in a background tab, and Chrome
        discards or freezes that tab: its socket closes while the member is
        still there and their extension still syncing. Lending stopped at
        that moment, so the next video anyone else loaded ran signed out and
        YouTube refused it."""
        import main as main_module
        self._hold(self.LENDER, ".youtube.com", "lender-secret")

        with app_client.websocket_connect(f"/ws/{self.ROOM}?user={self.LENDER}") as ws:
            ws.receive_json()
        assert self.LENDER not in [getattr(w, "user_email", None)
                                   for w in main_module.manager.active_connections.get(self.ROOM, [])]

        response = self._resolve(app_client, "https://youtu.be/TabDropped1")
        assert response.json()["resolved_by"] == self.LENDER
        assert "lender-secret" in extraction["contents"][0]

    def test_lending_ends_once_the_grace_period_has_passed(self, app_client, extraction):
        import main as main_module
        from core.config import COOKIE_LEND_GRACE_SECONDS
        self._hold(self.LENDER, ".youtube.com", "lender-secret")

        with app_client.websocket_connect(f"/ws/{self.ROOM}?user={self.LENDER}") as ws:
            ws.receive_json()
        departed = main_module.manager._departed[self.ROOM]
        departed[self.LENDER] -= COOKIE_LEND_GRACE_SECONDS + 1

        assert self._resolve(app_client, "https://youtu.be/LongGone123").json()["resolved_by"] is None
        assert extraction["contents"] == [None]
        assert self.ROOM not in main_module.manager._departed

    def test_members_still_connected_are_asked_before_those_who_left(self, app_client):
        import main as main_module
        manager = main_module.manager
        with app_client.websocket_connect(f"/ws/{self.ROOM}?user=early@example.com") as ws:
            ws.receive_json()
        with app_client.websocket_connect(f"/ws/{self.ROOM}?user=late@example.com") as ws:
            ws.receive_json()
        with app_client.websocket_connect(f"/ws/{self.ROOM}?user=here@example.com") as ws:
            ws.receive_json()
            assert manager.cookie_lenders(self.ROOM) == [
                "here@example.com", "late@example.com", "early@example.com"]
            # Coming back makes a member connected again, not departed.
            with app_client.websocket_connect(f"/ws/{self.ROOM}?user=early@example.com") as back:
                back.receive_json()
                assert manager.cookie_lenders(self.ROOM) == [
                    "here@example.com", "early@example.com", "late@example.com"]

    def test_a_signed_out_refusal_says_nobody_is_signed_in(self, app_client, monkeypatch):
        """A member without the extension saw "Could not resolve a playable
        stream URL" and retried; the reason was that nobody signed in was
        lending to the room."""
        import main as main_module

        def refuse(url, opts):
            assert "cookiefile" not in opts
            raise RuntimeError("ERROR: [youtube] abc: Sign in to confirm you’re not a bot.")

        monkeypatch.setattr(main_module, "_extract_with_options", refuse)
        response = self._resolve(app_client, "https://youtu.be/b0tCheck123")
        assert response.status_code == 403
        assert response.json()["detail"] == main_module.SIGNED_OUT_REFUSAL

    def test_requesters_own_cookies_are_preferred(self, app_client, extraction):
        self._hold(self.LENDER, ".youtube.com", "lender-secret")
        self._hold(self.REQUESTER, ".youtube.com", "own-secret")

        with app_client.websocket_connect(f"/ws/{self.ROOM}?user={self.LENDER}") as ws:
            ws.receive_json()
            response = self._resolve(app_client, "https://youtu.be/own-first")
        assert response.json()["resolved_by"] == self.REQUESTER
        assert "own-secret" in extraction["contents"][0]
        assert "lender-secret" not in extraction["contents"][0]

    def test_a_lenders_feed_and_history_are_off_limits(self, app_client, extraction):
        self._hold(self.LENDER, ".youtube.com", "lender-secret")

        with app_client.websocket_connect(f"/ws/{self.ROOM}?user={self.LENDER}") as ws:
            ws.receive_json()
            for url in ("https://www.youtube.com/feed/history",
                        "https://www.youtube.com/playlist?list=WL",
                        "https://www.youtube.com/@channel/videos"):
                response = self._resolve(app_client, url)
                assert response.json()["resolved_by"] is None, url
        assert all(content is None for content in extraction["contents"])

    def test_only_allowlisted_sites_are_shared(self, app_client, extraction):
        self._hold(self.LENDER, ".vimeo.com", "lender-vimeo")

        with app_client.websocket_connect(f"/ws/{self.ROOM}?user={self.LENDER}") as ws:
            ws.receive_json()
            response = self._resolve(app_client, "https://vimeo.com/123456")
        assert response.json()["resolved_by"] is None
        assert extraction["contents"] == [None]

    def test_a_member_signed_in_elsewhere_does_not_lend(self, app_client, extraction):
        """Twitch cookies say nothing about YouTube."""
        self._hold(self.LENDER, ".twitch.tv", "lender-twitch", name="auth-token")

        with app_client.websocket_connect(f"/ws/{self.ROOM}?user={self.LENDER}") as ws:
            ws.receive_json()
            assert self._resolve(app_client, "https://youtu.be/twitch-only").json()["resolved_by"] is None
            assert self._resolve(app_client, "https://www.twitch.tv/videos/1").json()["resolved_by"] == self.LENDER

    def test_a_watch_url_in_playlist_context_is_still_one_video(self, app_client, extraction):
        self._hold(self.LENDER, ".youtube.com", "lender-secret")

        with app_client.websocket_connect(f"/ws/{self.ROOM}?user={self.LENDER}") as ws:
            ws.receive_json()
            response = self._resolve(app_client, "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=WL&index=2")
        assert response.json()["resolved_by"] == self.LENDER

    def test_the_manifest_endpoint_lends_the_same_way(self, app_client, extraction, monkeypatch):
        import main as main_module

        async def fake_build(client_, duration_seconds, video_formats, audio_formats, proxy_base, headers=None, **_):
            return "<MPD/>"

        monkeypatch.setattr(main_module, "build_manifest_for_formats", fake_build)
        self._hold(self.LENDER, ".youtube.com", "lender-secret")

        with app_client.websocket_connect(f"/ws/{self.ROOM}?user={self.LENDER}") as ws:
            ws.receive_json()
            response = app_client.get("/api/dash-manifest", params={
                "url": "https://youtu.be/manifest-first", "user": self.REQUESTER, "room": self.ROOM})
        assert response.status_code == 200, response.text
        assert "lender-secret" in extraction["contents"][0]

    def test_room_ids_are_sanitized_before_lookup(self, app_client, extraction):
        from main import sanitize_room_id
        assert sanitize_room_id("../etc/passwd") == "etcpasswd"
        assert sanitize_room_id(None) == ""
        self._hold(self.LENDER, ".youtube.com", "lender-secret")
        with app_client.websocket_connect(f"/ws/{self.ROOM}?user={self.LENDER}") as ws:
            ws.receive_json()
            # The same room, spelled with characters the WebSocket path strips.
            response = self._resolve(app_client, "https://www.youtube.com/watch?v=aBcDeFgHiJk", room=f"{self.ROOM}/../")
        assert response.json()["resolved_by"] == self.LENDER

    def test_every_extraction_stays_a_single_video(self):
        """Borrowed cookies plus a playlist extraction would list a lender's playlist."""
        for source in ("main.py", "services/resolver.py"):
            text = (BACKEND_ROOT / source).read_text(encoding="utf-8")
            assert "'noplaylist': True" in text, f"{source} no longer forces single-video extraction"

    def test_a_queued_video_is_resolved_with_the_rooms_members(self, app_client, monkeypatch):
        """A URL queued by a member without cookies is resolved by the server
        with the room's members as possible lenders — the same rule as a
        resolve the member made themselves."""
        import main as main_module

        seen = {}

        def choose(url, requester, members):
            seen["members"] = list(members)
            seen["requester"] = requester
            return None

        async def no_cache(url):
            return None

        def refuse(url, opts):
            raise RuntimeError("no network in tests")

        monkeypatch.setattr(main_module, "choose_cookie_source", choose)
        monkeypatch.setattr(main_module, "get_cached_format", no_cache)
        monkeypatch.setattr(main_module, "_extract_with_options", refuse)

        with app_client.websocket_connect(f"/ws/{self.ROOM}?user={self.LENDER}") as ws:
            ws.receive_json()
            with app_client.websocket_connect(f"/ws/{self.ROOM}?user={self.REQUESTER}") as ws2:
                ws2.receive_json()
                ws2.send_json({"type": "queue_add", "payload": {"url": "https://youtu.be/queued"}})
                for _ in range(10):
                    if ws2.receive_json().get("type") == "resolve_failed":
                        break
        assert seen["requester"] == self.REQUESTER
        assert self.LENDER in seen.get("members", [])


class TestChapters:
    """YouTube sections travel with the resolved video."""

    def test_chapters_are_normalised_and_sorted(self):
        from services.resolver import extract_chapters
        info = {"chapters": [
            {"start_time": 120, "end_time": 300.5, "title": "  Main part "},
            {"start_time": 0, "end_time": 120, "title": "Intro"},
        ]}
        assert extract_chapters(info) == [
            {"start": 0.0, "end": 120.0, "title": "Intro"},
            {"start": 120.0, "end": 300.5, "title": "Main part"},
        ]

    def test_malformed_chapters_are_skipped_not_fatal(self):
        from services.resolver import extract_chapters
        info = {"chapters": [
            {"start_time": 0, "end_time": 10, "title": "kept"},
            {"start_time": "x", "end_time": 10, "title": "bad start"},
            {"start_time": 10, "end_time": 10, "title": "empty span"},
            {"start_time": 20, "end_time": 30, "title": "   "},
            {"start_time": -5, "end_time": 30, "title": "negative"},
            "not a dict",
            None,
        ]}
        assert extract_chapters(info) == [{"start": 0.0, "end": 10.0, "title": "kept"}]
        assert extract_chapters({}) == []
        assert extract_chapters({"chapters": None}) == []

    def test_resolve_response_carries_chapters_only_when_present(self):
        from services.resolver import _build_resolve_response
        info = {"title": "T", "chapters": [{"start_time": 0, "end_time": 5, "title": "Only"}]}
        response = _build_resolve_response("https://youtu.be/x", info, {"url": "https://cdn/v"})
        assert response["chapters"] == [{"start": 0.0, "end": 5.0, "title": "Only"}]
        assert "chapters" not in _build_resolve_response("https://youtu.be/x", {"title": "T"}, {"url": "u"})


# What yt-dlp hands back for a YouTube livestream with DVR when extraction
# runs with `process=False`, as resolution does: liveness is reported as
# `live_status`, and there is no `is_live` key at all.
RAW_LIVE_INFO = {
    "title": "A DVR livestream",
    "live_status": "is_live",
    "duration": None,
    "webpage_url": "https://www.youtube.com/watch?v=dvr",
    "extractor_key": "Youtube",
    "formats": [
        {
            "format_id": "300", "height": 720,
            "manifest_url": "https://manifest.googlevideo.com/api/manifest/hls_variant/x/index.m3u8",
            "url": "https://manifest.googlevideo.com/api/manifest/hls_playlist/720/index.m3u8",
            "vcodec": "avc1.4D4020", "acodec": "mp4a.40.2",
        },
        {
            "format_id": "301", "height": 1080,
            "manifest_url": "https://manifest.googlevideo.com/api/manifest/hls_variant/x/index.m3u8",
            "url": "https://manifest.googlevideo.com/api/manifest/hls_playlist/1080/index.m3u8",
            "vcodec": "avc1.64002A", "acodec": "mp4a.40.2",
        },
    ],
}


class TestLiveStatus:
    """A livestream has to still be a livestream when it reaches the room.

    Resolution extracts with `process=False`, and `is_live` is a field yt-dlp
    fills in *while processing* a result, from `live_status`. Reading it
    straight off an unprocessed YouTube result therefore always found
    nothing, and every YouTube livestream arrived in the room as an ordinary
    video: no LIVE badge, a seek bar over a DVR window, and the room's
    position sync correcting viewers towards a timestamp that means nothing
    on a live timeline.
    """

    def test_a_live_status_without_an_is_live_key_still_resolves_as_live(self, client, monkeypatch):
        import main
        monkeypatch.setattr(main, "_extract_with_options", lambda url, opts: RAW_LIVE_INFO)

        body = client.get("/api/resolve",
                          params={"url": "https://www.youtube.com/watch?v=live-dvr"}).json()

        assert body["is_live"] is True, "an unprocessed live result resolved as a video"
        assert body["duration"] is None
        assert body["stream_type"] == "hls"

    def test_liveness_is_read_the_way_yt_dlp_derives_it(self):
        from services.resolver import is_live_stream

        # `live_status` decides whenever the extractor set it.
        assert is_live_stream({"live_status": "is_live"}) is True
        assert is_live_stream({"live_status": "not_live"}) is False
        assert is_live_stream({"live_status": "is_upcoming"}) is False
        # A stream that has finished is a recording with a fixed timeline.
        assert is_live_stream({"live_status": "was_live", "is_live": False}) is False
        assert is_live_stream({"live_status": "post_live"}) is False
        # Extractors reporting liveness as `is_live` are honoured too, as are
        # the processed results a queue refresh produces.
        assert is_live_stream({"is_live": True}) is True
        assert is_live_stream({"is_live": False}) is False
        assert is_live_stream({}) is False

    def test_a_recording_of_a_finished_stream_keeps_its_timeline(self, client, monkeypatch):
        import main
        finished = {**RAW_LIVE_INFO, "live_status": "was_live", "duration": 3600}
        monkeypatch.setattr(main, "_extract_with_options", lambda url, opts: finished)

        body = client.get("/api/resolve",
                          params={"url": "https://www.youtube.com/watch?v=was-live"}).json()

        assert body["is_live"] is False
        assert body["duration"] == 3600
