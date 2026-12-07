"""Tests for the HLS protocol (``ol_downloader.core.protocols``).

Run with ``python -m pytest tests/test_m3u8.py`` or
``python tests/test_m3u8.py`` (no pytest required).

Two halves:

* **Parser** — pure functions over playlist text (RFC 8216 grammar), because
  every HLS bug eventually turns out to be a parsing bug.
* **End-to-end** — a local HTTP fixture serving master/media/byterange/AES
  playlists, driven through ``M3U8Task.prepare()``/``run()``, so the write
  strategy (buffer vs pre-allocate), the variant pick and the concat order are
  all exercised against real sockets.
"""

from __future__ import annotations

import asyncio
import http.server
import random
import shutil
import socketserver
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ol_downloader.core.model.task import TaskError, TaskOptions  # noqa: E402
from ol_downloader.core.protocols import (  # noqa: E402
    HttpProtocolHandler,
    M3U8ProtocolHandler,
    M3U8Task,
    create_task,
    registry,
)
from ol_downloader.core.protocols.hls_parser import (  # noqa: E402
    looks_like_playlist,
    parse,
    parse_attribute_list,
    parse_byte_range,
    select_variant,
)
from ol_downloader.core.protocols.m3u8 import (  # noqa: E402
    _derive_ts_name,
    _key_iv,
    _pkcs7_unpad,
    aes_available,
    probe,
)
from ol_downloader.core.model.serialization import step_from_dict  # noqa: E402
from ol_downloader.core.protocols.m3u8 import M3U8Step  # noqa: E402

RNG = random.Random(0x48534C)
INIT_SECTION = RNG.randbytes(16)
SEGMENTS = [RNG.randbytes(4096 + i * 137) for i in range(3)]
ALL_BIN = INIT_SECTION + b"".join(SEGMENTS)

PLAYLIST = "application/vnd.apple.mpegurl"

MEDIA_PLAYLIST = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-TARGETDURATION:4
#EXT-X-MEDIA-SEQUENCE:0
#EXTINF:4.0,title0
seg0.ts
#EXTINF:4.0,
seg1.ts
#EXTINF:4.0,
seg2.ts
#EXT-X-ENDLIST
"""

MASTER_PLAYLIST = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=640x360,CODECS="avc1.4d401e,mp4a.40.2"
low.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1920x1080,CODECS="avc1.640028,mp4a.40.2"
high.m3u8
"""

LOW_PLAYLIST = """#EXTM3U
#EXT-X-TARGETDURATION:4
#EXTINF:4.0,
seg0.ts
#EXT-X-ENDLIST
"""

HIGH_PLAYLIST = MEDIA_PLAYLIST

RANGE_PLAYLIST = """#EXTM3U
#EXT-X-TARGETDURATION:4
#EXTINF:4.0,
#EXT-X-BYTERANGE:100@0
all.bin
#EXTINF:4.0,
#EXT-X-BYTERANGE:200
all.bin
#EXTINF:4.0,
#EXT-X-BYTERANGE:300
all.bin
#EXT-X-ENDLIST
"""

MAP_PLAYLIST = f"""#EXTM3U
#EXT-X-TARGETDURATION:4
#EXT-X-MAP:URI="all.bin",BYTERANGE="{len(INIT_SECTION)}@0"
#EXTINF:4.0,
#EXT-X-BYTERANGE:{len(SEGMENTS[0])}@{len(INIT_SECTION)}
all.bin
#EXTINF:4.0,
#EXT-X-BYTERANGE:{len(SEGMENTS[1])}
all.bin
#EXTINF:4.0,
#EXT-X-BYTERANGE:{len(SEGMENTS[2])}
all.bin
#EXT-X-ENDLIST
"""

