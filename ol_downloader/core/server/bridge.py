"""Loopback HTTP/WebSocket bridge — how the browser extension reaches the app.

Why a socket and not native messaging (see ``docs/ARCHITECTURE_RESEARCH.md`` §9.9
and Ghost-Downloader-3's ADR-0013, which reaches the same conclusion from the other
direction):

* **one implementation, not two.** The web console and the extension speak the
  same JSON over the same port, so there is a single route table to test.
* **no installer step.** Native messaging needs a manifest registered in the
  Windows registry (or a ``NativeMessagingHosts`` key per browser); getting
  that wrong produces a browser error with no diagnostic. An HTTP probe either
  connects or it does not.
* **Edge is Chrome.** MV3 extensions share the same manifest shape, so one
  directory loads in both.

Security model, stated once because every decision below follows from it:

1. Bind ``127.0.0.1`` only — never ``0.0.0.0``.
2. Reject any request whose ``Host`` is not loopback. Without this, DNS
   rebinding lets a hostile domain resolve to 127.0.0.1 and read our responses
   same-origin, straight past CORS.
3. Everything that reads or mutates state requires ``X-OL-Token`` (or
   ``Authorization: Bearer`` / ``?token=`` for the WebSocket, which cannot set
   headers). Only ``/``, ``/api/v1/ping`` and ``/api/v1/pair`` are public.
4. ``/api/v1/pair`` is rate-limited: the code is six digits, which is only
   strong if guessing it is slow.
5. CORS is reflected for loopback and browser-extension origins only.

The console lives at ``/``; it is a single self-contained HTML document so
PyInstaller has no data files to collect (same reasoning as the message
catalogues in :mod:`ol_downloader.translations`).
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

from aiohttp import WSMsgType, web

from ... import APP_NAME, __version__
from ..config.cfg import DownloadConfig, config as _default_config
from ..extract import resolve_plan
from .serialise import media_info_to_dict
from .console import CONSOLE_HTML

__all__ = [
    "BridgeHost",
    "BridgeServer",
    "wire_service",
    "PROTOCOL_VERSION",
    "PORT_SPAN",
    "DEFAULT_PORT",
]

log = logging.getLogger(__name__)

#: Bumped when the JSON shape changes incompatibly. The extension sends it in
#: ``hello`` and is told to reload when it is stale.
PROTOCOL_VERSION = 1

#: First port the bridge tries. The extension scans ``DEFAULT_PORT`` through
#: ``DEFAULT_PORT + PORT_SPAN`` — cheap on loopback, and it means "some other
#: app already owns 9876" degrades into "we are on 9877" instead of a failure.
DEFAULT_PORT = 9876
PORT_SPAN = 24

#: ``/api/v1/pair`` rejections allowed inside the window, after which every
#: attempt is refused for the rest of the window.
PAIR_ATTEMPTS = 6
PAIR_WINDOW = 60.0

#: Longest capture history kept for the console. Chosen so a session of heavy
#: browsing cannot grow the bridge without bound.
CAPTURE_LIMIT = 200

#: How often a dirty state is flushed to WebSocket clients. The engine already
#: coalesces progress to 10 Hz; pushing faster only costs CPU.
PUSH_INTERVAL = 0.1

TaskFactory = Callable[..., Any]
PairFn = Callable[[], str]

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]", "0.0.0.0"})

#: Hostnames a *page* may claim to come from. Compared exactly, never by
#: prefix — see :func:`_origin_allowed`.
_LOOPBACK_ORIGINS = frozenset({"127.0.0.1", "localhost", "::1"})


def _json(data: Any, status: int = 200) -> web.Response:
    return web.json_response(data, status=status)


def _origin_allowed(origin: str) -> bool:
    """CORS: loopback pages and browser-extension pages only.

    A random web page must never be able to read bridge state. Extensions get
    an opaque ``chrome-extension://`` origin, so prefix matching is the only
    way to identify them — but a *web* origin is parsed, not prefixed:

    ``http://127.0.0.1.evil.example`` starts with ``http://127.0.0.1``, and a
    prefix test would reflect it as an allowed origin. That is the exact hole
    this rule exists to close: DNS rebinding lets a hostile name resolve to
    127.0.0.1, and only an *exact* hostname comparison stops the page from
    reading our responses same-origin.
    """
    if not origin:
        return False
    origin = origin.rstrip("/")
    if origin.startswith(("chrome-extension://", "moz-extension://",
                          "safari-web-extension://", "ms-browser-extension://")):
        return True
    parsed = urlparse(origin)
    if parsed.scheme not in ("http", "https"):
        return False
    # An origin has no path, query or fragment; anything that adds one is a
    # URL pretending to be an origin.
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False
    # ``urlparse`` strips the IPv6 brackets, so ``http://[::1]:9876`` lands
    # here as ``::1``.
    return (parsed.hostname or "").lower() in _LOOPBACK_ORIGINS


class BridgeServer:
    """The loopback control surface: REST + a WebSocket state stream."""

    def __init__(
        self,
        *,
        service: Any = None,
        meter: Any = None,
        config: DownloadConfig | None = None,
        host: str = "127.0.0.1",
        port: int | None = None,
        create_task: TaskFactory | None = None,
    ) -> None:
        self.service = service
        self.meter = meter
        self.config = config if config is not None else _default_config
        self.host = host
        cfg_port = int(self.config.bridge_port.value or DEFAULT_PORT)
        self._requested_port = cfg_port if port is None else port
        self._create_task = create_task
        self.port = 0
        self.pair_code = ""

        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._clients: set[web.WebSocketResponse] = set()
        self._dirty = True
        self._push_task: asyncio.Task[None] | None = None
        self._pair_attempts: list[float] = []
        self._captures: list[dict[str, Any]] = []
        self._listeners: list[Callable[[str, dict[str, Any]], None]] = []
        self._closed = False

    # -- public surface ------------------------------------------------------ #

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def ws_url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"ws://{host}:{self.port}/api/v1/ws"

    def on_event(self, callback: Callable[[str, dict[str, Any]], None]) -> None:
        """Subscribe to bridge events (``capture`` and ``task_created``).

        The GUI uses this to raise a toast when the extension hands over a
        download, without the core needing to know Qt exists.
        """
        self._listeners.append(callback)

    def mark_dirty(self) -> None:
        self._dirty = True

    async def start(self) -> int:
        """Bind, listen, and return the port actually taken."""
        self.pair_code = self.config.pair_code()
        app = self._build_app()
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()

        first = self._requested_port
        span = 1 if first <= 0 else PORT_SPAN
        last_error: OSError | None = None
        for offset in range(span):
            candidate = 0 if first <= 0 else first + offset
            site = web.TCPSite(self._runner, self.host, candidate)
            try:
                await site.start()
            except OSError as exc:  # EADDRINUSE and friends
                last_error = exc
                continue
            self._site = site
            break
        else:
            await self._runner.cleanup()
            self._runner = None
            raise OSError(
                f"no free loopback port in {first}..{first + span - 1}"
            ) from last_error

        self.port = self._bound_port()
        self._closed = False
        self._dirty = True
        self._push_task = asyncio.create_task(self._push_loop())
        log.info("bridge listening on %s", self.url)
        return self.port

    async def close(self) -> None:
        self._closed = True
        push = self._push_task
        self._push_task = None
        if push is not None:
            push.cancel()
            try:
                await push
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        for ws in list(self._clients):
            await ws.close(code=1001, message=b"shutting down")
        self._clients.clear()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None
        self.port = 0

    def state(self) -> dict[str, Any]:
        """The snapshot every read endpoint and every push is built from."""
        tasks = []
        service = self.service
        if service is not None:
            for task in service.tasks():
                tasks.append(self._task_dict(task))
        meter = self.meter if self.meter is not None else getattr(service, "meter", None)
        speed = float(getattr(meter, "speed", 0.0) or 0.0)
        limit = float(getattr(meter, "limit", 0.0) or 0.0)
        history = [float(v) for v in (getattr(meter, "history", lambda: [])() or [])]
        max_tasks = int(getattr(service.queue, "max_task_num", 0) or 0) if service else 0
        return {
            "app": APP_NAME,
            "version": __version__,
            "protocol": PROTOCOL_VERSION,
            "time": time.time(),
            "speed": speed,
            "speed_limit": limit,
            "speed_history": history,
            "queue": {
                "max": max_tasks,
                "running": sum(1 for t in tasks if t["status"] == "RUNNING"),
                "waiting": sum(1 for t in tasks if t["status"] == "WAITING"),
            },
            "tasks": tasks,
            "captures": list(self._captures),
            "pair_code": self.pair_code,
        }

    # -- HTTP plumbing ------------------------------------------------------- #

    def _bound_port(self) -> int:
        addresses = list(getattr(self._runner, "addresses", None) or [])
        if self._site is not None:
            server = getattr(self._site, "_server", None)
            sockets = getattr(server, "sockets", None) if server else None
            if sockets:
                return int(sockets[0].getsockname()[1])
        if addresses:
            return int(addresses[0][1])
        return self._requested_port

    def _build_app(self) -> web.Application:
        app = web.Application(middlewares=[self._middleware])
        app.router.add_get("/", self._handle_console)
        app.router.add_get("/favicon.ico", self._handle_favicon)
        app.router.add_get("/api/v1/ping", self._handle_ping)
        app.router.add_post("/api/v1/pair", self._handle_pair)
        app.router.add_get("/api/v1/state", self._handle_state)
        app.router.add_post("/api/v1/parse", self._handle_parse)
        app.router.add_get("/api/v1/tasks", self._handle_state)
        app.router.add_post("/api/v1/tasks", self._handle_create_task)
        app.router.add_post("/api/v1/tasks/{task_id}/action", self._handle_action)
        app.router.add_post("/api/v1/task-action", self._handle_action_body)
        app.router.add_get("/api/v1/captures", self._handle_captures)
        app.router.add_post("/api/v1/captures", self._handle_capture)
        app.router.add_get("/api/v1/ws", self._handle_ws)
        return app

    @web.middleware
    async def _middleware(
        self, request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
    ) -> web.StreamResponse:
        if not self._host_ok(request):
            return _json({"error": "forbidden_host", "hint": "connect via 127.0.0.1"}, 403)

        origin = request.headers.get("Origin", "")
        cors = _origin_allowed(origin)

        if request.method == "OPTIONS":
            # Preflight: no body, no handler, just the policy.
            return self._with_cors(web.Response(status=204), origin if cors else None)

        if request.path == "/" or request.path.startswith("/favicon"):
            return self._with_cors(await handler(request), origin if cors else None)

        if request.path == "/api/v1/ping" or request.path == "/api/v1/pair":
            return self._with_cors(await handler(request), origin if cors else None)

        if not self._authorized(request):
            return self._with_cors(
                _json({"error": "unauthorized", "hint": "pair first, then send X-OL-Token"}, 401),
                origin if cors else None,
            )
        response = await handler(request)
        return self._with_cors(response, origin if cors else None)

    def _host_ok(self, request: web.Request) -> bool:
        """The ``Host`` must name a loopback address — DNS-rebinding defence.

        Split on the *right* separator: a plain ``split(":")`` turns
        ``[::1]:9876`` into ``[``, which would refuse every IPv6 loopback
        client for no reason the user could act on.
        """
        raw = (request.headers.get("Host") or "").strip().lower()
        if not raw:
            return True  # HTTP/1.0 clients send no Host at all
        if raw in _LOOPBACK_HOSTS:
            return True  # a bare literal, port already absent
        if raw.startswith("["):
            close = raw.find("]")
            if close == -1:
                return False
            rest = raw[close + 1:]
            # Anything after the bracket must be a port. Without this check
            # ``[::1].evil.test`` would pass as loopback on the strength of
            # its first five characters.
            if rest and not (rest.startswith(":") and rest[1:].isdigit()):
                return False
            host = raw[1:close]
        elif raw.count(":") > 1:
            # An unbracketed IPv6 literal — "::1" or "::1:9876". The port,
            # when present, is whatever follows the last colon.
            head, sep, tail = raw.rpartition(":")
            host = head if sep and tail.isdigit() else raw
        else:
            host = raw.split(":", 1)[0]
        return host in _LOOPBACK_HOSTS or host == self.host

    @staticmethod
    def _with_cors(response: web.StreamResponse, origin: str | None) -> web.StreamResponse:
        if origin:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
            response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = (
            "Content-Type, X-OL-Token, Authorization"
        )
        response.headers["Access-Control-Max-Age"] = "600"
        # The console must never be framed or sniffed by a page that finds it.
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    def _token(self, request: web.Request) -> str:
        header = request.headers.get("X-OL-Token", "").strip()
        if header:
            return header
        auth = request.headers.get("Authorization", "").strip()
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return str(request.rel_url.query.get("token") or "")

    def _authorized(self, request: web.Request) -> bool:
        presented = self._token(request)
        if not presented:
            return False
        expected = str(self.config.bridge_token.value or "")
        return bool(expected) and hmac.compare_digest(presented, expected)

    # -- handlers ------------------------------------------------------------ #

    async def _handle_console(self, request: web.Request) -> web.Response:
        return web.Response(
            text=CONSOLE_HTML, content_type="text/html", charset="utf-8"
        )

    @staticmethod
    async def _handle_favicon(request: web.Request) -> web.Response:
        # An empty 204 keeps the console free of a 404 in the network panel.
        return web.Response(status=204)

    async def _handle_ping(self, request: web.Request) -> web.Response:
        return _json(
            {
                "ok": True,
                "app": APP_NAME,
                "version": __version__,
                "protocol": PROTOCOL_VERSION,
                "port": self.port,
            }
        )

    async def _handle_pair(self, request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except (ValueError, TypeError):
            payload = {}
        code = str(payload.get("code") or "").strip()
        if not self._pair_allowed():
            return _json({"error": "rate_limited", "retry_after": PAIR_WINDOW}, 429)
        if not code or not hmac.compare_digest(code, self.pair_code):
            self._pair_attempts.append(time.monotonic())
            return _json({"error": "bad_code"}, 403)
        self._pair_attempts.clear()
        return _json(
            {
                "token": str(self.config.bridge_token.value or ""),
                "protocol": PROTOCOL_VERSION,
                "ws_url": self.ws_url,
                "version": __version__,
            }
        )

    def _pair_allowed(self) -> bool:
        now = time.monotonic()
        self._pair_attempts = [t for t in self._pair_attempts if now - t < PAIR_WINDOW]
        return len(self._pair_attempts) < PAIR_ATTEMPTS

    async def _handle_state(self, request: web.Request) -> web.Response:
        return _json(self.state())

    async def _handle_parse(self, request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except (ValueError, TypeError):
            payload = {}
        url = str(payload.get("url") or "").strip()
        if not url:
            return _json({"error": "url_required"}, 400)
        if not url.startswith(("http://", "https://")):
            return _json({"error": "unsupported_scheme", "url": url}, 400)
        try:
            from ..extract import registry

            info = await registry.extract(url)
        except Exception as exc:  # noqa: BLE001 - extraction must not kill the bridge
            return _json({"error": "extract_failed", "message": str(exc)}, 502)
        return _json(media_info_to_dict(info))

    async def _handle_create_task(self, request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except (ValueError, TypeError):
            payload = {}
        url = str(payload.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            return _json({"error": "unsupported_scheme", "url": url}, 400)
        if self.service is None:
            return _json({"error": "no_service"}, 503)

        raw_headers = payload.get("headers") or {}
        if not isinstance(raw_headers, dict):
            return _json({"error": "bad_headers"}, 400)
        clean = {
            str(k): str(v) for k, v in raw_headers.items() if k and v is not None
        }

        # Start from the configured headers so a partial override from the
        # extension still carries the configured User-Agent/Referer.
        merged = dict(self.config.headers())
        merged.update(clean)
        referer = str(payload.get("referer") or "")
        if referer:
            merged.setdefault("Referer", referer)

        # A pasted watch page must become a media URL before it becomes a
        # task, exactly as it does in the add dialog and `oldl add`. Direct
        # media links (what the extension sends) short-circuit inside
        # `resolve`, so the interception path pays nothing for this. The
        # extension marks a payload it has *already* resolved (`resolved`),
        # which matters for CDN links with no extension at all — YouTube's
        # googlevideo URLs — where the sniffer would otherwise fetch a prefix
        # of the video to re-derive the URL it was just handed.
        plan = None
        if payload.get("resolved"):
            fetch_url, extracted = url, {}
        else:
            plan = await resolve_plan(url)
            fetch_url, extracted = plan.url, plan.headers
        merged.update(extracted)
        if fetch_url != url:
            merged.setdefault("Referer", url)
            url = fetch_url

        # The extension can name the audio stream itself (it renders one
        # "video + audio" row from the parse response); a page URL gets it
        # from the plan. Either way the engine merges if it has ffmpeg.
        filename = str(payload.get("filename") or "")
        merge_audio_url = str(payload.get("merge_audio_url") or "")
        if plan is not None:
            if not filename:
                filename = plan.filename
            if not merge_audio_url:
                merge_audio_url = plan.audio_url

        options = self.config.task_options(
            url=url,
            file_name=filename,
            headers=tuple(merged.items()),
            merge_audio_url=merge_audio_url,
        )
        if payload.get("start") is not None:
            options = options.with_(start_immediately=bool(payload["start"]))

        task = self._make_task(url, options, str(payload.get("filename") or ""))
        try:
            self.service.add(task)
        except Exception as exc:  # noqa: BLE001
            return _json({"error": "add_failed", "message": str(exc)}, 500)
        self._emit("task_created", {"id": task.task_id, "name": task.name, "url": url})
        self.mark_dirty()
        return _json({"id": task.task_id, "name": task.name, "status": task.status.name}, 201)

    def _make_task(self, url: str, options: Any, name: str) -> Any:
        factory = self._create_task
        if factory is None:
            from ..protocols import create_task as factory  # noqa: PLC0415
        return factory(url, options, name=name)

    async def _handle_action(self, request: web.Request) -> web.Response:
        task_id = request.match_info.get("task_id", "")
        try:
            payload = await request.json()
        except (ValueError, TypeError):
            payload = {}
        action = str(payload.get("action") or "").strip()
        return self._run_action(task_id, action)

    async def _handle_action_body(self, request: web.Request) -> web.Response:
        """Fixed-path variant of the action endpoint.

        The path-based route needs the task id interpolated into a URL, which
        every static analyser (rightly) flags as string-built routing. The
        extension calls this one instead: the id travels in the JSON body and
        the path stays a constant.
        """
        try:
            payload = await request.json()
        except (ValueError, TypeError):
            payload = {}
        task_id = str(payload.get("id") or payload.get("task_id") or "")
        action = str(payload.get("action") or "").strip()
        if not task_id:
            return _json({"error": "missing_task_id"}, 400)
        return self._run_action(task_id, action)

    def _run_action(self, task_id: str, action: str) -> web.Response:
        if self.service is None:
            return _json({"error": "no_service"}, 503)
        task = self.service.get(task_id)
        if task is None:
            return _json({"error": "unknown_task", "id": task_id}, 404)

        try:
            if action == "pause":
                self.service.pause(task_id)
            elif action in ("resume", "start"):
                self.service.start(task_id)
            elif action == "remove":
                self.service.delete(task_id, remove_files=False)
            elif action == "delete":
                self.service.delete(task_id, remove_files=True)
            elif action == "redownload":
                self.service.redownload(task_id)
            elif action in ("open_folder", "open_file"):
                from ...platform.shell import open_in_file_manager, open_path

                target = self._output_path(task)
                opened = (
                    open_path(target or "")
                    if action == "open_file"
                    else open_in_file_manager(target or "")
                )
                if not opened:
                    return _json({"error": "no_handler", "path": target}, 424)
            else:
                return _json({"error": "unknown_action", "action": action}, 400)
        except Exception as exc:  # noqa: BLE001
            return _json({"error": "action_failed", "message": str(exc)}, 500)

        self.mark_dirty()
        return _json({"ok": True, "action": action, "id": task_id})

    @staticmethod
    def _output_path(task: Any) -> str:
        path = str(getattr(task, "output_path", "") or "")
        if path:
            return path
        options = getattr(task, "options", None)
        return str(getattr(options, "output_folder", "") or "")

    async def _handle_captures(self, request: web.Request) -> web.Response:
        return _json({"captures": list(self._captures)})

    async def _handle_capture(self, request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except (ValueError, TypeError):
            payload = {}
        items = payload if isinstance(payload, list) else payload.get("items") or []
        if not isinstance(items, list):
            return _json({"error": "bad_payload"}, 400)
        accepted = 0
        for raw in items:
            if not isinstance(raw, dict):
                continue
            url = str(raw.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            entry = {
                "url": url,
                "title": str(raw.get("title") or ""),
                "page_url": str(raw.get("page_url") or ""),
                "kind": str(raw.get("kind") or "resource"),
                "size": int(raw.get("size") or 0),
                "tab_id": int(raw.get("tab_id") or 0),
                "at": time.time(),
            }
            self._captures.append(entry)
            accepted += 1
            self._emit("capture", entry)
        if len(self._captures) > CAPTURE_LIMIT:
            del self._captures[: len(self._captures) - CAPTURE_LIMIT]
        self.mark_dirty()
        return _json({"accepted": accepted}, 201)

    # -- WebSocket ----------------------------------------------------------- #

    async def _handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=30.0)
        await ws.prepare(request)
        self._clients.add(ws)
        # Send immediately so a fresh client does not wait a full tick.
        try:
            await ws.send_str(json.dumps({"type": "state", "data": self.state()}))
            async for msg in ws:
                if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE, WSMsgType.CLOSED):
                    break
                if msg.type == WSMsgType.TEXT and msg.data == "ping":
                    await ws.send_str('{"type":"pong"}')
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            self._clients.discard(ws)
        return ws

    async def _push_loop(self) -> None:
        """Flush coalesced state to every subscriber, at most ``PUSH_INTERVAL``."""
        try:
            while not self._closed:
                await asyncio.sleep(PUSH_INTERVAL)
                if not self._dirty or not self._clients:
                    continue
                self._dirty = False
                try:
                    payload = json.dumps({"type": "state", "data": self.state()})
                except (TypeError, ValueError):  # pragma: no cover - defensive
                    continue
                stale: list[web.WebSocketResponse] = []
                for ws in list(self._clients):
                    try:
                        await ws.send_str(payload)
                    except (ConnectionError, RuntimeError):
                        stale.append(ws)
                for ws in stale:
                    self._clients.discard(ws)
        except asyncio.CancelledError:
            raise

    # -- helpers ------------------------------------------------------------- #

    def _emit(self, kind: str, data: dict[str, Any]) -> None:
        for callback in list(self._listeners):
            try:
                callback(kind, data)
            except Exception:  # noqa: BLE001 - a listener must not break the API
                log.exception("bridge listener failed for %s", kind)

    @staticmethod
    def task_dict(task: Any) -> dict[str, Any]:
        return BridgeServer._task_dict(task)

    @staticmethod
    def _task_dict(task: Any) -> dict[str, Any]:
        error = getattr(task, "error", None)
        return {
            "id": str(getattr(task, "task_id", "")),
            "name": str(getattr(task, "name", "")),
            "url": str(getattr(getattr(task, "options", None), "url", "")),
            "status": str(getattr(getattr(task, "status", None), "name", "WAITING")),
            "progress": float(getattr(task, "progress", 0.0) or 0.0),
            "received": int(getattr(task, "received", 0) or 0),
            "size": int(getattr(task, "file_size", 0) or 0),
            "speed": float(getattr(task, "speed", 0.0) or 0.0),
            "output": BridgeServer._output_path(task),
            "error": None if error is None else str(getattr(error, "message", error)),
            "can_pause": bool(getattr(task, "can_pause", False)),
        }


def wire_service(server: BridgeServer, service: Any, *, meter: Any = None) -> None:
    """Point a bridge at a live :class:`TaskService` and mirror its signals.

    Kept out of ``BridgeServer.__init__`` so the class can be unit-tested with
    a stub service that has no signals at all.
    """
    server.service = service
    if meter is not None:
        server.meter = meter
    elif getattr(service, "meter", None) is not None:
        server.meter = service.meter
    for name in (
        "taskAdded",
        "taskRemoved",
        "taskCompleted",
        "taskFailed",
        "taskPaused",
        "taskStarted",
        "tasksChanged",
        "taskProgressed",
    ):
        signal = getattr(service, name, None)
        if signal is not None and hasattr(signal, "connect"):
            signal.connect(lambda *_, **__: server.mark_dirty())
    speed_signal = getattr(server.meter, "speedChanged", None)
    if speed_signal is not None and hasattr(speed_signal, "connect"):
        speed_signal.connect(lambda *_, **__: server.mark_dirty())


class BridgeHost:
    """Lifecycle wrapper: run a :class:`BridgeServer` on an existing event loop.

    The GUI and the CLI both own a :class:`~ol_downloader.core.engine.runner.LoopRunner`;
    neither should have to know how to bind a socket or how to tear one down
    without dropping in-flight requests. This class is the whole contract:
    ``start()`` once after the engine is up, ``stop()`` once during shutdown,
    and the result is a URL you can hand to the user.
    """

    def __init__(
        self,
        runner: Any,
        *,
        service: Any = None,
        meter: Any = None,
        config: DownloadConfig | None = None,
        create_task: TaskFactory | None = None,
    ) -> None:
        self.runner = runner
        cfg = config if config is not None else _default_config
        self.config = cfg
        self.server = BridgeServer(
            service=service, meter=meter, config=cfg, create_task=create_task
        )
        if service is not None:
            wire_service(self.server, service, meter=meter)
        self._started = False
        self.error: str | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.config.bridge_enabled.value)

    @property
    def running(self) -> bool:
        return self._started and self.server.port > 0

    @property
    def url(self) -> str:
        return self.server.url

    @property
    def port(self) -> int:
        return self.server.port

    @property
    def pair_code(self) -> str:
        return self.server.pair_code or self.config.pair_code()

    def start(self, on_ready: Callable[["BridgeHost"], None] | None = None) -> None:
        """Bind on the loop thread; ``on_ready`` fires with ``self`` after.

        Failures land on ``self.error`` instead of raising: a port somebody
        else owns must not stop the app from opening. The extension scans
        ``PORT_SPAN`` ports, so "expected port busy" is normally survivable —
        and when it is not, the GUI and the CLI still work without a bridge.
        """
        if not self.enabled or self._started:
            return

        def _report(host: "BridgeHost", _result: Any, exc: BaseException | None) -> None:
            if exc is not None:
                host.error = str(exc)
                log.warning("bridge failed to start: %s", exc)
            else:
                host._started = True
                host.error = None
            if on_ready is not None:
                try:
                    on_ready(host)
                except Exception:  # noqa: BLE001 - a UI callback must not kill teardown
                    log.exception("bridge on_ready failed")

        self.runner.submit(
            self.server.start(), key="bridge:start",
            on_done=lambda res, exc: _report(self, res, exc),
        )

    def start_blocking(self, timeout: float = 10.0) -> int:
        """Bind and wait; return the port (0 when the bridge is disabled).

        The CLI has no event loop of its own to pump — its "loop" *is* this
        one — so an async start would immediately race its own teardown.
        """
        if not self.enabled or self._started:
            return self.server.port
        try:
            int(self.runner.run_sync(self.server.start(), timeout=timeout))
        except Exception as exc:  # noqa: BLE001 - report, don't abort the caller
            self.error = str(exc)
            log.warning("bridge failed to start: %s", exc)
            return 0
        self._started = True
        self.error = None
        return self.server.port

    def stop(self, on_done: Callable[[], None] | None = None, *, wait: float | None = None) -> None:
        """Close the socket and every WebSocket; idempotent.

        ``wait`` blocks the calling thread until teardown finishes. The GUI
        needs that: ``MainWindow.shutdown`` stops the loop immediately after
        this returns, and an unwaited close would race the loop shutdown and
        leave the port bound for a moment after the window is gone.
        """

        def _finish(_res: Any, exc: BaseException | None) -> None:
            if exc is not None:
                log.warning("bridge shutdown: %s", exc)
            if on_done is not None:
                on_done()

        if not self._started and self.server.port == 0:
            if on_done is not None:
                on_done()
            return
        self._started = False
        future = self.runner.submit(self.server.close(), key="bridge:close", on_done=_finish)
        if wait:
            try:
                future.result(timeout=wait)
            except Exception as exc:  # noqa: BLE001 - shutdown must never raise into Qt
                log.warning("bridge shutdown timed out: %s", exc)

    def restart(self, on_ready: Callable[["BridgeHost"], None] | None = None) -> None:
        """Close then reopen — what Settings does after a port/enable change.

        Rebinding is how a stale "port taken" resolves itself: the user picks
        a free port, the old socket goes down, and the new one claims it
        without restarting the app. Ordering is enforced by chaining on
        ``stop``'s callback, never by sleeping.
        """
        if not self._started and self.server.port == 0:
            self.start(on_ready=on_ready)
            return
        self.stop(lambda: self.start(on_ready=on_ready), wait=2.0)
