"""End-to-end tests for the segmented HTTP engine.

Run with ``python -m pytest tests/test_engine.py`` or
``python tests/test_engine.py`` (no pytest required).
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import http.server
import os
import random
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ol_downloader.core.engine.service import TaskService  # noqa: E402
from ol_downloader.core.engine.store import TaskStore  # noqa: E402
from ol_downloader.core.model.status import TaskStatus  # noqa: E402
from ol_downloader.core.model.task import Task, TaskOptions  # noqa: E402
from ol_downloader.core.protocols.http import HttpStep, HttpTask, probe  # noqa: E402

PAYLOAD = random.Random(0xDEADBEEF).randbytes(3 * 1024 * 1024 + 137)
PAYLOAD_SHA = hashlib.sha256(PAYLOAD).hexdigest()


class _Handler(http.server.BaseHTTPRequestHandler):
    """Serves PAYLOAD with correct Range semantics (including 206)."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # noqa: D102 - silence the test server
        pass

    def _path_ok(self) -> bool:
        return self.path.split("?")[0] in ("/file.bin", "/norange.bin", "/retry429.bin")

    def do_HEAD(self):  # noqa: N802
        if not self._path_ok():
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(PAYLOAD)))
        self.send_header("Accept-Ranges", "bytes" if self.path.startswith("/file") else "none")
        self.send_header("ETag", '"test-etag-1"')
        self.end_headers()

    def do_GET(self):  # noqa: N802
        if not self._path_ok():
            self.send_error(404)
            return
        if self.path.startswith("/retry429"):
            # Request #1 is the engine's probe and must succeed; the first
            # *worker* request is throttled once, everything afterwards is fine.
            with self.server.counter_lock:
                seen = getattr(self.server, "retry_hits", 0) + 1
                self.server.retry_hits = seen
                first_worker = seen > 1 and not getattr(self.server, "retry_served", False)
                if first_worker:
                    self.server.retry_served = True
            if first_worker:
                self.send_response(429)
                self.send_header("Retry-After", "2")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        total = len(PAYLOAD)
        rng = self.headers.get("Range")
        if rng and (self.path.startswith("/file") or self.path.startswith("/retry429")):
            start_s, _, end_s = rng.partition("=")[2].partition("-")
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else total - 1
            end = min(end, total - 1)
            body = PAYLOAD[start : end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", '"test-etag-1"')
            self.end_headers()
            self.wfile.write(body)
            return
        # No-range path: ignore Range entirely, reply 200 with the full body.
        self.send_response(200)
        self.send_header("Content-Length", str(total))
        self.send_header("Accept-Ranges", "none")
        self.end_headers()
        self.wfile.write(PAYLOAD)


class ServerFixture:
    def __enter__(self) -> "ServerFixture":
        class Reusable(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self.httpd = Reusable(("127.0.0.1", 0), _Handler)
        # Counter the handler mutates from worker threads.
        self.httpd.counter_lock = threading.Lock()
        self.httpd.retry_hits = 0
        self.httpd.retry_served = False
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


async def _download(url: str, folder: str, **opt) -> Path:
    options = TaskOptions(
        url=url,
        output_folder=folder,
        subworker_count=opt.pop("subworker_count", 8),
        **opt,
    )
    task = HttpTask("file.bin", options)
    await task.prepare()
    await task.run()
    assert task.status.name == "COMPLETED", f"status={task.status} err={task.error}"
    return Path(task.output_path)


class TestEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = ServerFixture().__enter__()
        self.folder = tempfile.mkdtemp(prefix="oldl-test-")

    def tearDown(self) -> None:
        self.fixture.__exit__(None, None, None)
        shutil.rmtree(self.folder, ignore_errors=True)

    # -- tests -------------------------------------------------------------- #

    def test_probe_reports_size_and_range(self) -> None:
        async def main():
            opts = TaskOptions(url=f"{self.fixture.base}/file.bin", output_folder=self.folder)
            return await probe(opts.url, opts)

        result = asyncio.run(main())
        self.assertEqual(result.size, len(PAYLOAD))
        self.assertTrue(result.supports_range)
        self.assertEqual(result.etag, '"test-etag-1"')

    def test_probe_no_range(self) -> None:
        async def main():
            opts = TaskOptions(url=f"{self.fixture.base}/norange.bin", output_folder=self.folder)
            return await probe(opts.url, opts)

        result = asyncio.run(main())
        self.assertFalse(result.supports_range)

    def test_segmented_download_is_byte_exact(self) -> None:
        """The zero-merge path must reproduce the payload exactly."""
        out = asyncio.run(_download(f"{self.fixture.base}/file.bin", self.folder))
        data = out.read_bytes()
        self.assertEqual(len(data), len(PAYLOAD))
        self.assertEqual(hashlib.sha256(data).hexdigest(), PAYLOAD_SHA)
        # No resume record should survive a clean completion.
        self.assertFalse(out.with_name(out.name + ".oldl").exists())

    def test_segmented_download_many_workers(self) -> None:
        for workers in (1, 2, 3, 16):
            with self.subTest(workers=workers):
                folder = tempfile.mkdtemp(dir=self.folder)
                out = asyncio.run(
                    _download(
                        f"{self.fixture.base}/file.bin",
                        folder,
                        subworker_count=workers,
                    )
                )
                self.assertEqual(hashlib.sha256(out.read_bytes()).hexdigest(), PAYLOAD_SHA)

    def test_degrades_when_range_unsupported(self) -> None:
        """A 200 response mid-flight must trigger a single-stream restart."""
        out = asyncio.run(
            _download(
                f"{self.fixture.base}/norange.bin",
                self.folder,
                subworker_count=8,
            )
        )
        self.assertEqual(hashlib.sha256(out.read_bytes()).hexdigest(), PAYLOAD_SHA)

    def test_resume_after_interrupt(self) -> None:
        """Killing the task halfway keeps the record; a rerun completes it."""
        options = TaskOptions(
            url=f"{self.fixture.base}/file.bin",
            output_folder=self.folder,
            subworker_count=8,
        )
        task = HttpTask("file.bin", options)

        async def partial():
            await task.prepare()
            # Simulate a crash: run only the first range, then cancel.
            step = task.steps[0]
            step.end = min(step.end, step.start + 512 * 1024 - 1)
            await step.run()
            task.close()

        asyncio.run(partial())
        record = task.output_path + ".oldl"
        self.assertTrue(os.path.exists(record), "resume record missing")

        # Fresh task with the same URL must finish the job.
        task2 = HttpTask("file.bin", TaskOptions(
            url=f"{self.fixture.base}/file.bin",
            output_folder=self.folder,
            subworker_count=8,
        ))

        async def finish():
            await task2.prepare()
            await task2.run()

        asyncio.run(finish())
        data = Path(task2.output_path).read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), PAYLOAD_SHA)

    def test_file_name_deduplication(self) -> None:
        first = asyncio.run(_download(f"{self.fixture.base}/file.bin", self.folder))
        second = asyncio.run(_download(f"{self.fixture.base}/file.bin", self.folder))
        self.assertNotEqual(first, second)
        self.assertTrue(second.exists())
        self.assertEqual(first.stat().st_size, len(PAYLOAD))
        self.assertEqual(second.stat().st_size, len(PAYLOAD))

    def test_service_end_to_end(self) -> None:
        """TaskService drives a task to completion and persists it."""
        store = TaskStore(os.path.join(self.folder, "tasks.jsonl"), debounce=0)
        service = TaskService(store, max_task_num=2)
        completed: list = []
        service.taskCompleted.connect(lambda t: completed.append(t))
        service.startup()

        options = TaskOptions(url=f"{self.fixture.base}/file.bin", output_folder=self.folder)
        task = HttpTask("file.bin", options)
        service.add(task)

        for _ in range(200):
            if completed:
                break
            time.sleep(0.05)
        service.close()

        self.assertTrue(completed, "task never completed")
        out = Path(task.output_path)
        self.assertEqual(hashlib.sha256(out.read_bytes()).hexdigest(), PAYLOAD_SHA)
        self.assertTrue(os.path.exists(store.path), "task list not persisted")

        # Reload: the persisted record must round-trip.
        store2 = TaskStore(store.path)
        loaded = store2.load()
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].task_id, task.task_id)
        self.assertEqual(loaded[0].status.name, "COMPLETED")

    def test_task_status_derivation(self) -> None:
        from ol_downloader.core.model.status import TaskStatus
        from ol_downloader.core.model.task import TaskStep

        options = TaskOptions(url="http://x/a", output_folder=self.folder)
        task = Task("a", options)
        s1, s2 = TaskStep(), TaskStep()
        task.add_step(s1)
        task.add_step(s2)
        self.assertEqual(task.status, TaskStatus.WAITING)
        s1.set_status(TaskStatus.RUNNING)
        self.assertEqual(task.status, TaskStatus.RUNNING)
        s2.set_status(TaskStatus.RUNNING)
        self.assertEqual(task.status, TaskStatus.RUNNING)
        s1.set_status(TaskStatus.COMPLETED)
        self.assertEqual(task.status, TaskStatus.RUNNING)
        s2.set_status(TaskStatus.COMPLETED)
        self.assertEqual(task.status, TaskStatus.COMPLETED)
        s2.set_status(TaskStatus.FAILED)
        self.assertEqual(task.status, TaskStatus.FAILED)

    def test_resume_record_rejects_changed_remote(self) -> None:
        """A different ETag must invalidate a stale resume record."""
        from ol_downloader.core.protocols.http import _Record, _fingerprint
        from ol_downloader.core.protocols.base import ProbeResult

        old = ProbeResult(url="u", size=100, etag='"v1"')
        new = ProbeResult(url="u", size=100, etag='"v2"')
        self.assertNotEqual(_fingerprint(old, 100), _fingerprint(new, 100))
        rec = _Record(fingerprint=_fingerprint(old, 100), ranges=[[0, 0, 99]])
        path = os.path.join(self.folder, "r.oldl")
        rec.save(path)
        loaded = _Record.load(path)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.fingerprint, _fingerprint(old, 100))
        self.assertNotEqual(loaded.fingerprint, _fingerprint(new, 100))

    def test_progress_is_not_multiplied_by_subworkers(self) -> None:
        """Every subworker owns one range of ONE file.

        ``Task.file_size`` sums the step totals, so handing each step the whole
        file size reported ``size * subworker_count`` and the UI showed 1/N%
        for a finished download. The step ``total`` must be its own share.
        """
        for workers in (1, 4, 8):
            with self.subTest(workers=workers):
                folder = tempfile.mkdtemp(dir=self.folder)
                options = TaskOptions(
                    url=f"{self.fixture.base}/file.bin",
                    output_folder=folder,
                    subworker_count=workers,
                )
                task = HttpTask("file.bin", options)

                async def run():
                    await task.prepare()
                    await task.run()

                asyncio.run(run())
                self.assertEqual(task.file_size, len(PAYLOAD))
                self.assertEqual(task.received, len(PAYLOAD))
                self.assertAlmostEqual(task.progress, 100.0, places=6)
                # ``total`` is each step's own byte share, not the whole file.
                self.assertEqual(
                    sum(int(getattr(s, "total", 0)) for s in task.steps),
                    len(PAYLOAD),
                )

    def test_progress_mid_download_is_fractions_of_the_file(self) -> None:
        """Partially received bytes must map onto the real file size."""
        options = TaskOptions(
            url=f"{self.fixture.base}/file.bin",
            output_folder=self.folder,
            subworker_count=4,
        )
        task = HttpTask("file.bin", options)

        async def partial():
            await task.prepare()
            step = task.steps[0]
            step.end = min(step.end, step.start + 64 * 1024 - 1)
            await step.run()
            task.close()

        asyncio.run(partial())
        self.assertEqual(task.file_size, len(PAYLOAD))
        self.assertEqual(task.received, 64 * 1024)
        expected = 64 * 1024 * 100.0 / len(PAYLOAD)
        self.assertAlmostEqual(task.progress, expected, places=4)
        self.assertLess(task.progress, 100.0)


    # -- load balancing ----------------------------------------------------- #

    def test_rebalance_splits_a_range_and_keeps_the_total(self) -> None:
        """``_rebalance`` must move bytes from one step to a new one, not add them.

        ``Task.file_size`` sums the step totals, so a split that adds a new
        step without shrinking the owner's ``total`` reports a file bigger than
        the file. The owner's ``end`` must move too, or the two workers write
        the same bytes.
        """
        options = TaskOptions(
            url=f"{self.fixture.base}/file.bin",
            output_folder=self.folder,
            subworker_count=2,
        )
        task = HttpTask("file.bin", options)

        async def split():
            await task.prepare()
            before = [(s.start, s.end) for s in task.steps]
            new = task._rebalance()
            return before, new

        before, new = asyncio.run(split())
        self.assertIsNotNone(new, "a range big enough to halve was not split")
        self.assertEqual(len(task.steps), 3)
        self.assertEqual(task._split_seq, 1)
        # Totals still describe exactly one file.
        self.assertEqual(sum(int(s.total) for s in task.steps), len(PAYLOAD))

        # Exactly one pre-existing step was shortened (which one is the engine's
        # call: it halves the *largest* remaining range).
        changed = [
            step
            for index, step in enumerate(task.steps)
            if index < len(before) and step.end < before[index][1]
        ]
        self.assertEqual(len(changed), 1, "exactly one range should be shortened")
        owner = changed[0]
        index = task.steps.index(owner)
        # The owner was clamped to the same boundary its record entry got.
        self.assertEqual(owner.end, owner.entry[2])
        self.assertEqual(owner.total, owner.end - owner.start + 1)
        # The tail is contiguous with the shortened head and covers the rest.
        self.assertEqual(new.start, owner.end + 1)
        self.assertEqual(new.end, before[index][1])
        self.assertEqual(new.total, new.end - new.start + 1)
        self.assertIs(new.entry, owner.record.ranges[-1])
        # No overlap anywhere, no gap anywhere.
        spans = sorted((s.start, s.end) for s in task.steps)
        self.assertEqual(spans[0][0], 0)
        for (_, prev_end), (next_start, _) in zip(spans, spans[1:]):
            self.assertEqual(prev_end + 1, next_start)
        self.assertEqual(spans[-1][1], len(PAYLOAD) - 1)

    def test_rebalance_then_download_is_still_byte_exact(self) -> None:
        """A forced split runs three workers over a file built for two."""
        options = TaskOptions(
            url=f"{self.fixture.base}/file.bin",
            output_folder=self.folder,
            subworker_count=2,
        )
        task = HttpTask("file.bin", options)

        async def run():
            await task.prepare()
            self.assertIsNotNone(task._rebalance())
            await task.run()

        asyncio.run(run())
        self.assertEqual(task.status.name, "COMPLETED", task.error)
        self.assertEqual(len(task.steps), 3)
        self.assertEqual(task.file_size, len(PAYLOAD))
        out = Path(task.output_path)
        self.assertEqual(hashlib.sha256(out.read_bytes()).hexdigest(), PAYLOAD_SHA)
        self.assertFalse(out.with_name(out.name + ".oldl").exists())

    def test_rebalance_is_a_no_op_when_nothing_can_be_split(self) -> None:
        options = TaskOptions(
            url=f"{self.fixture.base}/file.bin",
            output_folder=self.folder,
            subworker_count=16,
        )
        task = HttpTask("file.bin", options)

        async def split():
            await task.prepare()
            count = len(task.steps)
            # Every range is far below 2 * MIN_SPLIT, so there is nothing to halve.
            result = task._rebalance()
            return count, result

        count, result = asyncio.run(split())
        self.assertIsNone(result)
        self.assertEqual(len(task.steps), count)

    # -- retry behaviour ----------------------------------------------------- #

    def test_retry_after_header_sets_the_wait(self) -> None:
        """A 429's ``Retry-After: 2`` must beat the ~1 s jittered backoff.

        ``backoff_delay(1)`` is ``uniform(0, 1)`` — never more than a second —
        so finishing noticeably later than that proves the header was read
        instead of the local guess.
        """
        options = TaskOptions(
            url=f"{self.fixture.base}/retry429.bin",
            output_folder=self.folder,
            subworker_count=1,
            max_retries=4,
        )
        task = HttpTask("retry429.bin", options)
        started = time.monotonic()

        async def run():
            await task.prepare()
            await task.run()

        asyncio.run(run())
        elapsed = time.monotonic() - started
        self.assertEqual(task.status.name, "COMPLETED", task.error)
        self.assertEqual(hashlib.sha256(Path(task.output_path).read_bytes()).hexdigest(), PAYLOAD_SHA)
        self.assertGreaterEqual(elapsed, 1.9, f"waited only {elapsed:.2f}s")

    def test_throttled_status_is_retryable(self) -> None:
        from ol_downloader.core.model.task import TaskError

        for status in (408, 425, 429, 503, 500, 502):
            self.assertTrue(
                TaskError.from_http_status(status, "http://x").retryable, status
            )
        for status in (400, 403, 404, 410):
            self.assertFalse(
                TaskError.from_http_status(status, "http://x").retryable, status
            )

    # -- output settings ------------------------------------------------------ #

    def test_conflict_policy_overwrite_keeps_the_path(self) -> None:
        target = Path(self.folder) / "file.bin"
        target.write_bytes(b"old")
        options = TaskOptions(
            url=f"{self.fixture.base}/file.bin",
            output_folder=self.folder,
            file_name="file.bin",
            conflict_policy="overwrite",
        )
        task = HttpTask("file.bin", options)

        async def run():
            await task.prepare()
            await task.run()

        asyncio.run(run())
        self.assertEqual(task.output_path, str(target))
        self.assertEqual(target.read_bytes(), PAYLOAD)

    def test_conflict_policy_rename_creates_a_new_path(self) -> None:
        (Path(self.folder) / "file.bin").write_bytes(b"old")
        options = TaskOptions(
            url=f"{self.fixture.base}/file.bin",
            output_folder=self.folder,
            file_name="file.bin",
            conflict_policy="rename",
        )
        task = HttpTask("file.bin", options)
        asyncio.run(task.prepare())
        self.assertNotEqual(task.output_path, str(Path(self.folder) / "file.bin"))
        self.assertTrue(Path(task.output_path).name.startswith("file (1)"))

    def test_category_by_extension_files_a_download_under_its_type(self) -> None:
        options = TaskOptions(
            url=f"{self.fixture.base}/file.bin",
            output_folder=self.folder,
            file_name="clip.mp4",
            category_by_extension=True,
        )
        task = HttpTask("clip.mp4", options)
        asyncio.run(task.prepare())
        self.assertEqual(Path(task.output_path).parent.name, "Video")

    def test_name_template_is_rendered_once(self) -> None:
        options = TaskOptions(
            url=f"{self.fixture.base}/file.bin",
            output_folder=self.folder,
            file_name="",
            name_template="{title}-{date}.{ext}",
        )
        task = HttpTask("file.bin", options)
        asyncio.run(task.prepare())
        name = Path(task.output_path).name
        self.assertTrue(
            name.startswith("file-") and name.endswith(".bin"), name
        )
        self.assertNotIn("{", name)

    def test_explicit_file_name_bypasses_the_template(self) -> None:
        options = TaskOptions(
            url=f"{self.fixture.base}/file.bin",
            output_folder=self.folder,
            file_name="kept.bin",
            name_template="{title}-renamed.{ext}",
        )
        task = HttpTask("kept.bin", options)
        asyncio.run(task.prepare())
        self.assertEqual(Path(task.output_path).name, "kept.bin")

    def test_resume_disabled_ignores_a_stale_record(self) -> None:
        """A sidecar from a previous run must not be reused when resume is off."""
        options = TaskOptions(
            url=f"{self.fixture.base}/file.bin",
            output_folder=self.folder,
            subworker_count=4,
        )
        task = HttpTask("file.bin", options)

        async def make_record():
            await task.prepare()
            record_path = task._record_path
            # Pretend the first range is half done, then persist it.
            task.steps[0].position = task.steps[0].start + 64 * 1024
            task.steps[0]._sync_record()
            return record_path, [(s.start, s.position, s.end) for s in task.steps]

        record_path, marked = asyncio.run(make_record())
        self.assertTrue(os.path.exists(record_path))

        fresh = HttpTask(
            "file.bin",
            options.with_(resume_enabled=False, subworker_count=4),
        )

        async def restart():
            await fresh.prepare()
            return fresh

        restarted = asyncio.run(restart())
        self.assertEqual(len(restarted.steps), 4)
        for step, (_, position, _) in zip(restarted.steps, marked):
            self.assertEqual(step.position, step.start, "resume was not discarded")

    def test_keep_original_time_stamps_the_output(self) -> None:
        import email.utils

        fixed = email.utils.formatdate(1_600_000_000, usegmt=True)
        options = TaskOptions(
            url=f"{self.fixture.base}/file.bin",
            output_folder=self.folder,
            keep_original_time=True,
        )
        task = HttpTask("file.bin", options)

        async def run():
            await task.prepare()
            # The test server sends no Last-Modified; inject one so the code
            # path runs, then confirm the stamp survived.
            task.probe_result.last_modified = fixed
            await task.run()

        asyncio.run(run())
        mtime = Path(task.output_path).stat().st_mtime
        self.assertAlmostEqual(mtime, 1_600_000_000, delta=2)

    def test_chunk_size_from_options_is_used_for_reads(self) -> None:
        """``chunk_size`` reaches the read loop, clamped to a sane band."""
        options = TaskOptions(
            url=f"{self.fixture.base}/file.bin",
            output_folder=self.folder,
            chunk_size=64 * 1024,
            subworker_count=1,
        )
        task = HttpTask("file.bin", options)
        asyncio.run(task.prepare())
        self.assertEqual(task.steps[0]._chunk_size(), 64 * 1024)
        # The clamp is part of the contract: 1 B and 64 MiB both land in range.
        for raw, expected in ((1, 4 * 1024), (64 * 1024 * 1024, 4 * 1024 * 1024)):
            with self.subTest(raw=raw):
                opts = TaskOptions(url="http://x/y", output_folder=self.folder, chunk_size=raw)
                self.assertEqual(HttpStep._chunk_size(HttpTask("y", opts)), expected)

    def test_single_stream_resumes_with_an_open_range(self) -> None:
        """A retry on an unknown-length stream asks for the remainder.

        Without this the worker replays a multi-gigabyte body from byte 0 on
        every dropped connection, which is what made large files look stuck.
        """

        async def main() -> HttpTask:
            opts = TaskOptions(
                url=f"{self.fixture.base}/file.bin",
                output_folder=self.folder,
                subworker_count=1,
            )
            task = HttpTask("file.bin", opts)
            await task.prepare()
            step = task.steps[0]
            # Re-shape the prepared step into an unknown-length stream that is
            # resuming from the middle, the way a retry leaves it. The prefix is
            # already on disk because a previous attempt wrote it.
            with open(task.output_path, "r+b") as handle:
                handle.write(PAYLOAD[:65536])
            step.end = -1
            step.total = 0
            step.position = 65536
            step.received = 65536
            step.resumable = True
            await task.run()
            return task

        task = asyncio.run(main())
        self.assertEqual(task.status.name, "COMPLETED")
        data = Path(task.output_path).read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), PAYLOAD_SHA)

    def test_a_range_ignoring_origin_restarts_at_zero(self) -> None:
        """Open-ended Range answered with 200 must rewind, not shift bytes.

        Writing a full body at ``position`` would leave the first ``position``
        bytes intact but every later byte offset by that much — a file of the
        right length with silently corrupt content.
        """

        async def main() -> HttpTask:
            opts = TaskOptions(
                url=f"{self.fixture.base}/norange.bin",
                output_folder=self.folder,
                subworker_count=1,
            )
            task = HttpTask("file.bin", opts)
            await task.prepare()
            step = task.steps[0]
            step.end = -1
            step.total = 0
            step.position = 65536
            step.received = 65536
            step.resumable = True
            await task.run()
            return task

        task = asyncio.run(main())
        self.assertEqual(task.status.name, "COMPLETED")
        data = Path(task.output_path).read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), PAYLOAD_SHA)

    def test_default_chunk_size_falls_back_to_the_builtin(self) -> None:
        opts = TaskOptions(url="http://x/y", output_folder=self.folder)
        self.assertEqual(HttpStep._chunk_size(HttpTask("y", opts)), 4 * 1024)