#: Declares 300 bytes for a resource that only holds 100 — a proxy or a broken
#: origin under-delivering a byte range. Without a per-segment check the
#: preallocated slot keeps its zero fill and the file "completes" with a hole.
SHORT_PLAYLIST = """#EXTM3U
#EXT-X-TARGETDURATION:4
#EXTINF:4.0,
#EXT-X-BYTERANGE:300@0
short.bin
#EXT-X-ENDLIST
"""

ENC_KEY = bytes(range(16))
ENC_IV_HEX = "000102030405060708090a0b0c0d0e0f"

ENCRYPTED_PLAYLIST = f"""#EXTM3U
#EXT-X-TARGETDURATION:4
#EXT-X-KEY:METHOD=AES-128,URI="enc.key",IV=0x{ENC_IV_HEX}
#EXTINF:4.0,
enc0.ts
#EXTINF:4.0,
enc1.ts
#EXT-X-ENDLIST
"""

DEFAULT_IV_PLAYLIST = """#EXTM3U
#EXT-X-TARGETDURATION:4
#EXT-X-MEDIA-SEQUENCE:7
#EXT-X-KEY:METHOD=AES-128,URI="enc.key"
#EXTINF:4.0,
defiv0.ts
#EXTINF:4.0,
defiv1.ts
#EXT-X-ENDLIST
"""


def _aes_encrypt(plain: bytes, key: bytes, iv: bytes) -> bytes:
    """PKCS#7 pad then AES-128-CBC encrypt (``cryptography`` does no padding)."""
    pad = 16 - (len(plain) % 16)
    data = plain + bytes([pad]) * pad
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return encryptor.update(data) + encryptor.finalize()


ROUTES: dict[str, tuple[bytes, str]] = {
    "/master.m3u8": (MASTER_PLAYLIST.encode(), PLAYLIST),
    "/high.m3u8": (HIGH_PLAYLIST.encode(), PLAYLIST),
    "/low.m3u8": (LOW_PLAYLIST.encode(), PLAYLIST),
    "/clear.m3u8": (MEDIA_PLAYLIST.encode(), PLAYLIST),
    "/range.m3u8": (RANGE_PLAYLIST.encode(), PLAYLIST),
    "/short.m3u8": (SHORT_PLAYLIST.encode(), PLAYLIST),
    "/map.m3u8": (MAP_PLAYLIST.encode(), PLAYLIST),
    "/enc.m3u8": (ENCRYPTED_PLAYLIST.encode(), PLAYLIST),
    "/defiv.m3u8": (DEFAULT_IV_PLAYLIST.encode(), PLAYLIST),
    "/seg0.ts": (SEGMENTS[0], "video/mp2t"),
    "/seg1.ts": (SEGMENTS[1], "video/mp2t"),
    "/seg2.ts": (SEGMENTS[2], "video/mp2t"),
    "/all.bin": (ALL_BIN, "application/octet-stream"),
    "/short.bin": (ALL_BIN[:100], "application/octet-stream"),
    "/enc.key": (ENC_KEY, "application/octet-stream"),
    "/not-hls.m3u8": (b"<html>definitely not a playlist</html>", "text/html"),
    "/empty.m3u8": (b"#EXTM3U\n#EXT-X-ENDLIST\n", PLAYLIST),
    "/broken.m3u8": (
        b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.0,\nmissing.ts\n#EXT-X-ENDLIST\n",
        PLAYLIST,
    ),
}
if aes_available():
    ROUTES["/enc0.ts"] = (
        _aes_encrypt(SEGMENTS[0], ENC_KEY, bytes.fromhex(ENC_IV_HEX)),
        "video/mp2t",
    )
    ROUTES["/enc1.ts"] = (
        _aes_encrypt(SEGMENTS[1], ENC_KEY, bytes.fromhex(ENC_IV_HEX)),
        "video/mp2t",
    )
    ROUTES["/defiv0.ts"] = (
        _aes_encrypt(SEGMENTS[0], ENC_KEY, (7).to_bytes(16, "big")),
        "video/mp2t",
    )
    ROUTES["/defiv1.ts"] = (
        _aes_encrypt(SEGMENTS[1], ENC_KEY, (8).to_bytes(16, "big")),
        "video/mp2t",
    )


