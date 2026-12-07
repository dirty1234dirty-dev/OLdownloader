"""Tests for the loopback bridge (``ol_downloader.core.server``).

Run with ``python -m unittest tests.test_server`` or plain discovery — no
pytest, no display, no internet.

What is covered here, in the order the module grew:

* the security decisions that only exist in code (loopback host, token,
  CORS allow-list, pair rate limit) — these are the ones a refactor can
  silently undo without any test noticing;
* the route table over a real socket on an ephemeral port, because "the
  handler returns 401" and "the middleware returns 401 before the handler"
  are different claims and only the socket can tell them apart;
* the one thing that makes the whole feature worth having: a watch page
  arriving from the extension must leave as a *media* URL, not as HTML.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import socketserver
import sys
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import aiohttp  # noqa: E402

from ol_downloader.core.config.cfg import config  # noqa: E402
from ol_downloader.core.engine.runner import LoopRunner  # noqa: E402
from ol_downloader.core.protocols import create_task  # noqa: E402
from ol_downloader.core.server import (  # noqa: E402
    BridgeHost,
    BridgeServer,
    PROTOCOL_VERSION,
    wire_service,
)
from ol_downloader.core.server.bridge import (  # noqa: E402
    CAPTURE_LIMIT,
    PAIR_ATTEMPTS,
    _origin_allowed,
)
from ol_downloader.core.signal import Signal  # noqa: E402

# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #

PAGE = b"""<!doctype html>
<html><head><title>Bridge Fixture</title></head>
<body><video src="/media/clip.mp4"></video></body></html>"""


class _PageHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # noqa: D801 - silence the fixture server
        pass

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/page"):
            body, ctype = PAGE, "text/html; charset=utf-8"
        elif self.path.startswith("/media/clip.mp4"):
            body, ctype = b"\x00\x00\x00\x18ftypmp42", "video/mp4"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _Fixture:
    """A second loopback HTTP server: the page the extension pasted."""

    def __enter__(self) -> "_Fixture":
        class Reusable(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self.httpd = Reusable(("127.0.0.1", 0), _PageHandler)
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

    @property
    def page_url(self) -> str:
        return f"{self.base}/page"


class _StubService:
    """Records what the bridge asked it to do. No engine, no disk, no network."""

    # Class attributes, not assignments in ``__init__``: ``Signal`` is a
    # *non-data* descriptor, so an instance attribute of the same name would
    # shadow it and hand callers a bare ``Signal`` with no ``emit``.
    taskAdded = Signal()
    taskRemoved = Signal()
    taskCompleted = Signal()
    taskFailed = Signal()
    taskPaused = Signal()
    taskStarted = Signal()
    tasksChanged = Signal()
    taskProgressed = Signal()

    def __init__(self) -> None:
        self._tasks: dict[str, Any] = {}
        self.added: list[Any] = []
        self.actions: list[tuple[str, str]] = []
        self.queue = SimpleNamespace(max_task_num=4)
        self.meter = SimpleNamespace(speed=0.0, limit=0.0, history=lambda: [])

    def tasks(self) -> list[Any]:
        return list(self._tasks.values())

    def get(self, task_id: str) -> Any:
        return self._tasks.get(task_id)

    def add(self, task: Any) -> Any:
        self._tasks[task.task_id] = task
        self.added.append(task)
        self.taskAdded.emit(task)
        return task

    def pause(self, task_id: str) -> None:
        self.actions.append(("pause", task_id))

    def start(self, task_id: str) -> None:
        self.actions.append(("start", task_id))

    def delete(self, task_id: str, *, remove_files: bool = False) -> None:
        self.actions.append(("delete" if remove_files else "remove", task_id))
        self._tasks.pop(task_id, None)

    def redownload(self, task_id: str) -> None:
        self.actions.append(("redownload", task_id))


_ORIGINAL_PATH: str | None = None
_ORIGINAL_TOKEN: str | None = None
_FIXTURE: _Fixture | None = None


def setUpModule() -> None:  # noqa: N802 - unittest hook name
    global _ORIGINAL_PATH, _ORIGINAL_TOKEN, _FIXTURE
    # `pair_code()` mints and saves a token; with no path `save()` is a
    # no-op, which is what keeps this module out of the real user config.
    _ORIGINAL_PATH = config.path
    _ORIGINAL_TOKEN = str(config.bridge_token.value)
    config.path = ""
    config.ensure_bridge_token()
    _FIXTURE = _Fixture().__enter__()


def tearDownModule() -> None:  # noqa: N802 - unittest hook name
    global _FIXTURE
    if _FIXTURE is not None:
        _FIXTURE.__exit__(None, None, None)
        _FIXTURE = None
    if _ORIGINAL_TOKEN is not None:
        config.bridge_token.value = _ORIGINAL_TOKEN
    config.path = _ORIGINAL_PATH or ""


def _wrong_code() -> str:
    code = config.pair_code()
    return "000000" if code != "000000" else "000001"


# --------------------------------------------------------------------------- #
# Pure policy — no sockets
# --------------------------------------------------------------------------- #


class OriginAndHostPolicyTests(unittest.TestCase):
    def test_only_loopback_and_extension_origins_are_reflected(self) -> None:
        for allowed in (
            "http://127.0.0.1:9876",
            "http://localhost:9876",
            "http://[::1]:9876",
            "chrome-extension://abcdefghijklmnop",
            "moz-extension://uuid",
            "safari-web-extension://x",
            "ms-browser-extension://x",
        ):
            self.assertTrue(_origin_allowed(allowed), allowed)
        for denied in (
            "",
            "https://evil.example",
            "http://127.0.0.1.evil.example",
            "null",
            "chrome-extension.evil.example",
        ):
            self.assertFalse(_origin_allowed(denied), denied)

    def test_a_trailing_slash_does_not_defeat_the_prefix_check(self) -> None:
        self.assertTrue(_origin_allowed("http://127.0.0.1:9876/"))

    def test_host_header_must_name_a_loopback_address(self) -> None:
        server = BridgeServer(config=config, port=0)
        for host_header in (
            "127.0.0.1",
            "127.0.0.1:9876",
            "localhost:9876",
            "LOCALHOST",
            "[::1]",
            "[::1]:9876",
            "::1",
            "::1:9876",
            "0.0.0.0:9876",
        ):
            request = SimpleNamespace(headers={"Host": host_header})
            self.assertTrue(
                server._host_ok(request), host_header  # noqa: SLF001
            )
        for host_header in ("", "evil.test", "127.0.0.1.evil.test", "[::1].evil.test"):
            request = SimpleNamespace(headers={"Host": host_header})
            if host_header == "":
                continue  # no Host at all is HTTP/1.0, and is accepted
            self.assertFalse(
                server._host_ok(request), host_header  # noqa: SLF001
            )

    def test_token_comparison_rejects_an_empty_expected_token(self) -> None:
        server = BridgeServer(config=config, port=0)
        request = SimpleNamespace(headers={"X-OL-Token": ""}, rel_url=SimpleNamespace(query={}))
        self.assertFalse(server._authorized(request))  # noqa: SLF001

    def test_pair_rate_limit_opens_after_six_failures(self) -> None:
        server = BridgeServer(config=config, port=0)
        for _ in range(PAIR_ATTEMPTS):
            self.assertTrue(server._pair_allowed())  # noqa: SLF001
            server._pair_attempts.append(__import__("time").monotonic())  # noqa: SLF001
        self.assertFalse(server._pair_allowed())  # noqa: SLF001

    def test_state_shape_carries_the_console_its_needs(self) -> None:
        service = _StubService()
        server = BridgeServer(service=service, config=config, port=0)
        # `start()` is what mints the pair code; state() must report whatever
        # the server will actually accept rather than a hard-coded value.
        server.pair_code = config.pair_code()
        state = server.state()
        self.assertEqual(state["protocol"], PROTOCOL_VERSION)
        self.assertEqual(state["app"], "OLdownloader")
        self.assertEqual(state["queue"]["max"], 4)
        self.assertEqual(state["tasks"], [])
        self.assertEqual(state["captures"], [])
        self.assertEqual(state["pair_code"], config.pair_code())
        self.assertIsInstance(state["speed_history"], list)

    def test_task_dict_maps_every_field_the_console_reads(self) -> None:
        task = SimpleNamespace(
            task_id="t1",
            name="clip.mp4",
            options=SimpleNamespace(url="https://cdn.example.com/clip.mp4"),
            status=SimpleNamespace(name="PAUSED"),
            progress=42.5,
            received=100,
            file_size=200,
            speed=0.0,
            output_path="",
            error=SimpleNamespace(message="boom"),
            can_pause=False,
        )
        row = BridgeServer.task_dict(task)
        self.assertEqual(row["id"], "t1")
        self.assertEqual(row["status"], "PAUSED")
        self.assertEqual(row["progress"], 42.5)
        self.assertEqual(row["size"], 200)
        self.assertEqual(row["error"], "boom")
        self.assertEqual(row["output"], "")

    def test_wire_service_attaches_the_service_and_marks_dirty_on_a_signal(self) -> None:
        service = _StubService()
        server = BridgeServer(config=config, port=0)
        wire_service(server, service)
        self.assertIs(server.service, service)
        self.assertIs(server.meter, service.meter)
        server.mark_dirty()
        server._dirty = False  # noqa: SLF001
        service.taskAdded.emit(object())
        self.assertTrue(server._dirty)  # noqa: SLF001


# --------------------------------------------------------------------------- #
# Over a real socket
# --------------------------------------------------------------------------- #


class BridgeHttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:  # noqa: N802 - unittest hook name
        self.service = _StubService()
        self.server = BridgeServer(
            service=self.service,
            config=config,
            port=0,
            create_task=create_task,
        )
        self.port = await self.server.start()
        self.base = self.server.url
        self.token = str(config.bridge_token.value)
        self.session = aiohttp.ClientSession()

    async def asyncTearDown(self) -> None:  # noqa: N802 - unittest hook name
        await self.session.close()
        await self.server.close()

    def _auth(self) -> dict[str, str]:
        return {"X-OL-Token": self.token}

    # -- plumbing ---------------------------------------------------------- #

    async def test_the_socket_is_bound_to_loopback_only(self) -> None:
        server = getattr(self.server._site, "_server", None)  # noqa: SLF001
        socks = server.sockets if server else []
        self.assertTrue(socks)
        self.assertEqual(socks[0].getsockname()[0], "127.0.0.1")

    async def test_ping_is_public_and_names_the_protocol(self) -> None:
        async with self.session.get(f"{self.base}/api/v1/ping") as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["protocol"], PROTOCOL_VERSION)
        self.assertEqual(body["port"], self.port)

    async def test_the_console_is_served_without_a_token(self) -> None:
        async with self.session.get(f"{self.base}/") as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/html", resp.headers["Content-Type"])
            html = await resp.text()
        self.assertIn("OLdownloader", html)
        self.assertIn("nosniff", resp.headers.get("X-Content-Type-Options", ""))

    async def test_a_non_loopback_host_header_is_refused(self) -> None:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        try:
            writer.write(
                b"GET /api/v1/ping HTTP/1.1\r\n"
                b"Host: evil.test\r\n"
                b"Connection: close\r\n\r\n"
            )
            await writer.drain()
            data = await reader.read(65536)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass
        status_line = data.split(b"\r\n", 1)[0]
        self.assertIn(b"403", status_line)
        self.assertIn(b"forbidden_host", data)

    # -- authentication ----------------------------------------------------- #

    async def test_state_needs_a_token_and_accepts_all_three_ways_to_send_it(self) -> None:
        async with self.session.get(f"{self.base}/api/v1/state") as resp:
            self.assertEqual(resp.status, 401)
            self.assertEqual((await resp.json())["error"], "unauthorized")

        async with self.session.get(
            f"{self.base}/api/v1/state", headers=self._auth()
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual((await resp.json())["protocol"], PROTOCOL_VERSION)

        async with self.session.get(
            f"{self.base}/api/v1/state",
            headers={"Authorization": f"Bearer {self.token}"},
        ) as resp:
            self.assertEqual(resp.status, 200)

        async with self.session.get(
            f"{self.base}/api/v1/state?token={self.token}"
        ) as resp:
            self.assertEqual(resp.status, 200)

        async with self.session.get(
            f"{self.base}/api/v1/state", headers={"X-OL-Token": "wrong"}
        ) as resp:
            self.assertEqual(resp.status, 401)

    async def test_preflight_reflects_loopback_and_extension_origins_only(self) -> None:
        for origin in ("http://127.0.0.1:3000", "chrome-extension://abc"):
            async with self.session.options(
                f"{self.base}/api/v1/state", headers={"Origin": origin}
            ) as resp:
                self.assertEqual(resp.status, 204)
                self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), origin)
                self.assertIn("X-OL-Token", resp.headers["Access-Control-Allow-Headers"])

        async with self.session.options(
            f"{self.base}/api/v1/state", headers={"Origin": "https://evil.example"}
        ) as resp:
            self.assertEqual(resp.status, 204)
            self.assertNotIn("Access-Control-Allow-Origin", resp.headers)

    # -- pairing ------------------------------------------------------------ #

    async def test_pairing_trades_the_six_digit_code_for_the_token(self) -> None:
        async with self.session.post(
            f"{self.base}/api/v1/pair", json={"code": _wrong_code()}
        ) as resp:
            self.assertEqual(resp.status, 403)
            self.assertEqual((await resp.json())["error"], "bad_code")

        async with self.session.post(
            f"{self.base}/api/v1/pair", json={"code": config.pair_code()}
        ) as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.json()
        self.assertEqual(body["token"], self.token)
        self.assertEqual(body["protocol"], PROTOCOL_VERSION)

        # A success clears the window, so only *failures* accumulate.
        for _ in range(PAIR_ATTEMPTS):
            async with self.session.post(
                f"{self.base}/api/v1/pair", json={"code": _wrong_code()}
            ) as resp:
                self.assertEqual(resp.status, 403)
        async with self.session.post(
            f"{self.base}/api/v1/pair", json={"code": config.pair_code()}
        ) as resp:
            self.assertEqual(resp.status, 429)
            self.assertEqual((await resp.json())["error"], "rate_limited")

    # -- task routes -------------------------------------------------------- #

    async def test_create_task_rejects_a_non_http_scheme(self) -> None:
        async with self.session.post(
            f"{self.base}/api/v1/tasks",
            headers=self._auth(),
            json={"url": "ftp://example.com/file"},
        ) as resp:
            self.assertEqual(resp.status, 400)
            self.assertEqual((await resp.json())["error"], "unsupported_scheme")

    async def test_create_task_reports_a_missing_service(self) -> None:
        self.server.service = None
        try:
            async with self.session.post(
                f"{self.base}/api/v1/tasks",
                headers=self._auth(),
                json={"url": "https://cdn.example.com/a.mp4"},
            ) as resp:
                self.assertEqual(resp.status, 503)
        finally:
            self.server.service = self.service

    async def test_create_task_merges_headers_and_names_the_file(self) -> None:
        payload = {
            "url": "https://cdn.example.com/clip.mp4",
            "filename": "clip.mp4",
            "referer": "https://example.com/watch",
            "headers": {"X-Ol-Test": "yes", "Bad": None},
            "start": False,
        }
        async with self.session.post(
            f"{self.base}/api/v1/tasks", headers=self._auth(), json=payload
        ) as resp:
            self.assertEqual(resp.status, 201)
            body = await resp.json()
        self.assertEqual(body["name"], "clip.mp4")
        self.assertEqual(body["status"], "WAITING")

        task = self.service.get(body["id"])
        self.assertIsNotNone(task)
        self.assertEqual(task.options.url, payload["url"])
        self.assertEqual(task.options.file_name, "clip.mp4")
        self.assertFalse(task.options.start_immediately)
        headers = dict(task.options.headers)
        self.assertEqual(headers["X-Ol-Test"], "yes")
        self.assertEqual(headers["Referer"], "https://example.com/watch")
        self.assertNotIn("Bad", headers)

    async def test_create_task_resolves_a_watch_page_to_the_media_url(self) -> None:
        assert _FIXTURE is not None
        async with self.session.post(
            f"{self.base}/api/v1/tasks",
            headers=self._auth(),
            json={"url": _FIXTURE.page_url, "filename": "clip.mp4"},
        ) as resp:
            self.assertEqual(resp.status, 201)
            body = await resp.json()
        task = self.service.get(body["id"])
        self.assertIsNotNone(task)
        # The whole point: the page URL must not reach the engine verbatim.
        self.assertEqual(task.options.url, f"{_FIXTURE.base}/media/clip.mp4")
        headers = dict(task.options.headers)
        self.assertEqual(headers.get("Referer"), _FIXTURE.page_url)

    async def test_a_pre_resolved_payload_is_never_parsed_again(self) -> None:
        # The extension marks a stream it has already chosen. Without that
        # flag a CDN link with no extension (YouTube's googlevideo URLs) would
        # be sniffed, i.e. the app would fetch a prefix of the video to
        # re-derive the exact URL it was just handed.
        assert _FIXTURE is not None
        async with self.session.post(
            f"{self.base}/api/v1/tasks",
            headers=self._auth(),
            json={"url": _FIXTURE.page_url, "filename": "clip.mp4", "resolved": True},
        ) as resp:
            self.assertEqual(resp.status, 201)
            body = await resp.json()
        task = self.service.get(body["id"])
        self.assertIsNotNone(task)
        self.assertEqual(task.options.url, _FIXTURE.page_url)

    async def test_a_pre_resolved_payload_can_carry_its_audio_stream(self) -> None:
        # The extension's format rows send a concrete stream; a video-only row
        # also sends the audio to join on, so the result is one file, not a
        # silent video.
        async with self.session.post(
            f"{self.base}/api/v1/tasks",
            headers=self._auth(),
            json={
                "url": "https://cdn.example.com/v.mp4",
                "resolved": True,
                "merge_audio_url": "https://cdn.example.com/a.m4a",
                "filename": "clip.mp4",
            },
        ) as resp:
            self.assertEqual(resp.status, 201)
            body = await resp.json()
        task = self.service.get(body["id"])
        self.assertIsNotNone(task)
        self.assertEqual(
            task.options.merge_audio_url, "https://cdn.example.com/a.m4a"
        )

    async def test_create_task_records_an_event_for_the_shell(self) -> None:
        events: list[tuple[str, dict[str, Any]]] = []
        self.server.on_event(lambda kind, data: events.append((kind, data)))
        async with self.session.post(
            f"{self.base}/api/v1/tasks",
            headers=self._auth(),
            json={"url": "https://cdn.example.com/a.mp4"},
        ) as resp:
            self.assertEqual(resp.status, 201)
            task_id = (await resp.json())["id"]
        kinds = [kind for kind, _ in events]
        self.assertIn("task_created", kinds)
        self.assertTrue(any(data.get("id") == task_id for _, data in events))

    async def test_parse_endpoints_validate_before_extracting(self) -> None:
        for payload, expected in (
            ({"url": ""}, "url_required"),
            ({"url": "ftp://x/y"}, "unsupported_scheme"),
            ({"url": "data:text/plain,hi"}, "unsupported_scheme"),
        ):
            async with self.session.post(
                f"{self.base}/api/v1/parse", headers=self._auth(), json=payload
            ) as resp:
                self.assertEqual(resp.status, 400, payload)
                self.assertEqual((await resp.json())["error"], expected)

    async def test_parse_finds_media_on_a_page(self) -> None:
        assert _FIXTURE is not None
        async with self.session.post(
            f"{self.base}/api/v1/parse",
            headers=self._auth(),
            json={"url": _FIXTURE.page_url},
        ) as resp:
            self.assertEqual(resp.status, 200)
            body = await resp.json()
        self.assertTrue(body["found"])
        self.assertEqual(body["title"], "Bridge Fixture")
        self.assertTrue(body["formats"][0]["url"].endswith("/media/clip.mp4"))
        self.assertEqual(len(body["format_labels"]), len(body["formats"]))
        # The popup tags the recommended row from ``best`` rather than guessing.
        self.assertIsNotNone(body["best"])
        self.assertTrue(body["best"]["url"].endswith("/media/clip.mp4"))
        self.assertEqual(body["entries"], [])

    async def test_action_is_unknown_task_then_unknown_action_then_success(self) -> None:
        async with self.session.post(
            f"{self.base}/api/v1/tasks/nope/action",
            headers=self._auth(),
            json={"action": "pause"},
        ) as resp:
            self.assertEqual(resp.status, 404)
            self.assertEqual((await resp.json())["error"], "unknown_task")

        async with self.session.post(
            f"{self.base}/api/v1/tasks",
            headers=self._auth(),
            json={"url": "https://cdn.example.com/a.mp4"},
        ) as resp:
            task_id = (await resp.json())["id"]

        async with self.session.post(
            f"{self.base}/api/v1/tasks/{task_id}/action",
            headers=self._auth(),
            json={"action": "explode"},
        ) as resp:
            self.assertEqual(resp.status, 400)
            self.assertEqual((await resp.json())["error"], "unknown_action")

        for action in ("pause", "resume", "pause", "redownload", "remove"):
            async with self.session.post(
                f"{self.base}/api/v1/tasks/{task_id}/action",
                headers=self._auth(),
                json={"action": action},
            ) as resp:
                self.assertEqual(resp.status, 200)
                self.assertTrue((await resp.json())["ok"])
        self.assertEqual(
            self.service.actions,
            [
                ("pause", task_id),
                ("start", task_id),
                ("pause", task_id),
                ("redownload", task_id),
                ("remove", task_id),
            ],
        )

    # -- captures ----------------------------------------------------------- #

    async def test_captures_accept_only_http_entries_and_echo_them(self) -> None:
        payload = {
            "items": [
                {"url": "https://cdn.example.com/a.mp4", "title": "A", "kind": "media",
                 "size": 10, "tab_id": 3},
                {"url": "ftp://nope"},
                {"url": "  "},
                "not-a-dict",
                {"url": "https://cdn.example.com/b.webm", "kind": "resource"},
            ]
        }
        async with self.session.post(
            f"{self.base}/api/v1/captures", headers=self._auth(), json=payload
        ) as resp:
            self.assertEqual(resp.status, 201)
            self.assertEqual((await resp.json())["accepted"], 2)

        async with self.session.get(
            f"{self.base}/api/v1/captures", headers=self._auth()
        ) as resp:
            self.assertEqual(resp.status, 200)
            captures = (await resp.json())["captures"]
        self.assertEqual([c["url"] for c in captures], [
            "https://cdn.example.com/a.mp4",
            "https://cdn.example.com/b.webm",
        ])
        self.assertEqual(captures[0]["tab_id"], 3)
        self.assertEqual(captures[0]["kind"], "media")
        self.assertGreater(captures[0]["at"], 0)

    async def test_capture_history_is_bounded(self) -> None:
        items = [{"url": f"https://cdn.example.com/{i}.bin"} for i in range(CAPTURE_LIMIT + 5)]
        async with self.session.post(
            f"{self.base}/api/v1/captures", headers=self._auth(), json={"items": items}
        ) as resp:
            self.assertEqual(resp.status, 201)
        async with self.session.get(
            f"{self.base}/api/v1/captures", headers=self._auth()
        ) as resp:
            captures = (await resp.json())["captures"]
        self.assertEqual(len(captures), CAPTURE_LIMIT)
        # Newest kept: the first entries were the ones dropped.
        self.assertEqual(captures[-1]["url"], f"https://cdn.example.com/{CAPTURE_LIMIT + 4}.bin")

    async def test_a_bad_capture_payload_is_rejected(self) -> None:
        async with self.session.post(
            f"{self.base}/api/v1/captures", headers=self._auth(), json={"items": "nope"}
        ) as resp:
            self.assertEqual(resp.status, 400)

    # -- WebSocket ----------------------------------------------------------- #

    async def test_websocket_pushes_state_and_answers_ping(self) -> None:
        ws_url = f"{self.base.replace('http', 'ws')}/api/v1/ws?token={self.token}"
        async with self.session.ws_connect(ws_url) as ws:
            first = await ws.receive_json()
            self.assertEqual(first["type"], "state")
            self.assertEqual(first["data"]["protocol"], PROTOCOL_VERSION)
            await ws.send_str("ping")
            reply = await ws.receive_json()
            self.assertEqual(reply["type"], "pong")

    async def test_websocket_refuses_a_missing_token(self) -> None:
        ws_url = f"{self.base.replace('http', 'ws')}/api/v1/ws"
        with self.assertRaises(aiohttp.WSServerHandshakeError) as caught:
            await self.session.ws_connect(ws_url)
        self.assertEqual(caught.exception.status, 401)


# --------------------------------------------------------------------------- #
# Lifecycle
# --------------------------------------------------------------------------- #


class BridgeHostTests(unittest.TestCase):
    def test_host_starts_reports_its_port_and_stops_cleanly(self) -> None:
        runner = LoopRunner(name="bridge-test")
        runner.start()
        try:
            host = BridgeHost(runner, service=_StubService(), config=config,
                              create_task=create_task)
            port = host.start_blocking(timeout=10.0)
            self.assertGreater(port, 0)
            self.assertTrue(host.running)
            self.assertTrue(host.url.startswith("http://127.0.0.1:"))
            self.assertEqual(host.pair_code, config.pair_code())

            with urllib.request.urlopen(f"{host.url}/api/v1/ping", timeout=5) as response:
                self.assertEqual(response.status, 200)
                self.assertTrue(json.loads(response.read())["ok"])

            host.stop(wait=5.0)
            self.assertFalse(host.running)
            self.assertEqual(host.port, 0)
            # Stopping twice must be harmless: the GUI calls it from both
            # MainWindow.shutdown and the app-level finally block.
            host.stop(wait=5.0)
        finally:
            runner.stop()

    def test_a_disabled_bridge_never_binds(self) -> None:
        runner = LoopRunner(name="bridge-disabled-test")
        runner.start()
        try:
            config.bridge_enabled.value = False
            try:
                host = BridgeHost(runner, config=config)
                self.assertEqual(host.start_blocking(timeout=5.0), 0)
                self.assertFalse(host.running)
                host.start()
                self.assertFalse(host.running)
            finally:
                config.bridge_enabled.value = True
        finally:
            runner.stop()

    def test_restart_rebinds_after_a_port_change(self) -> None:
        runner = LoopRunner(name="bridge-restart-test")
        runner.start()
        try:
            host = BridgeHost(runner, service=_StubService(), config=config,
                              create_task=create_task)
            first = host.start_blocking(timeout=10.0)
            self.assertGreater(first, 0)
            # restart() chains close-then-open through a callback, so the new
            # socket appears a moment after restart() returns. Poll rather
            # than sleep: a fixed delay is either flaky or slow.
            host.restart()
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and not host.running:
                time.sleep(0.05)
            self.assertTrue(host.running, host.error)
            self.assertGreater(host.port, 0)
            host.stop(wait=5.0)
            self.assertEqual(host.port, 0)
        finally:
            runner.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
