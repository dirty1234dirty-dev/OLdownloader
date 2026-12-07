"""Tests for the headless CLI (``ol_downloader.cli``).

Run with ``python -m pytest tests/test_cli.py`` or
``python tests/test_cli.py`` (no pytest required).

The CLI is the only consumer of ``core`` that is allowed to talk to a human,
so these tests pin the *contract*: exit codes (0/1/2), stdout being the data
channel (machine-readable output must be parseable) and stderr being the
diagnostic channel. Everything runs against a throwaway ``--data-dir`` so the
developer's real task list is never touched.
"""

from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
import random
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ol_downloader.cli import EXIT_ERROR, EXIT_OK, EXIT_USAGE, main  # noqa: E402
from ol_downloader.cli.main import build_parser  # noqa: E402
from ol_downloader.core.config.cfg import config  # noqa: E402
from ol_downloader.core.model.status import TaskStatus  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = random.Random(0xC11).randbytes(256 * 1024)


class _Handler(http.server.BaseHTTPRequestHandler):
    """Serves PAYLOAD with Range semantics (including 206)."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # noqa: D102 - silence the test server
        pass

    def do_HEAD(self):  # noqa: N802
        if self.path.split("?")[0] != "/file.bin":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(PAYLOAD)))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/missing":
            self.send_error(404)
            return
        if path != "/file.bin":
            self.send_error(404)
            return
        total = len(PAYLOAD)
        rng = self.headers.get("Range")
        if rng:
            start_s, _, end_s = rng.partition("=")[2].partition("-")
            start = int(start_s) if start_s else 0
            end = min(int(end_s) if end_s else total - 1, total - 1)
            body = PAYLOAD[start : end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(total))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self.wfile.write(PAYLOAD)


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


def run_cli(*argv: str) -> tuple[int, str, str]:
    """Invoke ``main`` in-process and capture both channels."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


class CliTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.data_dir = tempfile.mkdtemp(prefix="oldl-cli-")
        self.out_dir = tempfile.mkdtemp(prefix="oldl-cli-out-")
        # ``config`` is a process-wide singleton: without an explicit reset a
        # value written by an earlier test would silently persist here, because
        # ``load()`` only overwrites keys the file actually contains.
        config.path = os.path.join(self.data_dir, "config.json")
        config.reset()

    def tearDown(self) -> None:
        shutil.rmtree(self.data_dir, ignore_errors=True)
        shutil.rmtree(self.out_dir, ignore_errors=True)

    def cli(self, *argv: str) -> tuple[int, str, str]:
        return run_cli(*argv, "--data-dir", self.data_dir)


class TestUsageAndExitCodes(CliTestCase):
    def test_help_succeeds_and_writes_to_stdout(self) -> None:
        code, out, _ = run_cli("--help")
        self.assertEqual(code, EXIT_OK)
        self.assertIn("oldl", out)
        self.assertIn("<command>", out)

    def test_no_command_is_a_usage_error(self) -> None:
        code, out, err = run_cli()
        self.assertEqual(code, EXIT_USAGE)
        self.assertEqual(out, "")
        self.assertIn("usage:", err)

    def test_unknown_command_is_a_usage_error(self) -> None:
        code, _, err = self.cli("bogus")
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("invalid choice", err)

    def test_parser_is_reusable_and_lists_every_command(self) -> None:
        parser = build_parser()
        actions = [a for a in parser._actions if a.dest == "command"]
        self.assertEqual(len(actions), 1)
        self.assertEqual(
            sorted(actions[0].choices),
            sorted(
                [
                    "add",
                    "clear-completed",
                    "config",
                    "delete",
                    "license",
                    "list",
                    "pause",
                    "resume",
                    "serve",
                    "start",
                    "parse",
                ]
            ),
        )

    def test_bad_header_is_a_usage_error(self) -> None:
        code, _, err = run_cli(
            "add", "http://example.com/a.mp4", "--header", "broken", "--data-dir", self.data_dir
        )
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("--header expects", err)


class TestList(CliTestCase):
    def test_empty_store_reports_no_tasks(self) -> None:
        code, out, _ = self.cli("list")
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(out.strip(), "No tasks.")

    def test_json_output_is_parseable(self) -> None:
        code, out, _ = self.cli("list", "--json")
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(json.loads(out), [])

    def test_data_dir_is_created_on_demand(self) -> None:
        nested = os.path.join(self.data_dir, "profile")
        code, out, _ = run_cli("list", "--data-dir", nested)
        self.assertEqual(code, EXIT_OK)
        self.assertTrue(os.path.isdir(nested))


