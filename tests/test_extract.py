"""Tests for the extraction layer (``ol_downloader.core.extract``).

Run with ``python -m pytest tests/test_extract.py`` or
``python tests/test_extract.py`` (no pytest required).

Covers the three things the extraction package promises: routing (an ordered
registry where the generic fallback is unreachable-but-present), the
``MediaInfo`` contract, and the optional yt-dlp bridge — all without network
access except for the one local HTTP fixture used to sniff HTML.
"""

from __future__ import annotations

import asyncio
import http.server
import socketserver
import sys
import threading
import unittest
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ol_downloader.core.extract import (  # noqa: E402
    BilibiliExtractor,
    Extractor,
    ExtractorRegistry,
    Format,
    Fragment,
    GenericExtractor,
    MediaInfo,
    SubtitleTrack,
    TikTokExtractor,
    YtDlpExtractor,
    is_direct_media_url,
    looks_like_page_url,
    registry,
    resolve,
    source_from,
    source_from_plan,
)
from ol_downloader.core.extract import yt_dlp_adapter  # noqa: E402
from ol_downloader.core.extract.bilibili import (  # noqa: E402
    _from_durl,
    _from_dash,
    _page_number,
    _part_entries,
    _pick_ids,
    _play_url,
)
from ol_downloader.core.extract.generic import (  # noqa: E402
    MAX_PAGE_BYTES,
    PREFIX_BYTES,
)
from ol_downloader.core.extract.tiktok import (  # noqa: E402
    _ROUTER,
    _SCRIPT_ID,
    _SIGI,
    _item_struct,
    _script_json,
    _stream_urls,
    _urls,
)
from ol_downloader.core.server.serialise import pick_format  # noqa: E402

#: Every path the fixture server has been asked for, in order. Lets a test
#: prove "no request was made" rather than merely "the answer was unchanged".
REQUESTS: list[str] = []

PAGE = """<!doctype html>
<html><head><title>Example Clip</title></head>
<body>
  <video src="/media/clip.mp4" poster="/poster.jpg"></video>
  <source src="/media/alt.webm">
  <a href="/files/song.mp3">audio</a>
</body></html>"""

OG_PAGE = """<!doctype html>
<html><head>
<meta property="og:title" content="OG Title">
<meta property="og:video" content="/og.mp4">
<title>Ignored</title>
</head><body><video src="/inline.mp4"></video></body></html>"""

LD_PAGE = """<!doctype html>
<html><head><script type="application/ld+json">
{"@type": "VideoObject", "name": "LD Clip",
 "contentUrl": "https://cdn.example.com/ld.mp4",
 "thumbnailUrl": "https://cdn.example.com/ld.jpg",
 "duration": "PT1M2S"}
</script></head><body></body></html>"""