class _MediaHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: D102 - silence the test server
        pass


class TestMerge(unittest.TestCase):
    """The ffmpeg post-step: a video-only download plus an audio stream.

    The media is generated with ffmpeg itself (a synthetic 1s clip), so the
    test proves the *whole* path — download, ``ffmpeg -c copy``, replace —
    rather than just that a command line was assembled.
    """

    @classmethod
    def setUpClass(cls) -> None:
        from ol_downloader.platform.ffmpeg import ffmpeg_path

        cls.ffmpeg = ffmpeg_path()
        if not cls.ffmpeg:
            raise unittest.SkipTest("no ffmpeg available")
        cls.root = Path(tempfile.mkdtemp(prefix="oldl-merge-"))
        _run(
            [cls.ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi",
             "-i", "testsrc=size=64x48:rate=10", "-t", "1", "-an",
             "-pix_fmt", "yuv420p", str(cls.root / "v.mp4")]
        )
        _run(
            [cls.ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi",
             "-i", "sine=frequency=440", "-t", "1", str(cls.root / "a.m4a")]
        )
        handler = functools.partial(_MediaHandler, directory=str(cls.root))
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.root, ignore_errors=True)

    def test_a_video_only_download_is_merged_with_the_audio(self) -> None:
        folder = tempfile.mkdtemp(prefix="oldl-merge-out-")
        self.addCleanup(shutil.rmtree, folder, True)
        base = f"http://127.0.0.1:{self.port}"
        out = asyncio.run(
            _download(
                f"{base}/v.mp4",
                folder,
                file_name="merged.mp4",
                merge_audio_url=f"{base}/a.m4a",
            )
        )
        data = out.read_bytes()
        self.assertIn(b"vide", data, "the merged file lost its video track")
        self.assertIn(b"soun", data, "the audio track was never merged in")
        self.assertEqual(out.name, "merged.mp4")
        # The temporary ``.audio``/``.mux`` files must not survive.
        leftovers = sorted(p.name for p in Path(folder).iterdir())
        self.assertEqual(leftovers, ["merged.mp4"])

    def test_without_an_audio_url_the_video_is_left_alone(self) -> None:
        folder = tempfile.mkdtemp(prefix="oldl-merge-out-")
        self.addCleanup(shutil.rmtree, folder, True)
        base = f"http://127.0.0.1:{self.port}"
        out = asyncio.run(_download(f"{base}/v.mp4", folder, file_name="plain.mp4"))
        data = out.read_bytes()
        self.assertIn(b"vide", data)
        self.assertNotIn(b"soun", data, "nothing should have been merged")