class ServerFixture:
    def __enter__(self) -> "ServerFixture":
        fixture = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # noqa: D102 - silence the test server
                pass

            def _send(self, status: int, body: bytes, ctype: str, extra=None) -> None:
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                path = self.path.split("?")[0]
                entry = fixture.routes.get(path)
                if entry is None:
                    self.send_error(404)
                    return
                body, ctype = entry
                rng = self.headers.get("Range")
                if rng:
                    start_s, _, end_s = rng.partition("=")[2].partition("-")
                    start = int(start_s) if start_s else 0
                    end = int(end_s) if end_s else len(body) - 1
                    end = min(end, len(body) - 1)
                    chunk = body[start : end + 1]
                    self._send(
                        206,
                        chunk,
                        ctype,
                        {"Content-Range": f"bytes {start}-{end}/{len(body)}",
                         "Accept-Ranges": "bytes"},
                    )
                    return
                self._send(200, body, ctype, {"Accept-Ranges": "bytes"})

        class Reusable(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self.routes = ROUTES
        self.httpd = Reusable(("127.0.0.1", 0), Handler)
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


def _options(url: str, folder: str, **overrides) -> TaskOptions:
    defaults = {"url": url, "output_folder": folder, "max_retries": 0}
    defaults.update(overrides)
    return TaskOptions(**defaults)


async def _download(url: str, folder: str, **overrides) -> tuple[M3U8Task, Path]:
    task = M3U8Task("stream", _options(url, folder, **overrides))
    await task.prepare()
    await task.run()
    assert task.status.name == "COMPLETED", f"status={task.status} err={task.error}"
    return task, Path(task.output_path)


class TestParser(unittest.TestCase):
    def test_attribute_list_keeps_quoted_commas(self) -> None:
        attrs = parse_attribute_list(
            'BANDWIDTH=1280000,CODECS="avc1.4d401e,mp4a.40.2",RESOLUTION=640x360'
        )
        self.assertEqual(attrs["CODECS"], "avc1.4d401e,mp4a.40.2")
        self.assertEqual(attrs["BANDWIDTH"], "1280000")
        self.assertEqual(attrs["RESOLUTION"], "640x360")

    def test_byte_range_implicit_offset_continues_the_previous_one(self) -> None:
        first = parse_byte_range("100@0")
        self.assertEqual((first.length, first.offset, first.end), (100, 0, 99))
        second = parse_byte_range("200", (first.offset or 0) + first.length)
        self.assertEqual((second.length, second.offset, second.end), (200, 100, 299))
        self.assertIsNone(parse_byte_range("not-a-range"))

    def test_master_playlist_parses_variants_and_renditions(self) -> None:
        playlist = parse(
            "#EXTM3U\n"
            '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",'
            'LANGUAGE="en",DEFAULT=YES,URI="audio/en.m3u8"\n'
            "#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1920x1080,"
            'CODECS="avc1.640028,mp4a.40.2",FRAME-RATE=29.970,AUDIO="aud"\n'
            "v/1080.m3u8\n",
            "http://cdn.example.com/master.m3u8",
        )
        self.assertTrue(playlist.is_master)
        self.assertEqual(len(playlist.variants), 1)
        variant = playlist.variants[0]
        self.assertEqual(variant.bandwidth, 2000000)
        self.assertEqual((variant.width, variant.height), (1920, 1080))
        self.assertEqual(variant.resolution, "1920x1080")
        self.assertEqual(variant.frame_rate, 29.97)
        self.assertEqual(variant.uri, "http://cdn.example.com/v/1080.m3u8")
        self.assertEqual(playlist.media[0].language, "en")
        self.assertTrue(playlist.media[0].default)
        self.assertEqual(playlist.media[0].uri, "http://cdn.example.com/audio/en.m3u8")

    def test_media_playlist_state_tags(self) -> None:
        playlist = parse(
            "#EXTM3U\n"
            "#EXT-X-VERSION:4\n"
            "#EXT-X-TARGETDURATION:6\n"
            "#EXT-X-MEDIA-SEQUENCE:42\n"
            "#EXT-X-KEY:METHOD=AES-128,URI=\"k.key\",IV=0x01\n"
            "#EXTINF:6.5,part one\n"
            "s0.ts\n"
            "#EXT-X-DISCONTINUITY\n"
            "#EXTINF:6.0,\n"
            "s1.ts\n"
            "#EXT-X-ENDLIST\n",
            "http://cdn.example.com/media.m3u8",
        )
        self.assertFalse(playlist.is_master)
        self.assertEqual(playlist.version, 4)
        self.assertEqual(playlist.target_duration, 6.0)
        self.assertEqual(playlist.media_sequence, 42)
        self.assertTrue(playlist.endlist)
        self.assertAlmostEqual(playlist.total_duration, 12.5)
        self.assertEqual([s.sequence for s in playlist.segments], [42, 43])
        self.assertEqual(playlist.segments[0].title, "part one")
        self.assertTrue(playlist.segments[1].discontinuity)
        self.assertEqual(playlist.segments[0].key.uri, "http://cdn.example.com/k.key")
        self.assertEqual(playlist.segments[0].key.iv, "0x01")
        self.assertEqual(
            playlist.segments[0].uri, "http://cdn.example.com/s0.ts"
        )

    def test_key_method_none_clears_encryption(self) -> None:
        playlist = parse(
            "#EXTM3U\n"
            "#EXT-X-KEY:METHOD=AES-128,URI=\"k.key\"\n"
            "#EXTINF:1,\ne0.ts\n"
            "#EXT-X-KEY:METHOD=NONE\n"
            "#EXTINF:1,\ne1.ts\n",
            "http://cdn.example.com/x.m3u8",
        )
        self.assertIsNotNone(playlist.segments[0].key)
        self.assertIsNone(playlist.segments[1].key)

    def test_map_applies_to_segments_and_playlist_level(self) -> None:
        playlist = parse(
            "#EXTM3U\n"
            '#EXT-X-MAP:URI="init.mp4",BYTERANGE="800@0"\n'
            "#EXTINF:1,\ns0.m4s\n",
            "http://cdn.example.com/x.m3u8",
        )
        self.assertIsNotNone(playlist.init)
        self.assertEqual(playlist.init.uri, "http://cdn.example.com/init.mp4")
        self.assertEqual(playlist.init.byterange.length, 800)
        self.assertIs(playlist.segments[0].init, playlist.init)

    def test_unknown_tags_and_garbage_do_not_raise(self) -> None:
        playlist = parse(
            "#EXTM3U\n#EXT-X-FUTURE-TAG:whatever\n#EXTINF:not-a-number,\ns0.ts\n",
            "http://cdn.example.com/x.m3u8",
        )
        self.assertEqual(len(playlist.segments), 1)
        self.assertEqual(playlist.segments[0].duration, 0.0)
        self.assertEqual(parse("").segments, [])

    def test_select_variant_prefers_height_then_bandwidth(self) -> None:
        playlist = parse(MASTER_PLAYLIST, "http://cdn.example.com/master.m3u8")
        self.assertEqual(select_variant(playlist).bandwidth, 2000000)
        self.assertEqual(select_variant(playlist, bandwidth=500000).bandwidth, 500000)
        # No exact hit: closest *lower* bandwidth wins rather than the top.
        self.assertEqual(select_variant(playlist, bandwidth=600000).bandwidth, 500000)
        self.assertEqual(select_variant(playlist, height=360).bandwidth, 500000)
        self.assertIsNone(select_variant(parse("#EXTM3U\n")))

    def test_looks_like_playlist_accepts_body_and_content_type(self) -> None:
        self.assertTrue(looks_like_playlist("#EXTM3U\n#EXTINF:1,\ns.ts\n"))
        self.assertTrue(looks_like_playlist("<html></html>", PLAYLIST))
        self.assertTrue(looks_like_playlist("", "audio/x-mpegurl"))
        self.assertFalse(looks_like_playlist("<html></html>", "text/html"))
        self.assertFalse(looks_like_playlist("#not-a-playlist"))


class TestHelpers(unittest.TestCase):
    def test_key_iv_from_tag_and_from_sequence(self) -> None:
        self.assertEqual(_key_iv("", 5), (5).to_bytes(16, "big"))
        self.assertEqual(_key_iv("0x0102", 0), b"\x00" * 14 + b"\x01\x02")
        self.assertEqual(_key_iv("0102", 0), b"\x00" * 14 + b"\x01\x02")
        seventeen = bytes(range(17))
        self.assertEqual(_key_iv("0x" + seventeen.hex(), 0), seventeen[-16:])
        with self.assertRaises(TaskError) as caught:
            _key_iv("not-hex", 0)
        self.assertEqual(caught.exception.code, "bad_iv")
        self.assertFalse(caught.exception.retryable)

    def test_pkcs7_unpad_is_lenient(self) -> None:
        self.assertEqual(_pkcs7_unpad(b"hello" + b"\x03" * 3), b"hello")
        self.assertEqual(_pkcs7_unpad(b"clear text"), b"clear text")
        self.assertEqual(_pkcs7_unpad(b""), b"")
        self.assertEqual(_pkcs7_unpad(b"ends with \x01"), b"ends with ")

    def test_output_name_is_derived_from_the_playlist(self) -> None:
        self.assertEqual(_derive_ts_name("http://cdn.example.com/v/movie.m3u8"), "movie.ts")
        self.assertEqual(_derive_ts_name("http://cdn.example.com/v/movie.ts"), "movie.ts")
        self.assertEqual(_derive_ts_name("http://cdn.example.com/v/movie.m3u8?x=1"), "movie.ts")

    def test_aes_availability_is_a_boolean(self) -> None:
        self.assertIsInstance(aes_available(), bool)


class TestRouting(unittest.TestCase):
    def test_m3u8_beats_http_for_playlist_urls(self) -> None:
        self.assertEqual([h.name for h in registry.handlers], ["m3u8", "http"])
        self.assertIsInstance(
            registry.match("https://cdn.example.com/master.m3u8"), M3U8ProtocolHandler
        )
        self.assertIsInstance(
            registry.match("https://cdn.example.com/movie.mp4"), HttpProtocolHandler
        )

    def test_match_is_case_and_query_insensitive(self) -> None:
        handler = M3U8ProtocolHandler()
        self.assertTrue(handler.match("http://cdn.example.com/a.M3U8"))
        self.assertTrue(handler.match("https://cdn.example.com/a.m3u8?token=1"))
        self.assertFalse(handler.match("https://cdn.example.com/a.mp4"))
        self.assertFalse(handler.match("https://cdn.example.com/a"))
        self.assertTrue(handler.match_passive("https://cdn.example.com/x.m3u8?y=1"))

    def test_registry_ranks_m3u8_above_http(self) -> None:
        self.assertGreater(M3U8ProtocolHandler.priority, HttpProtocolHandler.priority)
        self.assertFalse(M3U8ProtocolHandler.capabilities.supports_range)
        self.assertTrue(M3U8ProtocolHandler.capabilities.supports_pause)

    def test_create_task_builds_the_matching_subclass(self) -> None:
        options = TaskOptions(url="http://x/a.m3u8", output_folder=".")
        self.assertIsInstance(create_task(options.url, options), M3U8Task)
        plain = TaskOptions(url="http://x/a.mp4", output_folder=".")
        self.assertNotIsInstance(create_task(plain.url, plain), M3U8Task)


class TestStepSerialization(unittest.TestCase):
    def test_roundtrip_restores_every_persisted_field(self) -> None:
        step = M3U8Step(
            index=3,
            url="http://cdn.example.com/s3.ts",
            path="/tmp/out.ts",
            buffer_path="/tmp/out.ts.hls/00004.buf",
            fetch_start=16,
            fetch_end=4111,
            out_offset=-1,
            headers={"Range": "bytes=16-4111"},
            key_method="AES-128",
            key_uri="http://cdn.example.com/k.key",
            key_iv="0x01",
            sequence=7,
            total=4096,
            step_id="task-s3",
            step_index=3,
        )
        data = step.to_dict()
        self.assertEqual(data["type"], "ol_downloader.core.protocols.m3u8.M3U8Step")

        restored = step_from_dict(data)
        self.assertIsInstance(restored, M3U8Step)
        self.assertEqual(restored.to_dict(), data)
        self.assertEqual(restored.index, 3)
        self.assertEqual(restored.buffer_path, "/tmp/out.ts.hls/00004.buf")
        self.assertEqual(restored.key_uri, "http://cdn.example.com/k.key")
        self.assertEqual(restored.headers, {"Range": "bytes=16-4111"})
        # Non-persisted collaborators are dropped rather than pickled.
        self.assertIsNone(restored.options)
        self.assertEqual(restored.shared, {})


class TestProbe(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = ServerFixture().__enter__()
        self.folder = tempfile.mkdtemp(prefix="oldl-m3u8-")

    def tearDown(self) -> None:
        self.fixture.__exit__(None, None, None)
        shutil.rmtree(self.folder, ignore_errors=True)

    def _probe(self, path: str):
        return asyncio.run(probe(f"{self.fixture.base}{path}", _options("x", self.folder)))

    def test_media_playlist_reports_segments_and_unknown_size(self) -> None:
        result = self._probe("/clear.m3u8")
        self.assertEqual(len(result.segments), 3)
        self.assertEqual(result.size, 0)
        self.assertFalse(result.supports_range)
        self.assertEqual(result.file_name, "clear.ts")
        hls = result.extra["hls"]
        self.assertEqual(hls["duration"], 12.0)
        self.assertFalse(hls["encrypted"])
        self.assertFalse(hls["total_known"])
        self.assertEqual(hls["segments"][2]["url"], f"{self.fixture.base}/seg2.ts")

    def test_master_playlist_resolves_to_the_highest_bandwidth_variant(self) -> None:
        result = self._probe("/master.m3u8")
        hls = result.extra["hls"]
        self.assertEqual(hls["bandwidth"], 2000000)
        self.assertEqual(len(result.segments), 3)
        self.assertTrue(result.segments[0].url.endswith("/seg0.ts"))

    def test_bandwidth_hint_pins_a_lower_variant(self) -> None:
        result = self._probe("/master.m3u8?bandwidth=500000")
        self.assertEqual(result.extra["hls"]["bandwidth"], 500000)
        self.assertEqual(len(result.segments), 1)

    def test_byterange_playlist_reports_a_known_size(self) -> None:
        result = self._probe("/range.m3u8")
        self.assertEqual(result.size, 600)
        self.assertTrue(result.supports_range)
        self.assertTrue(result.extra["hls"]["total_known"])
        self.assertEqual(result.segments[1].start, 100)
        self.assertEqual(result.segments[1].end, 299)
        self.assertEqual(result.segments[1].headers["Range"], "bytes=100-299")

    def test_init_section_is_reported_and_counted(self) -> None:
        result = self._probe("/map.m3u8")
        hls = result.extra["hls"]
        self.assertEqual(hls["init"]["url"], f"{self.fixture.base}/all.bin")
        self.assertEqual(hls["init"]["end"], len(INIT_SECTION) - 1)
        self.assertEqual(result.size, len(ALL_BIN))
        self.assertTrue(result.supports_range)

    def test_encrypted_playlist_is_flagged(self) -> None:
        result = self._probe("/enc.m3u8")
        hls = result.extra["hls"]
        self.assertTrue(hls["encrypted"])
        self.assertFalse(hls["total_known"])
        self.assertEqual(hls["segments"][0]["key"]["method"], "AES-128")
        self.assertEqual(hls["segments"][0]["key"]["iv"], f"0x{ENC_IV_HEX}")

    def test_non_playlist_body_is_rejected(self) -> None:
        with self.assertRaises(TaskError) as caught:
            self._probe("/not-hls.m3u8")
        self.assertEqual(caught.exception.code, "not_hls")
        self.assertFalse(caught.exception.retryable)

    def test_playlist_without_segments_is_rejected(self) -> None:
        with self.assertRaises(TaskError) as caught:
            self._probe("/empty.m3u8")
        self.assertEqual(caught.exception.code, "no_segments")


class TestDownload(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = ServerFixture().__enter__()
        self.folder = tempfile.mkdtemp(prefix="oldl-m3u8-")

    def tearDown(self) -> None:
        self.fixture.__exit__(None, None, None)
        shutil.rmtree(self.folder, ignore_errors=True)

    def test_buffer_mode_concatenates_in_playlist_order(self) -> None:
        task, out = asyncio.run(_download(f"{self.fixture.base}/clear.m3u8", self.folder))
        self.assertEqual(task.mode, "buffer")
        self.assertEqual(out.read_bytes(), b"".join(SEGMENTS))
        self.assertEqual(out.name, "clear.ts")
        self.assertFalse(Path(task.buffer_dir).exists(), "buffers must be cleaned up")
        self.assertEqual(task.received, len(b"".join(SEGMENTS)))
        # Segment sizes are unknown until they land, so no total is declared.
        self.assertEqual(task.file_size, 0)

    def test_master_playlist_downloads_the_selected_variant(self) -> None:
        task, out = asyncio.run(_download(f"{self.fixture.base}/master.m3u8", self.folder))
        self.assertEqual(out.read_bytes(), b"".join(SEGMENTS))

        _, low = asyncio.run(
            _download(f"{self.fixture.base}/master.m3u8?bandwidth=500000", self.folder)
        )
        self.assertEqual(low.read_bytes(), SEGMENTS[0])

    def test_preallocate_mode_writes_positioned_without_a_merge(self) -> None:
        task, out = asyncio.run(_download(f"{self.fixture.base}/range.m3u8", self.folder))
        self.assertEqual(task.mode, "preallocate")
        self.assertEqual(out.read_bytes(), ALL_BIN[:600])
        self.assertEqual(out.stat().st_size, 600)
        self.assertFalse(Path(task.buffer_dir).exists())

    def test_init_section_is_written_first(self) -> None:
        task, out = asyncio.run(_download(f"{self.fixture.base}/map.m3u8", self.folder))
        self.assertEqual(task.mode, "preallocate")
        self.assertEqual(out.read_bytes(), ALL_BIN)
        self.assertEqual(len(task.steps), 4)
        self.assertEqual(task.steps[0].index, -1)

    @unittest.skipUnless(aes_available(), "cryptography is not installed")
    def test_aes_128_with_explicit_iv(self) -> None:
        task, out = asyncio.run(_download(f"{self.fixture.base}/enc.m3u8", self.folder))
        self.assertEqual(task.mode, "buffer")
        self.assertEqual(out.read_bytes(), SEGMENTS[0] + SEGMENTS[1])

    @unittest.skipUnless(aes_available(), "cryptography is not installed")
    def test_aes_128_defaults_the_iv_to_the_media_sequence(self) -> None:
        task, out = asyncio.run(_download(f"{self.fixture.base}/defiv.m3u8", self.folder))
        self.assertEqual(out.read_bytes(), SEGMENTS[0] + SEGMENTS[1])

    @unittest.skipUnless(aes_available(), "cryptography is not installed")
    def test_encrypted_stream_fails_fast_without_the_optional_dependency(self) -> None:
        with mock.patch("ol_downloader.core.protocols.m3u8.aes_available", return_value=False):
            task = M3U8Task("stream", _options(f"{self.fixture.base}/enc.m3u8", self.folder))
            with self.assertRaises(TaskError) as caught:
                asyncio.run(task.prepare())
        self.assertEqual(caught.exception.code, "no_aes")
        self.assertFalse(caught.exception.retryable)

    def test_a_short_byte_range_fails_instead_of_leaving_a_hole(self) -> None:
        """The playlist promised 300 bytes; the origin only has 100.

        In preallocate mode the slot was zero-filled, so the file looks the
        right length — the retry must be triggered by the byte count, not by
        the file size.
        """

        async def main() -> TaskError:
            task = M3U8Task("stream", _options(f"{self.fixture.base}/short.m3u8", self.folder))
            await task.prepare()
            try:
                await task.run()
            except TaskError as exc:
                return exc
            raise AssertionError("the short segment should have failed the task")

        error = asyncio.run(main())
        # The retry wrapper relabels exhausted attempts as ``network``; what
        # matters is that the short read was detected and retried at all.
        self.assertIn("byte range completed", str(error))
        self.assertTrue(error.retryable)

    def test_missing_segment_fails_the_task_without_retrying(self) -> None:
        async def main() -> TaskError:
            task = M3U8Task("stream", _options(f"{self.fixture.base}/broken.m3u8", self.folder))
            await task.prepare()
            try:
                await task.run()
            except TaskError as exc:
                return exc
            raise AssertionError("the missing segment should have failed the task")

        error = asyncio.run(main())
        self.assertEqual(error.code, "http_404")
        self.assertFalse(error.retryable)

    def test_close_drops_buffers_so_a_resume_refetches(self) -> None:
        async def main() -> None:
            task = M3U8Task("stream", _options(f"{self.fixture.base}/clear.m3u8", self.folder))
            await task.prepare()
            step = task.steps[0]
            step.set_status(step.status.COMPLETED)
            Path(step.buffer_path).parent.mkdir(parents=True, exist_ok=True)
            Path(step.buffer_path).write_bytes(b"cached")
            return task

        task = asyncio.run(main())
        step = task.steps[0]
        self.assertTrue(task._step_done(step))
        task.close()
        self.assertFalse(Path(task.buffer_dir).exists())
        self.assertFalse(task._step_done(step), "a wiped buffer must be re-downloaded")

    def test_second_run_reuses_a_completed_buffer(self) -> None:
        async def main() -> None:
            task = M3U8Task("stream", _options(f"{self.fixture.base}/clear.m3u8", self.folder))
            await task.prepare()
            step = task.steps[0]
            step.set_status(step.status.COMPLETED)
            Path(step.buffer_path).parent.mkdir(parents=True, exist_ok=True)
            Path(step.buffer_path).write_bytes(SEGMENTS[0])
            return task

        task = asyncio.run(main())
        self.assertTrue(task._step_done(task.steps[0]))
        self.assertFalse(task._step_done(task.steps[1]))

    def test_repeated_downloads_never_clobber_each_other(self) -> None:
        _, first = asyncio.run(_download(f"{self.fixture.base}/clear.m3u8", self.folder))
        _, second = asyncio.run(_download(f"{self.fixture.base}/clear.m3u8", self.folder))
        self.assertNotEqual(first, second)
        self.assertEqual(first.read_bytes(), second.read_bytes())


if __name__ == "__main__":
    unittest.main(verbosity=2)
