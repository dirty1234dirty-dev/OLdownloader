"""Reproduce "2 GB download produced a 4 KB file".

Four server shapes are exercised, because a real CDN can present any of them:

``normal``      Content-Length + honouring Range (the happy path).
``chunked``     no Content-Length, chunked framing, full body.
``truncated``   no Content-Length, chunked, connection drops after 4 KiB.
``rangeless``   200 with Content-Length but ignores ``Range``.

For each one the script prints what :func:`probe` learned, how much of the
payload actually landed on disk, and the task's final status. A download that
ends COMPLETED with fewer bytes than the server has is the bug.

Run with ``py -3.14 tests/probe_short_read.py`` (no pytest needed).
"""

from __future__ import annotations

import asyncio
import http.server
import os
import socketserver
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ol_downloader.core.model.task import TaskOptions  # noqa: E402
from ol_downloader.core.protocols.http import HttpTask, probe  # noqa: E402

#: Small enough to run fast, large enough to be split into many ranges.
PAYLOAD = bytes(range(256)) * (1024 * 1024 // 256)  # 1 MiB
SIZE = len(PAYLOAD)
TRUNCATE_AT = 4096


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    mode = "normal"

    def log_message(self, *args):  # silence
        pass

    def _send_ranged(self, start: int, end: int) -> None:
        body = PAYLOAD[start : end + 1]
        self.send_response(206)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Range", f"bytes {start}-{end}/{SIZE}")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", '"abc"')
        self.end_headers()
        self.wfile.write(body)

    def _send_ranged_short(self, start: int, end: int, cap: int) -> None:
        """Declare the range honestly but deliver only ``cap`` bytes of it.

        Some CDNs (and any proxy that buffers a fixed window) do exactly this:
        the headers say the range is 32 MiB, the body ends early, and the
        connection closes cleanly with a matching Content-Length. There is no
        transport error to catch — only the arithmetic is wrong.
        """
        want = PAYLOAD[start : end + 1]
        body = want[:cap]
        self.send_response(206)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Range", f"bytes {start}-{end}/{SIZE}")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", '"abc"')
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):  # noqa: N802
        """Only ``headonly`` and ``closedelim`` advertise a length here.

        A real host behind a CDN often answers HEAD with a length while the
        GET is chunked — that asymmetry is the whole reason ``probe`` falls
        back to HEAD when the range probe learns nothing.
        """
        mode = type(self).mode
        if mode == "closedelim":
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(SIZE))
            self.end_headers()
            return
        self.send_response(405)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        rng = self.headers.get("Range")
        mode = type(self).mode

        if mode == "rangeless":
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(SIZE))
            self.end_headers()
            self.wfile.write(PAYLOAD)
            return

        if mode == "truncated":
            # No Content-Length: the client cannot know the real size. Chunked
            # framing, then the socket closes after TRUNCATE_AT bytes, which is
            # exactly what a proxy killing a long transfer looks like.
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            piece = PAYLOAD[:TRUNCATE_AT]
            self.wfile.write(b"%X\r\n" % len(piece) + piece + b"\r\n")
            # No terminating 0-chunk: the connection just dies.
            self.close_connection = True
            return

        if mode == "closedelim":
            # The dangerous shape: neither Content-Length nor chunked framing,
            # so EOF *is* the terminator. A proxy that hangs up after 4 KiB is
            # indistinguishable from a 4 KiB file — unless the client compares
            # against a size it learned elsewhere.
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(PAYLOAD[:TRUNCATE_AT])
            self.close_connection = True
            return

        if mode == "headonly":
            # Range requests refused, but HEAD advertises the real length. This
            # is what a lot of file hosts behind a CDN look like.
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(SIZE))
            self.end_headers()
            self.wfile.write(PAYLOAD[:TRUNCATE_AT])
            self.close_connection = True
            return

        if mode == "chunked":
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for i in range(0, SIZE, 8192):
                piece = PAYLOAD[i : i + 8192]
                self.wfile.write(b"%X\r\n" % len(piece) + piece + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            return

        # normal
        if rng and rng.startswith("bytes="):
            spec = rng[6:].split(",")[0]
            lo, _, hi = spec.partition("-")
            start = int(lo)
            end = int(hi) if hi else SIZE - 1
            if mode == "rangeshort":
                self._send_ranged_short(start, min(end, SIZE - 1), 4096)
                return
            self._send_ranged(start, min(end, SIZE - 1))
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(SIZE))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self.wfile.write(PAYLOAD)


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


async def run_case(mode: str, out_dir: str) -> list[str]:
    _Handler.mode = mode
    server = _Server(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/big.bin"
    options = TaskOptions(
        url=url,
        output_folder=out_dir,
        file_name=f"{mode}.bin",
        subworker_count=8,
        timeout=5.0,
        max_retries=2,
    )
    problems: list[str] = []
    try:
        result = await probe(url, options)
        print(
            f"[{mode}] probe size={result.size} "
            f"range={result.supports_range} len={result.headers.get('content-length')}"
        )
        task = HttpTask(f"{mode}.bin", options)
        await task.prepare()
        status = "?"
        try:
            await task.run()
            status = task.status.name
        except Exception as exc:  # noqa: BLE001 - this is the report
            status = f"raised {type(exc).__name__}: {exc}"
        on_disk = (
            os.path.getsize(task.output_path) if os.path.exists(task.output_path) else -1
        )
        # Content equality matters as much as length: sparse preallocation makes
        # a short download look right by size alone.
        same = None
        if on_disk > 0:
            with open(task.output_path, "rb") as fh:
                same = fh.read() == PAYLOAD
        print(
            f"[{mode}] task={status} on_disk={on_disk} expected={SIZE} "
            f"content_ok={same} received={task.received}"
        )
        # A task that claims success must have the bytes. A task that reports a
        # failure is honest — that is not a bug.
        if status == "COMPLETED" and not same:
            problems.append(f"COMPLETED but content_ok={same} ({on_disk} bytes)")
        if status == "COMPLETED" and result.size and on_disk != result.size:
            problems.append(f"COMPLETED with {on_disk} of {result.size} bytes")
    finally:
        server.shutdown()
        server.server_close()
    return problems


async def main() -> None:
    failures = []
    for mode in (
        "normal",
        "rangeless",
        "chunked",
        "truncated",
        "closedelim",
        "headonly",
        "rangeshort",
    ):
        with tempfile.TemporaryDirectory() as tmp:
            problems = await run_case(mode, tmp)
            if problems:
                failures.append((mode, problems))
        print("-" * 60)
    print("failures:", failures)


if __name__ == "__main__":
    asyncio.run(main())