class TestConfig(CliTestCase):
    def test_get_returns_the_effective_value(self) -> None:
        code, out, _ = self.cli("config", "--get", "max_retries")
        self.assertEqual(code, EXIT_OK)
        self.assertTrue(out.strip().isdigit())

    def test_set_persists_and_reads_back(self) -> None:
        code, out, _ = self.cli("config", "--set", "max_retries=3")
        self.assertEqual(code, EXIT_OK)
        self.assertIn("3", out)
        config_file = os.path.join(self.data_dir, "config.json")
        self.assertTrue(os.path.exists(config_file))

        code, out, _ = self.cli("config", "--get", "max_retries")
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(out.strip(), "3")

    def test_unknown_key_is_an_error(self) -> None:
        code, _, err = self.cli("config", "--get", "definitely_not_a_key")
        self.assertEqual(code, EXIT_ERROR)
        self.assertIn("unknown config key", err)

    def test_set_without_equals_is_a_usage_error(self) -> None:
        code, _, err = self.cli("config", "--set", "max_retries")
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("key=value", err)

    def test_set_with_an_unparsable_value_is_an_error(self) -> None:
        code, _, err = self.cli("config", "--set", "max_retries=many")
        self.assertEqual(code, EXIT_ERROR)
        self.assertIn("integer", err)

    def test_set_boolean_accepts_the_documented_spellings(self) -> None:
        for raw, expected in (("yes", "true"), ("off", "false")):
            with self.subTest(raw=raw):
                code, _, _ = self.cli("config", "--set", f"verify_ssl={raw}")
                self.assertEqual(code, EXIT_OK)
                code, out, _ = self.cli("config", "--get", "verify_ssl")
                self.assertEqual(out.strip(), expected)

    def test_dumps_every_key_without_a_selector(self) -> None:
        code, out, _ = self.cli("config")
        self.assertEqual(code, EXIT_OK)
        self.assertIn("max_retries", out)
        self.assertIn("user_agent", out)


class TestTaskVerbs(CliTestCase):
    def test_start_pause_delete_on_an_unknown_id_fail(self) -> None:
        for verb in ("start", "resume", "pause", "delete"):
            with self.subTest(verb=verb):
                code, _, err = self.cli(verb, "nosuchtask")
                self.assertEqual(code, EXIT_ERROR)
                self.assertIn("no task matching", err)

    def test_clear_completed_on_an_empty_store_succeeds(self) -> None:
        code, out, _ = self.cli("clear-completed")
        self.assertEqual(code, EXIT_OK)
        self.assertIn("removed 0", out)

    def test_id_prefix_matching_is_reported_when_ambiguous(self) -> None:
        # Two tasks whose ids share a prefix, stored without running them.
        from ol_downloader.core.engine.store import TaskStore
        from ol_downloader.core.model.task import Task, TaskOptions

        store = TaskStore(os.path.join(self.data_dir, "tasks.jsonl"), debounce=0)
        tasks = [
            Task("a", TaskOptions(url="http://127.0.0.1:1/a", output_folder=self.out_dir), task_id="abcdef"),
            Task("b", TaskOptions(url="http://127.0.0.1:1/b", output_folder=self.out_dir), task_id="abcxyz"),
        ]
        store.save(tasks, immediate=True)

        code, _, err = self.cli("start", "abc")
        self.assertEqual(code, EXIT_ERROR)
        self.assertIn("ambiguous", err)

        code, _, err = self.cli("start", "abcdef")
        self.assertEqual(code, EXIT_ERROR)  # found, but the URL is unreachable
        self.assertNotIn("ambiguous", err)


class TestParse(CliTestCase):
    def test_direct_media_url_prints_a_media_record(self) -> None:
        code, out, _ = self.cli("parse", "https://example.com/clip.mp4")
        self.assertEqual(code, EXIT_OK)
        record = json.loads(out)
        self.assertEqual(record["ext"], "mp4")
        self.assertEqual(record["formats"][0]["url"], "https://example.com/clip.mp4")

    def test_a_page_without_media_exits_with_an_error(self) -> None:
        code, out, err = self.cli("parse", "http://127.0.0.1:1/nowhere")
        self.assertEqual(code, EXIT_ERROR)
        self.assertEqual(json.loads(out)["formats"], [])
        self.assertIn("no media found", err)