class TestPostProcessingStatus(unittest.TestCase):
    """The merge runs after the step list is complete; the status must not.

    Regression: ``Task.to_dict`` (called by the store on every save) recomputes
    the status from the steps. With every HTTP step finished but the merge
    still running, that recomputation reported COMPLETED, so the queue freed
    the slot and the caller tore down the process mid-merge. The download
    looked finished and had no audio.
    """

    def test_post_processing_keeps_the_task_running(self) -> None:
        task = HttpTask("clip.mp4", TaskOptions(url="http://127.0.0.1:1/x", output_folder="."))
        self.assertEqual(task.status, TaskStatus.WAITING)
        task._post_processing = True  # noqa: SLF001 - the flag under test
        try:
            self.assertEqual(task.status, TaskStatus.RUNNING)
            # The value the store persists must agree with the live status.
            self.assertEqual(task.to_dict()["status"], int(TaskStatus.RUNNING))
        finally:
            task._post_processing = False  # noqa: SLF001


class TestSpeedStability(unittest.TestCase):
    """The meter must not swing several-fold on a steady transfer.

    Regression guard for the "speed keeps breaking up" report: the old meter
    re-armed a fresh ``threading.Timer`` every tick, so intervals drifted and
    ``bytes / elapsed`` oscillated even when the transfer was constant.
    """

    def test_a_steady_feed_produces_a_steady_reading(self) -> None:
        from ol_downloader.core.engine.speed import SpeedMeter

        meter = SpeedMeter(tick=0.05)
        meter.start()
        self.addCleanup(meter.stop)
        samples: list[float] = []
        per_tick = 200 * 1024
        for _ in range(24):
            meter.add(per_tick)
            time.sleep(0.06)
            samples.append(meter.speed)
        # Ignore the warm-up ticks, where no average exists yet.
        steady = [v for v in samples[3:] if v > 0]
        self.assertGreaterEqual(len(steady), 10)
        lo, hi = min(steady), max(steady)
        self.assertLess(hi / lo, 2.0, f"speed swings {hi / lo:.1f}x: {samples}")

    def test_a_single_quiet_tick_does_not_zero_the_reading(self) -> None:
        from ol_downloader.core.engine.speed import SpeedMeter

        meter = SpeedMeter(tick=0.05)
        meter.start()
        self.addCleanup(meter.stop)
        meter.add(500 * 1024)
        time.sleep(0.12)
        peak = meter.speed
        self.assertGreater(peak, 0)
        # One tick with no bytes is a real stall, but the displayed value must
        # decay rather than flicker to zero and back.
        time.sleep(0.06)
        self.assertGreater(meter.speed, 0)
        self.assertLess(meter.speed, peak)
        self.assertEqual(meter.raw_speed, 0.0)

    def test_stop_joins_the_tick_thread(self) -> None:
        from ol_downloader.core.engine.speed import SpeedMeter

        meter = SpeedMeter(tick=0.05)
        meter.start()
        thread = meter._thread  # noqa: SLF001 - asserting the lifecycle
        self.assertIsNotNone(thread)
        meter.stop()
        self.assertFalse(thread.is_alive())
        # Idempotent: a second stop must not raise.
        meter.stop()

    def test_task_speed_reads_the_shared_meter(self) -> None:
        """A task's rate is the meter's window, not a sum over its workers."""
        from ol_downloader.core.protocols.http import HttpStep

        class _Meter:
            speed = 1234567.0

        task = HttpTask("clip.mp4", TaskOptions(url="http://127.0.0.1:1/x",
                                                output_folder="."))
        task._meter = _Meter()  # noqa: SLF001
        # Status is derived from the steps, so drive it the way the engine does.
        worker = HttpStep(url="http://127.0.0.1:1/x", path="",
                          options=task.options)
        worker.set_status(TaskStatus.RUNNING)
        task.add_step(worker)
        self.assertEqual(task.status, TaskStatus.RUNNING)
        self.assertEqual(task.speed, 1234567.0)
        # Not running -> no throughput to report, whatever the meter says.
        worker.set_status(TaskStatus.PAUSED)
        self.assertEqual(task.speed, 0.0)


def _run(command: list[str]) -> None:
    result = subprocess.run(command, capture_output=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.decode("utf-8", "replace"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