class _Handler(http.server.BaseHTTPRequestHandler):
    """Serves the sniffing fixtures. Protocol errors are the test's business."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # noqa: D102 - silence the test server
        pass

    def _reply(self, body: bytes, content_type: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        REQUESTS.append(self.path)
        routes = {
            "/page": (PAGE.encode(), "text/html; charset=utf-8"),
            "/og": (OG_PAGE.encode(), "text/html"),
            "/ld": (LD_PAGE.encode(), "text/html"),
            "/stream": (b"\x00\x01\x02not-really-mp4", "video/mp4"),
            # Fourteen times the sniff prefix: proves the fetch stops reading
            # once it knows the body is not HTML, instead of buffering it.
            "/big": (b"\x00" * (PREFIX_BYTES * 16), "video/mp4"),
            "/notes": (b"just text", "text/plain"),
        }
        payload = routes.get(self.path.split("?")[0])
        if payload is None:
            self.send_error(404)
            return
        self._reply(*payload)


class ServerFixture:
    def __enter__(self) -> "ServerFixture":
        class Reusable(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self.httpd = Reusable(("127.0.0.1", 0), _Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"


class _SiteExtractor(Extractor):
    """Stands in for a real site extractor: pins a host, claims nothing else."""

    name = "example"
    valid_urls = [r"^https://(?:www\.)?example\.com/watch\?v="]
    priority = 500

    async def extract(self, url: str) -> MediaInfo:
        return MediaInfo(id="abc", title="Example", webpage_url=url, extractor=self.name)


class _OtherSite(Extractor):
    name = "other"
    valid_urls = [r"^https://other\.example/"]
    priority = 10

    async def extract(self, url: str) -> MediaInfo:
        return MediaInfo(webpage_url=url, extractor=self.name)


class _Greedy(GenericExtractor):
    """A generic subclass that *claims* the top priority and must not get it."""

    priority = 9999


class TestExtractorBase(unittest.TestCase):
    def test_suitable_matches_any_pattern_case_insensitively(self) -> None:
        self.assertTrue(_SiteExtractor.suitable("https://EXAMPLE.com/watch?v=1"))
        self.assertFalse(_SiteExtractor.suitable("https://other.example/"))
        self.assertFalse(Extractor.suitable("https://example.com/"))

    def test_patterns_are_cached_per_class(self) -> None:
        first = _SiteExtractor._patterns()
        self.assertIs(first, _SiteExtractor._patterns())
        # A subclass must not inherit its parent's compiled tuple: its own
        # ``valid_urls`` would otherwise be silently ignored.
        class Child(_SiteExtractor):
            valid_urls = [r"^https://child\.example/"]

        self.assertIsNot(Child._patterns(), first)
        self.assertTrue(Child.suitable("https://child.example/x"))
        self.assertFalse(Child.suitable("https://example.com/watch?v=1"))

    def test_extract_sync_is_refused_inside_a_running_loop(self) -> None:
        async def inner() -> None:
            GenericExtractor().extract_sync("https://example.com/a.mp4")

        with self.assertRaises(RuntimeError):
            asyncio.run(inner())

    def test_extract_sync_runs_outside_a_loop(self) -> None:
        info = GenericExtractor().extract_sync("https://example.com/a.mp4")
        self.assertEqual(info.formats[0].url, "https://example.com/a.mp4")


class TestRegistry(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = ExtractorRegistry()

    def test_generic_is_registered_by_default(self) -> None:
        names = [type(e).__name__ for e in self.registry.list_all()]
        self.assertEqual(names, ["GenericExtractor"])

    def test_priority_ordering_with_generic_pinned_last(self) -> None:
        self.registry.register(_OtherSite())
        self.registry.register(_SiteExtractor())
        self.registry.register(_Greedy())
        all_ = self.registry.list_all()
        self.assertIsInstance(all_[-1], GenericExtractor)
        self.assertIsInstance(all_[-2], _Greedy)
        self.assertIsInstance(all_[-3], _OtherSite)
        self.assertIsInstance(all_[-4], _SiteExtractor)

    def test_reregistering_a_type_replaces_it(self) -> None:
        self.registry.register(_SiteExtractor())
        self.registry.register(_SiteExtractor())
        self.assertEqual(len([e for e in self.registry if isinstance(e, _SiteExtractor)]), 1)

    def test_match_routes_specific_then_generic(self) -> None:
        self.registry.register(_SiteExtractor())
        self.assertIsInstance(
            self.registry.match("https://example.com/watch?v=1"), _SiteExtractor
        )
        self.assertIsInstance(self.registry.match("https://nowhere.test/x"), GenericExtractor)

    def test_match_is_none_only_when_the_fallback_is_gone(self) -> None:
        self.registry.clear()
        self.assertIsNone(self.registry.match("https://example.com/watch?v=1"))
        self.registry.restore_fallback()
        self.assertIsNotNone(self.registry.match("https://example.com/watch?v=1"))

    def test_broken_pattern_does_not_hide_the_others(self) -> None:
        class Broken(Extractor):
            valid_urls = ["("]
            priority = 1000

            async def extract(self, url: str) -> MediaInfo:  # pragma: no cover
                return MediaInfo()

        self.registry.register(Broken())
        self.registry.register(_SiteExtractor())
        self.assertIsInstance(
            self.registry.match("https://example.com/watch?v=1"), _SiteExtractor
        )

    def test_unregister_removes_the_instance(self) -> None:
        instance = self.registry.register(_SiteExtractor())
        self.registry.unregister(instance)
        self.assertNotIn(instance, self.registry.list_all())

    def test_extract_uses_the_matched_extractor(self) -> None:
        self.registry.register(_SiteExtractor())
        info = asyncio.run(self.registry.extract("https://example.com/watch?v=1"))
        self.assertEqual(info.extractor, "example")
        self.assertEqual(info.id, "abc")

    def test_extract_without_any_extractor_still_returns_info(self) -> None:
        self.registry.clear()
        info = asyncio.run(self.registry.extract("https://nowhere.test/x"))
        self.assertEqual(info.webpage_url, "https://nowhere.test/x")
        self.assertEqual(info.formats, [])


class TestMediaInfo(unittest.TestCase):
    def test_roundtrip_preserves_nested_records(self) -> None:
        info = MediaInfo(
            id="id1",
            title="Title",
            ext="mp4",
            webpage_url="https://example.com/a",
            extractor="generic",
            duration=12.5,
            thumbnail="https://example.com/t.jpg",
            http_headers={"Referer": "https://example.com/"},
        )
        info.add_format(
            Format(
                url="https://example.com/a.mp4",
                format_id="720",
                height=720,
                tbr=2500.0,
                fragments=[Fragment(url="https://example.com/f1", duration=4.0)],
            )
        )
        info.entries.append(MediaInfo(id="child", title="Child"))
        info.subtitles.append(
            SubtitleTrack(url="https://example.com/a.vtt", language="en")
        )

        restored = MediaInfo.from_dict(info.to_dict())
        self.assertEqual(restored.to_dict(), info.to_dict())
        self.assertTrue(restored.is_playlist)
        self.assertEqual(restored.entries[0].id, "child")
        self.assertEqual(restored.subtitles[0].language, "en")
        self.assertEqual(restored.formats[0].fragments[0].url, "https://example.com/f1")

    def test_unknown_keys_are_ignored(self) -> None:
        restored = MediaInfo.from_dict({"id": "x", "something_new": 1, "formats": [{}]})
        self.assertEqual(restored.id, "x")
        self.assertEqual(restored.formats[0].url, "")

    def test_best_format_ranks_by_height_then_bitrate(self) -> None:
        info = MediaInfo()
        info.add_format(Format(url="u1", height=720, tbr=1000.0))
        info.add_format(Format(url="u2", height=1080, tbr=800.0))
        info.add_format(Format(url="u3", height=1080, tbr=2000.0))
        self.assertEqual(info.best_format.url, "u3")
        self.assertIsNone(MediaInfo().best_format)

    def test_from_entries_builds_a_playlist(self) -> None:
        playlist = MediaInfo.from_entries([MediaInfo(id="a"), MediaInfo(id="b")], title="List")
        self.assertTrue(playlist.is_playlist)
        self.assertEqual([e.id for e in playlist.entries], ["a", "b"])
        self.assertEqual(playlist.title, "List")


class TestYtDlpAdapter(unittest.TestCase):
    def test_available_returns_a_bool_and_is_cached(self) -> None:
        first = yt_dlp_adapter.available()
        self.assertIsInstance(first, bool)
        self.assertIs(yt_dlp_adapter.available(), first)

    def test_extract_degrades_to_none_without_yt_dlp(self) -> None:
        if yt_dlp_adapter.available():  # pragma: no cover - environment dependent
            self.skipTest("yt-dlp is installed in this environment")
        self.assertIsNone(yt_dlp_adapter.extract("https://example.com/watch?v=1"))
        self.assertIsNone(yt_dlp_adapter.extract_info("https://example.com/watch?v=1"))

    def test_info_dict_conversion_maps_the_documented_subset(self) -> None:
        info = yt_dlp_adapter.info_dict_to_media_info(
            {
                "id": "v1",
                "title": "Clip",
                "ext": "mp4",
                "webpage_url": "https://example.com/watch?v=v1",
                "extractor_key": "Example",
                "duration": 90.5,
                "thumbnail": "https://cdn.example.com/t.jpg",
                "http_headers": {"Referer": "https://example.com/"},
                "unknown_yt_dlp_key": object(),
                "formats": [
                    {"format_id": "18", "url": "https://cdn.example.com/18.mp4",
                     "height": 360, "vcodec": "avc1", "acodec": "mp4a"},
                    # No url and no fragments: dropped rather than kept empty.
                    {"format_id": "broken"},
                    # Storyboard/thumbnail sprites: images, not media.
                    {"format_id": "sb0", "url": "https://cdn.example.com/sb.jpg",
                     "protocol": "mhtml"},
                    {"format_id": "hls", "url": "https://cdn.example.com/i.m3u8",
                     "protocol": "m3u8_native",
                     "fragments": [{"url": "https://cdn.example.com/s1.ts", "duration": 4}]},
                ],
                "entries": [{"id": "child", "title": "Child"}],
                "subtitles": {
                    "en": [{"url": "https://cdn.example.com/en.vtt", "ext": "vtt"}],
                    "fr": [{"name": "no url"}],
                },
            }
        )
        self.assertEqual(info.extractor, "Example")
        self.assertEqual(len(info.formats), 2)
        self.assertEqual(info.formats[0].vcodec, "avc1")
        self.assertEqual(info.formats[1].protocol, "m3u8_native")
        self.assertEqual(info.formats[1].fragments[0].duration, 4.0)
        self.assertEqual(len(info.entries), 1)
        self.assertEqual(info.entries[0].title, "Child")
        self.assertEqual(len(info.subtitles), 1)
        self.assertEqual(info.subtitles[0].language, "en")

    def test_info_dict_conversion_tolerates_garbage(self) -> None:
        self.assertEqual(yt_dlp_adapter.info_dict_to_media_info({}).title, "")
        self.assertEqual(yt_dlp_adapter.info_dict_to_media_info({"duration": None}).duration, 0.0)
        # A non-dict input is coerced to an empty record rather than raising.
        self.assertEqual(yt_dlp_adapter.info_dict_to_media_info([]).formats, [])  # type: ignore[arg-type]


class TestGenericExtractor(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = ServerFixture().__enter__()

    def tearDown(self) -> None:
        self.fixture.__exit__(None, None, None)

    def test_direct_media_url_never_touches_the_network(self) -> None:
        self.assertTrue(is_direct_media_url("https://example.com/movie.mp4"))
        self.assertTrue(is_direct_media_url("https://example.com/MUSIC.MP3"))
        self.assertFalse(is_direct_media_url("https://example.com/watch?v=1"))

        info = asyncio.run(GenericExtractor().extract("https://cdn.example.com/movie.mp4"))
        self.assertEqual(info.ext, "mp4")
        self.assertEqual(info.title, "movie")
        self.assertEqual(info.formats[0].format_id, "direct")
        self.assertEqual(info.formats[0].url, "https://cdn.example.com/movie.mp4")

    def test_sniffs_html5_video_and_source_tags(self) -> None:
        info = asyncio.run(GenericExtractor().extract(f"{self.fixture.base}/page"))
        self.assertEqual(info.title, "Example Clip")
        urls = [f.url for f in info.formats]
        self.assertIn(f"{self.fixture.base}/media/clip.mp4", urls)
        self.assertIn(f"{self.fixture.base}/media/alt.webm", urls)
        self.assertIn(f"{self.fixture.base}/files/song.mp3", urls)
        self.assertEqual(info.ext, "mp4")
        self.assertEqual(info.thumbnail, f"{self.fixture.base}/poster.jpg")

    def test_opengraph_video_beats_inline_video(self) -> None:
        info = asyncio.run(GenericExtractor().extract(f"{self.fixture.base}/og"))
        self.assertEqual(info.title, "OG Title")
        self.assertTrue(info.formats[0].url.endswith("/og.mp4"))
        self.assertEqual(info.formats[0].format_id, "og-video")

    def test_ld_json_video_object_supplies_title_and_duration(self) -> None:
        info = asyncio.run(GenericExtractor().extract(f"{self.fixture.base}/ld"))
        self.assertEqual(info.title, "LD Clip")
        self.assertEqual(info.duration, 62.0)
        self.assertEqual(info.thumbnail, "https://cdn.example.com/ld.jpg")
        self.assertEqual(info.formats[0].url, "https://cdn.example.com/ld.mp4")

    def test_content_type_rung_identifies_a_direct_response(self) -> None:
        info = asyncio.run(GenericExtractor().extract(f"{self.fixture.base}/stream"))
        self.assertEqual(info.ext, "mp4")
        self.assertEqual(info.formats[0].url, f"{self.fixture.base}/stream")

    def test_non_media_body_yields_an_empty_but_valid_record(self) -> None:
        info = asyncio.run(GenericExtractor().extract(f"{self.fixture.base}/notes"))
        self.assertEqual(info.formats, [])
        self.assertEqual(info.webpage_url, f"{self.fixture.base}/notes")

    def test_network_failure_never_raises(self) -> None:
        info = asyncio.run(GenericExtractor().extract("http://127.0.0.1:1/nothing"))
        self.assertIsInstance(info, MediaInfo)
        self.assertEqual(info.formats, [])

    def test_absolute_urls_in_the_page_are_resolved(self) -> None:
        info = asyncio.run(
            GenericExtractor().extract(f"{self.fixture.base}/page?x=1")
        )
        self.assertTrue(all(f.url.startswith("http") for f in info.formats))

    def test_registry_routes_everything_to_generic(self) -> None:
        info = asyncio.run(registry.extract(f"{self.fixture.base}/page"))
        self.assertEqual(info.extractor, "generic")
        self.assertGreater(len(info.formats), 0)

    def test_file_name_is_taken_from_the_final_url(self) -> None:
        info = asyncio.run(GenericExtractor().extract(f"{self.fixture.base}/stream"))
        self.assertEqual(info.id, "stream")

    def test_a_media_response_is_read_only_as_far_as_the_prefix(self) -> None:
        """The memory contract behind sniffing.

        A URL with no extension is the common shape of a signed CDN link.
        Buffering four megabytes of it just to conclude "not HTML" would make
        parsing such a link cost real RAM, so the fetch stops at
        ``PREFIX_BYTES`` the moment the Content-Type says media.
        """
        result = asyncio.run(GenericExtractor()._fetch(f"{self.fixture.base}/big"))
        self.assertIsNotNone(result)
        body, _final_url, content_type = result
        self.assertEqual(content_type, "video/mp4")
        self.assertEqual(len(body), PREFIX_BYTES)
        self.assertLess(len(body), MAX_PAGE_BYTES)
        # …and it still identifies as media rather than returning nothing.
        info = asyncio.run(GenericExtractor().extract(f"{self.fixture.base}/big"))
        self.assertEqual(info.ext, "mp4")
        self.assertEqual(info.formats[0].url, f"{self.fixture.base}/big")


# --------------------------------------------------------------------------- #
# Site routing — which extractor claims which URL. No network.
# --------------------------------------------------------------------------- #


class TestSiteRouting(unittest.TestCase):
    def test_each_site_claims_only_the_urls_it_names(self) -> None:
        cases = {
            "https://www.bilibili.com/video/BV1xx411c7Xm": BilibiliExtractor,
            "https://m.bilibili.com/video/av170001": BilibiliExtractor,
            "https://www.bilibili.com/bangumi/play/ep123456": BilibiliExtractor,
            "https://b23.tv/abcd1234": BilibiliExtractor,
            "https://www.tiktok.com/@someone/video/7000000000000000000": TikTokExtractor,
            "https://vm.tiktok.com/ZMabcdef/": TikTokExtractor,
            "https://vt.tiktok.com/ZSxyz/": TikTokExtractor,
            "https://www.douyin.com/video/7000000000000000000": TikTokExtractor,
            "https://example.com/watch?v=1": GenericExtractor,
            "http://127.0.0.1/some/page": GenericExtractor,
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertIsInstance(registry.match(url), expected)

    def test_youtube_is_claimed_only_when_yt_dlp_can_service_it(self) -> None:
        # Registering unconditionally but routing conditionally is the point:
        # a checkout without yt-dlp must behave as though the class were gone.
        self.assertEqual(
            YtDlpExtractor.suitable("https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
            yt_dlp_adapter.available(),
        )
        matched = registry.match("https://youtu.be/dQw4w9WgXcQ")
        if yt_dlp_adapter.available():  # pragma: no cover - environment dependent
            self.assertIsInstance(matched, YtDlpExtractor)
        else:
            self.assertIsInstance(matched, GenericExtractor)

    def test_no_site_claims_a_plain_media_link(self) -> None:
        for url in (
            "https://cdn.example.com/a.mp4",
            "https://cdn.example.com/audio.m4a",
            "http://127.0.0.1:9/video.webm",
        ):
            with self.subTest(url=url):
                self.assertFalse(BilibiliExtractor.suitable(url))
                self.assertFalse(TikTokExtractor.suitable(url))


class TestBilibiliHelpers(unittest.TestCase):
    def test_pick_ids_reads_the_id_and_page_from_the_path(self) -> None:
        self.assertEqual(
            _pick_ids("https://www.bilibili.com/video/BV1xx411c7Xm"),
            ("BV1xx411c7Xm", 1),
        )
        self.assertEqual(
            _pick_ids("https://www.bilibili.com/video/BV1xx411c7Xm?p=3"),
            ("BV1xx411c7Xm", 3),
        )
        self.assertEqual(
            _pick_ids("https://www.bilibili.com/video/av170001"), ("av170001", 1)
        )
        # A bangumi page has no BV/av id, so it falls through to generic.
        self.assertEqual(
            _pick_ids("https://www.bilibili.com/bangumi/play/ep123"), ("", 0)
        )
        self.assertEqual(_pick_ids("https://example.com/"), ("", 0))

    def test_page_number_clamps_and_survives_nonsense(self) -> None:
        page_of = lambda query: _page_number(urlparse(f"https://x/y?{query}"))  # noqa: E731
        self.assertEqual(page_of("p=2"), 2)
        self.assertEqual(page_of("p=0"), 1)
        self.assertEqual(page_of("p=-5"), 1)
        self.assertEqual(page_of("p=abc"), 1)
        self.assertEqual(page_of(""), 1)

    def test_play_url_addresses_the_cid_of_the_requested_page(self) -> None:
        view = {
            "bvid": "BV1xx411c7Xm",
            "pages": [{"cid": 111}, {"cid": 222}, {"cid": 333}],
        }
        url = _play_url(view, 2, 1)
        self.assertIsNotNone(url)
        self.assertIn("bvid=BV1xx411c7Xm", url)
        self.assertIn("cid=222", url)
        self.assertIn("fnval=1", url)
        # An out-of-range ?p= resolves to the nearest real page rather than
        # asking the API for a cid that does not exist.
        self.assertIn("cid=333", _play_url(view, 99, 1))
        self.assertIsNone(_play_url({"bvid": "BV1xx411c7Xm"}, 1, 1))
        self.assertIsNone(_play_url({"pages": [{"cid": 1}]}, 1, 1))

    def test_progressive_renditions_declare_both_tracks(self) -> None:
        formats = _from_durl(
            {
                "durl": [
                    {"url": "https://cdn.example.com/a.mp4", "size": 1_000_000,
                     "length": 10_000}
                ],
                "width": 1920,
                "height": 1080,
            }
        )
        self.assertEqual(len(formats), 1)
        self.assertEqual(formats[0].vcodec, "avc1")
        self.assertEqual(formats[0].acodec, "mp4a.40.2")
        self.assertEqual(formats[0].height, 1080)
        # 1_000_000 bytes * 8 bits over 10_000 ms = 800 (kbps).
        self.assertAlmostEqual(formats[0].tbr, 800.0)
        self.assertEqual(_from_durl({}), [])
        self.assertEqual(_from_durl({"durl": [{"url": ""}]}), [])

    def test_dash_renditions_are_marked_with_the_track_they_carry(self) -> None:
        formats = _from_dash(
            {
                "dash": {
                    "video": [
                        {"id": 32, "baseUrl": "https://cdn/v.m4s",
                         "codecs": "avc1.640028", "width": 1920, "height": 1080,
                         "bandwidth": 4_000_000}
                    ],
                    "audio": [
                        {"id": 30280, "baseUrl": "https://cdn/a.m4s",
                         "codecs": "mp4a.40.2", "bandwidth": 128_000}
                    ],
                }
            }
        )
        video = [f for f in formats if f.acodec == "none"]
        audio = [f for f in formats if f.vcodec == "none"]
        self.assertEqual(len(video), 1)
        self.assertEqual(len(audio), 1)
        self.assertEqual(video[0].height, 1080)
        self.assertAlmostEqual(video[0].tbr, 4000.0)
        self.assertAlmostEqual(audio[0].tbr, 128.0)
        self.assertEqual(_from_dash({}), [])
        self.assertEqual(_from_dash({"dash": {}}), [])

    def test_a_multi_page_upload_becomes_a_parts_list(self) -> None:
        pages = [
            {"page": 1, "cid": 11, "part": "Intro", "duration": 30},
            {"page": 2, "cid": 22, "part": "Main", "duration": 90},
        ]
        entries = _part_entries(
            {"bvid": "BV1xx411c7Xm", "pages": pages}, "BV1xx411c7Xm"
        )
        self.assertEqual([e.title for e in entries], ["Intro", "Main"])
        self.assertEqual(
            entries[1].webpage_url,
            "https://www.bilibili.com/video/BV1xx411c7Xm?p=2",
        )
        self.assertEqual(entries[1].duration, 90.0)
        self.assertEqual(entries[0].id, "BV1xx411c7Xm-p1")
        # A single page is not a list, and an empty view is not either.
        self.assertEqual(_part_entries({"pages": [{"page": 1}]}, "BVx"), [])
        self.assertEqual(_part_entries({}, "BVx"), [])


class TestTikTokHelpers(unittest.TestCase):
    def test_each_hydration_shape_is_read_from_where_it_lives(self) -> None:
        universal = (
            '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">'
            '{"__DEFAULT_SCOPE__":{"webapp.video-detail":{"itemInfo":'
            '{"itemStruct":{"id":"7100000000000000000","desc":"hello"}}}}}'
            "</script>"
        )
        self.assertEqual(
            _dig_desc(_script_json(_SCRIPT_ID, universal)), "hello"
        )

        sigi = (
            '<script id="SIGI_STATE" type="application/json">'
            '{"ItemModule":{"7100000000000000001":{"desc":"sigi"}}}'
            "</script>"
        )
        self.assertEqual(_dig_desc(_script_json(_SIGI, sigi)), "sigi")

        router = (
            "<script>window._ROUTER_DATA = "
            '{"default":{"VideoDetail":{"itemStruct":{"desc":"router"}}}}'
            "</script>"
        )
        self.assertEqual(_dig_desc(_script_json(_ROUTER, router)), "router")

    def test_malformed_or_missing_scripts_yield_an_empty_payload(self) -> None:
        self.assertEqual(_script_json(_SCRIPT_ID, "<html></html>"), {})
        self.assertEqual(
            _script_json(_SCRIPT_ID, '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{oops</script>'),
            {},
        )
        self.assertEqual(
            _script_json(_SCRIPT_ID, '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">"str"</script>'),
            {},
        )

    def test_a_bare_struct_with_video_and_desc_is_found_without_a_wrapper(self) -> None:
        payload = {"anything": {"else": {"video": {"duration": 1}, "desc": "loose"}}}
        self.assertEqual(_item_struct(payload)["desc"], "loose")
        self.assertEqual(_item_struct({}), {})

    def test_stream_urls_flatten_every_address_shape_and_dedupe(self) -> None:
        item = {
            "video": {
                "playAddr": "https://cdn/a.mp4",
                "downloadAddr": {"url_list": ["https://cdn/b.mp4", "https://cdn/a.mp4"]},
                "bitrateInfo": [
                    {"PlayAddr": {"UrlList": ["https://cdn/c.mp4"]}},
                    {"playAddr": "https://cdn/a.mp4"},
                ],
            }
        }
        self.assertEqual(
            _stream_urls(item),
            ["https://cdn/a.mp4", "https://cdn/b.mp4", "https://cdn/c.mp4"],
        )
        self.assertEqual(_stream_urls({"video": {}}), [])

    def test_urls_rejects_relative_and_non_string_addresses(self) -> None:
        self.assertEqual(_urls("/relative/video.mp4"), [])
        self.assertEqual(_urls({"url": "/relative.mp4"}), [])
        self.assertEqual(_urls(None), [])
        self.assertEqual(_urls(["https://cdn/a.mp4", "not-a-url"]), ["https://cdn/a.mp4"])
        self.assertEqual(_urls({"urls": ["https://cdn/b.mp4"]}), ["https://cdn/b.mp4"])


def _dig_desc(item: dict) -> str:
    return str(item.get("desc") or "") or str(
        _item_struct(item).get("desc") or ""
    )


class TestPickFormat(unittest.TestCase):
    def test_a_muxed_stream_beats_a_bigger_silent_one(self) -> None:
        # DASH sites advertise the video-only rendition at a far higher
        # bitrate; taking max(tbr) would hand the user a file with no sound.
        info = MediaInfo()
        info.add_format(Format(url="silent", vcodec="avc1", acodec="none",
                               height=2160, tbr=20000.0))
        info.add_format(Format(url="muxed", vcodec="avc1", acodec="mp4a",
                               height=1080, tbr=3000.0))
        self.assertEqual(pick_format(info)["url"], "muxed")
        self.assertEqual(info.best_format.url, "muxed")

    def test_without_a_muxed_option_the_highest_bitrate_wins(self) -> None:
        info = MediaInfo()
        info.add_format(Format(url="low", vcodec="avc1", acodec="none",
                               height=720, tbr=1000.0))
        info.add_format(Format(url="high", vcodec="avc1", acodec="none",
                               height=1080, tbr=4000.0))
        self.assertEqual(pick_format(info)["url"], "high")

    def test_a_format_with_no_url_is_never_offered(self) -> None:
        self.assertIsNone(pick_format(MediaInfo()))
        self.assertIsNone(pick_format({"formats": [{"format_id": "broken"}]}))
        info = MediaInfo()
        info.add_format(Format(url="ok", vcodec="avc1", acodec="none", tbr=10.0))
        info.add_format(Format(url="", format_id="no-url"))
        self.assertEqual(pick_format(info)["url"], "ok")

    def test_the_bridge_payload_marks_the_recommended_format(self) -> None:
        from ol_downloader.core.server.serialise import media_info_to_dict

        info = MediaInfo(title="Clip", webpage_url="https://example.com/watch")
        info.add_format(
            Format(url="silent", vcodec="avc1", acodec="none", height=2160, tbr=9000.0)
        )
        info.add_format(
            Format(url="muxed", vcodec="avc1", acodec="mp4a", height=1080, tbr=3000.0)
        )
        data = media_info_to_dict(info)
        self.assertTrue(data["found"])
        self.assertEqual(len(data["format_labels"]), 2)
        self.assertEqual(data["best"]["url"], "muxed")
        # The empty case still answers in the documented shape.
        empty = media_info_to_dict(None)
        self.assertFalse(empty["found"])
        self.assertIsNone(empty["best"])


class TestChosenFormat(unittest.TestCase):
    """``source_from_plan`` must honour an explicit pick, and degrade safely."""

    def _info(self) -> MediaInfo:
        info = MediaInfo(title="Clip", webpage_url="https://example.com/watch")
        info.add_format(Format(url="https://cdn/720.mp4", format_id="v720",
                               vcodec="avc1", acodec="none", height=720,
                               ext="mp4", tbr=1000.0))
        info.add_format(Format(url="https://cdn/1080.mp4", format_id="v1080",
                               vcodec="avc1", acodec="none", height=1080,
                               ext="mp4", tbr=4000.0))
        info.add_format(Format(url="https://cdn/audio.m4a", format_id="a1",
                               vcodec="none", acodec="mp4a", ext="m4a",
                               tbr=128.0))
        return info

    def test_the_picked_rendition_is_the_one_downloaded(self) -> None:
        from ol_downloader.core.extract import source_from_plan

        plan = source_from_plan(self._info(), "https://example.com/watch", "v720")
        self.assertEqual(plan.url, "https://cdn/720.mp4")

    def test_no_choice_keeps_the_previous_best_behaviour(self) -> None:
        from ol_downloader.core.extract import source_from_plan

        plan = source_from_plan(self._info(), "https://example.com/watch")
        self.assertEqual(plan.url, "https://cdn/1080.mp4")

    def test_a_stale_format_id_falls_back_instead_of_failing(self) -> None:
        # The site can change its format list between parse and confirm; a
        # missing id must download something rather than raise.
        from ol_downloader.core.extract import source_from_plan

        plan = source_from_plan(self._info(), "https://example.com/watch", "gone")
        self.assertEqual(plan.url, "https://cdn/1080.mp4")

    def test_a_video_only_pick_still_carries_the_audio_track(self) -> None:
        from ol_downloader.core.extract import source_from_plan

        plan = source_from_plan(self._info(), "https://example.com/watch", "v720")
        self.assertEqual(plan.audio_url, "https://cdn/audio.m4a")
        self.assertTrue(plan.filename.endswith(".mp4"))


class TestResolve(unittest.TestCase):
    def setUp(self) -> None:
        REQUESTS.clear()
        self.fixture = ServerFixture().__enter__()

    def tearDown(self) -> None:
        self.fixture.__exit__(None, None, None)

    def test_page_urls_are_recognised_and_files_are_not(self) -> None:
        for url in (
            "https://x/watch",
            "https://x/a.html",
            "https://x/index.php",
            "https://x/download?v=1",
        ):
            with self.subTest(url=url):
                self.assertTrue(looks_like_page_url(url), url)
        for url in (
            "https://x/a.mp4",
            "https://x/a.pdf",
            "https://x/report.docx",
            "https://x/archive.zip",
        ):
            with self.subTest(url=url):
                self.assertFalse(looks_like_page_url(url), url)

    def test_a_direct_media_link_short_circuits_without_a_request(self) -> None:
        url = "https://cdn.example.com/does-not-exist.mp4"
        self.assertEqual(asyncio.run(resolve(url)), (url, {}))
        self.assertEqual(REQUESTS, [])

    def test_a_file_with_an_unknown_extension_is_not_sniffed(self) -> None:
        url = f"{self.fixture.base}/missing.pdf"
        self.assertEqual(asyncio.run(resolve(url)), (url, {}))
        self.assertEqual(REQUESTS, [])

    def test_a_page_resolves_to_the_media_it_advertises(self) -> None:
        url = f"{self.fixture.base}/page"
        fetch_url, headers = asyncio.run(resolve(url))
        self.assertEqual(fetch_url, f"{self.fixture.base}/media/clip.mp4")
        self.assertEqual(headers.get("Referer"), url)

    def test_a_page_with_no_media_keeps_its_own_url(self) -> None:
        url = f"{self.fixture.base}/notes"
        self.assertEqual(asyncio.run(resolve(url)), (url, {}))

    def test_an_unreachable_page_degrades_to_the_url_it_was_given(self) -> None:
        url = "http://127.0.0.1:1/watch"
        self.assertEqual(asyncio.run(resolve(url)), (url, {}))


class TestMergePlan(unittest.TestCase):
    """The plan a video-only + audio-only result produces."""

    @staticmethod
    def _info(*, muxed: bool = False, title: str = "Clip") -> MediaInfo:
        info = MediaInfo(title=title, webpage_url="https://example.com/watch")
        if muxed:
            info.add_format(
                Format(url="https://cdn/m.mp4", vcodec="avc1", acodec="mp4a",
                       height=720, tbr=2000.0, ext="mp4")
            )
        info.add_format(
            Format(url="https://cdn/v.mp4", vcodec="avc1", acodec="none",
                   height=1080, tbr=3000.0, ext="mp4", protocol="https")
        )
        info.add_format(
            Format(url="https://cdn/a.m4a", vcodec="none", acodec="mp4a",
                   tbr=128.0, ext="m4a", protocol="https")
        )
        return info

    def test_a_video_only_result_plans_a_merge(self) -> None:
        info = self._info()
        pair = info.merge_pair
        self.assertIsNotNone(pair)
        video, audio = pair
        self.assertEqual(video.url, "https://cdn/v.mp4")
        self.assertEqual(audio.url, "https://cdn/a.m4a")

        plan = source_from_plan(info, "https://example.com/watch")
        self.assertEqual(plan.url, "https://cdn/v.mp4")
        self.assertEqual(plan.audio_url, "https://cdn/a.m4a")
        self.assertEqual(plan.filename, "Clip.mp4")
        self.assertEqual(plan.headers["Referer"], "https://example.com/watch")

    def test_a_muxed_rendition_needs_no_merge(self) -> None:
        info = self._info(muxed=True)
        self.assertTrue(info.has_muxed_format)
        self.assertIsNone(info.merge_pair)
        plan = source_from_plan(info, "https://example.com/watch")
        self.assertEqual(plan.url, "https://cdn/m.mp4")
        self.assertEqual(plan.audio_url, "")

    def test_video_only_without_audio_stays_a_plain_download(self) -> None:
        info = MediaInfo(webpage_url="https://x/watch")
        info.add_format(Format(url="https://cdn/v.mp4", vcodec="avc1",
                               acodec="none", height=1080, ext="mp4",
                               protocol="https"))
        self.assertIsNone(info.merge_pair)
        plan = source_from_plan(info, "https://x/watch")
        self.assertEqual(plan.url, "https://cdn/v.mp4")
        self.assertEqual(plan.audio_url, "")

    def test_only_direct_http_renditions_are_merge_candidates(self) -> None:
        # An HLS manifest is not a file the engine can fetch; merging a
        # manifest is ffmpeg's own job, so it must not be offered.
        info = MediaInfo(webpage_url="https://x/watch")
        info.add_format(Format(url="https://cdn/v.m3u8", vcodec="avc1",
                               acodec="none", height=1080, protocol="m3u8_native"))
        info.add_format(Format(url="https://cdn/a.m3u8", vcodec="none",
                               acodec="mp4a", tbr=128.0, protocol="m3u8_native"))
        self.assertIsNone(info.merge_pair)

    def test_an_mp4_pair_is_preferred_over_a_higher_bitrate_webm(self) -> None:
        """A user asking for "the video" means one ``.mp4``.

        YouTube offers VP9/Opus at a higher bitrate than H.264/AAC; ranking on
        bitrate alone would mux to Matroska. An MP4-family pair wins when one
        exists, and only a video with no MP4 rendition falls back to ``.mkv``.
        """
        info = MediaInfo(title="T", webpage_url="https://x/watch")
        info.add_format(Format(url="https://cdn/v.webm", vcodec="vp9",
                               acodec="none", height=1080, tbr=9000.0,
                               ext="webm", protocol="https"))
        info.add_format(Format(url="https://cdn/v.mp4", vcodec="avc1",
                               acodec="none", height=720, tbr=2000.0,
                               ext="mp4", protocol="https"))
        info.add_format(Format(url="https://cdn/a.webm", vcodec="none",
                               acodec="opus", tbr=160.0, ext="webm",
                               protocol="https"))
        info.add_format(Format(url="https://cdn/a.m4a", vcodec="none",
                               acodec="mp4a", tbr=128.0, ext="m4a",
                               protocol="https"))
        video, audio = info.merge_pair
        self.assertEqual(video.url, "https://cdn/v.mp4")
        self.assertEqual(audio.url, "https://cdn/a.m4a")
        self.assertEqual(source_from_plan(info, "https://x/watch").filename, "T.mp4")

    def test_an_incompatible_pair_merges_into_mkv(self) -> None:
        info = MediaInfo(title="T", webpage_url="https://x/watch")
        info.add_format(Format(url="https://cdn/v.webm", vcodec="vp9",
                               acodec="none", height=1080, ext="webm",
                               protocol="https"))
        info.add_format(Format(url="https://cdn/a.webm", vcodec="none",
                               acodec="opus", tbr=128.0, ext="webm",
                               protocol="https"))
        self.assertEqual(source_from_plan(info, "https://x/watch").filename, "T.mkv")

    def test_a_missing_title_leaves_the_filename_empty(self) -> None:
        info = self._info(title="")
        self.assertEqual(source_from_plan(info, "https://x/watch").filename, "")


class TestQualityRows(unittest.TestCase):
    """The curated lists the popup renders instead of the raw format dump."""

    @staticmethod
    def _dash_info() -> MediaInfo:
        info = MediaInfo(title="T", webpage_url="https://x/watch")
        info.add_format(Format(url="v1080", vcodec="avc1", acodec="none",
                               height=1080, tbr=3000.0, ext="mp4",
                               protocol="https"))
        info.add_format(Format(url="v720", vcodec="avc1", acodec="none",
                               height=720, tbr=1500.0, ext="mp4",
                               protocol="https"))
        info.add_format(Format(url="a128", vcodec="none", acodec="mp4a",
                               tbr=128.0, ext="m4a", protocol="https"))
        info.add_format(Format(url="a64", vcodec="none", acodec="opus",
                               tbr=64.0, ext="webm", protocol="https"))
        return info

    def test_qualities_carry_audio_and_never_say_video_only(self) -> None:
        from ol_downloader.core.server.serialise import audio_rows, quality_rows

        rows = quality_rows(self._dash_info())
        self.assertEqual([row["label"] for row in rows], ["1080p", "720p"])
        for row in rows:
            self.assertEqual(row["audio_url"], "a128")  # best (m4a) audio attached
            self.assertEqual(row["ext"], "mp4")
            self.assertNotIn("only", row["label"])

        audios = audio_rows(self._dash_info())
        self.assertEqual([row["audio_url"] for row in audios], ["a128", "a64"])
        self.assertTrue(all("only" not in row["label"] for row in audios))

    def test_a_muxed_rendition_is_a_quality_with_no_separate_audio(self) -> None:
        from ol_downloader.core.server.serialise import quality_rows

        info = MediaInfo(title="T")
        info.add_format(Format(url="m", vcodec="avc1", acodec="mp4a",
                               height=480, ext="mp4", protocol="https"))
        rows = quality_rows(info)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["label"], "480p")
        self.assertEqual(rows[0]["audio_url"], "")

    def test_the_payload_exposes_the_curated_lists(self) -> None:
        from ol_downloader.core.server.serialise import media_info_to_dict

        data = media_info_to_dict(self._dash_info())
        self.assertEqual(len(data["qualities"]), 2)
        self.assertTrue(data["audios"])
        empty = media_info_to_dict(None)
        self.assertEqual(empty["qualities"], [])
        self.assertEqual(empty["audios"], [])


class TestSourceFrom(unittest.TestCase):
    def test_no_info_leaves_the_url_alone(self) -> None:
        self.assertEqual(source_from(None, "https://x/a"), ("https://x/a", {}))

    def test_a_parse_that_found_nothing_also_leaves_it_alone(self) -> None:
        info = MediaInfo(webpage_url="https://x/watch")
        self.assertEqual(
            source_from(info, "https://x/watch"), ("https://x/watch", {})
        )

    def test_a_found_stream_becomes_the_fetch_url_with_the_page_as_referer(self) -> None:
        page = "https://www.bilibili.com/video/BV1xx411c7Xm"
        info = MediaInfo(webpage_url=page, extractor="bilibili")
        info.add_format(Format(url="https://cdn.example.com/v.mp4"))
        info.http_headers = {"Referer": page, "Origin": "https://www.bilibili.com"}
        fetch_url, headers = source_from(info, page)
        self.assertEqual(fetch_url, "https://cdn.example.com/v.mp4")
        self.assertEqual(headers["Referer"], page)
        self.assertEqual(headers["Origin"], "https://www.bilibili.com")

    def test_extractor_headers_survive_even_when_the_url_was_not_rewritten(self) -> None:
        # A direct .mp4 the extractor looked at anyway: same URL back, but
        # whatever headers it set are still worth sending.
        info = MediaInfo(webpage_url="https://cdn.example.com/a.mp4")
        info.add_format(Format(url="https://cdn.example.com/a.mp4"))
        info.http_headers = {"Referer": "https://example.com/"}
        self.assertEqual(
            source_from(info, "https://cdn.example.com/a.mp4"),
            ("https://cdn.example.com/a.mp4", {"Referer": "https://example.com/"}),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