class TestEndToEnd(CliTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.fixture = ServerFixture().__enter__()

    def tearDown(self) -> None:
        self.fixture.__exit__(None, None, None)
        super().tearDown()

    def test_add_downloads_the_file_and_persists_the_record(self) -> None:
        url = f"{self.fixture.base}/file.bin"
        code, out, err = self.cli("add", url, "-o", self.out_dir, "-n", "file.bin")
        self.assertEqual(code, EXIT_OK, err)
        target = Path(self.out_dir) / "file.bin"
        self.assertTrue(target.exists())
        self.assertEqual(target.read_bytes(), PAYLOAD)

        code, out, _ = self.cli("list", "--json")
        self.assertEqual(code, EXIT_OK)
        records = json.loads(out)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["status"], int(TaskStatus.COMPLETED))
        self.assertEqual(records[0]["name"], "file.bin")
        self.assertIn("protocols.http", records[0]["type"])

    def test_add_failure_exits_with_an_error(self) -> None:
        url = f"{self.fixture.base}/missing"
        code, _, err = self.cli("add", url, "-o", self.out_dir, "-n", "gone.bin")
        self.assertEqual(code, EXIT_ERROR)
        self.assertIn("error:", err)

    def test_completed_task_can_be_deleted_from_disk(self) -> None:
        url = f"{self.fixture.base}/file.bin"
        code, _, err = self.cli("add", url, "-o", self.out_dir, "-n", "file.bin")
        self.assertEqual(code, EXIT_OK, err)

        code, out, _ = self.cli("list", "--json")
        task_id = json.loads(out)[0]["task_id"]

        code, out, _ = self.cli("delete", task_id, "--remove-files")
        self.assertEqual(code, EXIT_OK)
        self.assertIn("deleted", out)
        self.assertFalse((Path(self.out_dir) / "file.bin").exists())

        code, out, _ = self.cli("list", "--json")
        self.assertEqual(json.loads(out), [])

    def test_a_failed_task_can_be_started_again(self) -> None:
        url = f"{self.fixture.base}/missing"
        code, _, err = self.cli("add", url, "-o", self.out_dir, "-n", "gone.bin")
        self.assertEqual(code, EXIT_ERROR, err)

        code, out, _ = self.cli("list", "--json")
        records = json.loads(out)
        self.assertEqual(len(records), 1)
        # The failure happened in ``prepare()``, before any step existed, and
        # task status is *derived from steps* — so the record stays WAITING and
        # ``start`` is free to retry it (which the next assertion proves).
        self.assertEqual(records[0]["status"], int(TaskStatus.WAITING))
        self.assertEqual(records[0]["steps"], [])
        task_id = records[0]["task_id"]

        # ``start`` must find the record by id and re-run it (here it fails
        # again, which is exactly what the exit code has to report).
        code, _, err = self.cli("start", task_id)
        self.assertEqual(code, EXIT_ERROR, err)
        self.assertNotIn("no task matching", err)
        # The reloaded record must be an HttpTask again: only then does
        # ``prepare()`` run and produce a real probe error (rather than the
        # "unhandled" AttributeError of the base class, which has no run()).
        self.assertIn("HTTP 404", err)

    def test_pause_and_clear_completed_on_a_finished_task(self) -> None:
        url = f"{self.fixture.base}/file.bin"
        code, _, err = self.cli("add", url, "-o", self.out_dir, "-n", "file.bin")
        self.assertEqual(code, EXIT_OK, err)

        code, out, _ = self.cli("list", "--json")
        task_id = json.loads(out)[0]["task_id"]

        code, out, _ = self.cli("pause", task_id)
        self.assertEqual(code, EXIT_OK)
        self.assertIn("paused", out)

        code, out, _ = self.cli("clear-completed")
        self.assertEqual(code, EXIT_OK)
        self.assertIn("removed 1", out)

        code, out, _ = self.cli("list", "--json")
        self.assertEqual(json.loads(out), [])


class TestModuleEntrypoint(unittest.TestCase):
    def test_python_dash_m_runs_the_same_cli(self) -> None:
        for module in ("ol_downloader", "ol_downloader.cli"):
            with self.subTest(module=module):
                data_dir = tempfile.mkdtemp(prefix="oldl-mod-")
                try:
                    proc = subprocess.run(
                        [sys.executable, "-m", module, "list", "--data-dir", data_dir],
                        cwd=str(REPO_ROOT),
                        capture_output=True,
                        text=True,
                        timeout=120,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertIn("No tasks.", proc.stdout)
                    self.assertNotIn("RuntimeWarning", proc.stderr)
                finally:
                    shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
