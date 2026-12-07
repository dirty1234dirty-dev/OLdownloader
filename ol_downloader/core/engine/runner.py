"""``LoopRunner`` — a dedicated event-loop thread.

Ported from Ghost-Downloader-3 ``app/services/coroutine_runner.py``:

* owns its own ``asyncio`` loop on a private thread;
* ``submit``/``cancel`` are thread-safe (called from the UI thread);
* ``post`` marshals results back onto the caller's thread via a callback the
  host installs (``QTimer.singleShot`` on desktop, direct call in the CLI).

The reason for this shape: Qt requires all widget access on the GUI thread,
while downloads must not block it. Rather than sprinkling locks through the
engine, one dispatcher thread owns all task state (gd3 ADR 0012).
"""

from __future__ import annotations

import asyncio
import threading
import traceback
from typing import Any, Callable, Coroutine

__all__ = ["LoopRunner"]

Callback = Callable[..., None]


class LoopRunner:
    """Runs coroutines on a background loop and marshals callbacks home."""

    def __init__(self, name: str = "ol-downloader") -> None:
        self._name = name
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._dispatcher: Callback | None = None
        self._futures: dict[str, asyncio.Future[Any]] = {}
        self._lock = threading.Lock()

    # -- lifecycle ---------------------------------------------------------- #

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=10)
        if self._loop is None:  # pragma: no cover - thread failed to start
            raise RuntimeError("event loop failed to start")

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            finally:
                loop.close()

    def stop(self, *, timeout: float = 5.0) -> None:
        loop, self._loop = self._loop, None
        if loop is None or not loop.is_running():
            return
        loop.call_soon_threadsafe(loop.stop)
        thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)
        self._thread = None
        self._ready.clear()

    @property
    def running(self) -> bool:
        return self._loop is not None and self._loop.is_running()

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None:
            raise RuntimeError("LoopRunner not started")
        return self._loop

    # -- dispatcher --------------------------------------------------------- #

    def set_dispatcher(self, dispatcher: Callback | None) -> None:
        """Install the host's ``post`` (e.g. ``QTimer.singleShot(0, fn)``)."""
        self._dispatcher = dispatcher

    def post(self, fn: Callback, *args: Any, **kwargs: Any) -> None:
        """Call ``fn`` on the host thread (never the loop thread)."""
        if self._dispatcher is not None:
            self._dispatcher(lambda: fn(*args, **kwargs))
        else:  # headless: no UI thread to respect
            fn(*args, **kwargs)

    # -- submission --------------------------------------------------------- #

    def submit(
        self,
        coro: Coroutine[Any, Any, Any],
        *,
        key: str = "",
        on_done: Callable[[Any, BaseException | None], None] | None = None,
    ) -> "asyncio.Future[Any]":
        """Schedule ``coro`` on the loop; optionally report back via ``on_done``."""
        self.start()
        loop = self.loop
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        if key:
            with self._lock:
                old = self._futures.pop(key, None)
                if old is not None and not old.done():
                    old.cancel()
                self._futures[key] = future  # type: ignore[assignment]
        if on_done is not None:
            def _done(f: "asyncio.Future[Any]") -> None:
                if key:
                    with self._lock:
                        self._futures.pop(key, None)
                try:
                    result = f.result()
                except asyncio.CancelledError:
                    self.post(on_done, None, asyncio.CancelledError())
                    return
                except BaseException as exc:  # noqa: BLE001 - surfaced to caller
                    self.post(on_done, None, exc)
                    return
                self.post(on_done, result, None)

            future.add_done_callback(_done)
        return future  # type: ignore[return-value]

    def cancel(self, key: str) -> bool:
        with self._lock:
            future = self._futures.pop(key, None)
        if future is None:
            return False
        future.cancel()
        return True

    def cancel_all(self) -> None:
        with self._lock:
            futures = list(self._futures.values())
            self._futures.clear()
        for future in futures:
            future.cancel()

    def run_sync(self, coro: Coroutine[Any, Any, Any], *, timeout: float | None = None) -> Any:
        """Blocking helper — tests and the CLI use it; never call from the UI."""
        future = self.submit(coro)
        return future.result(timeout=timeout)


def safe_call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
    """Run ``fn`` swallowing and printing exceptions (used by timers)."""
    try:
        fn(*args, **kwargs)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
