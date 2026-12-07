"""Card-key licensing: HWID stability, gate admission, and the service guard.

Uses a throwaway data dir and a fake HTTP server standing in for ``faka``, so
nothing here touches the real activation backend or the user's profile.
"""

from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ol_downloader.core.config.cfg import DownloadConfig  # noqa: E402
from ol_downloader.core.engine.service import TaskService  # noqa: E402
from ol_downloader.core.engine.store import TaskStore  # noqa: E402
from ol_downloader.core.model.task import Task, TaskError, TaskOptions  # noqa: E402
from ol_downloader.platform import license as lic  # noqa: E402


class _FakeServer(BaseHTTPRequestHandler):
    """Minimal stand-in for ``/api/oldl/activate`` and ``/check``.

    Signs its response exactly like the real backend, so the client's HMAC +
    nonce verification is exercised. Flags let a test impersonate an on-path
    attacker who tampers with the body after it was signed.
    """

    respond_valid = True
    respond_device_ok = True
    tamper_after_sign = False
    drop_signature = False
    calls: list = []

    def log_message(self, *args):  # silence
        pass

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        type(self).calls.append((self.path, body))
        nonce = str(body.get("nonce") or "")
        payload = {
            "code": 0 if self.respond_valid else 1,
            "valid": self.respond_valid,
            "device_ok": self.respond_device_ok,
            "message": "ok" if self.respond_valid else "卡號已停用",
            "remaining": 0,
            "product": "OLdownloader",
            "max_devices": 5,
            "bound_devices": 1 if self.respond_device_ok else 0,
            "device_name": "test",
            "nonce": nonce,
        }
        payload["sig"] = lic._response_signature(nonce, payload)
        if self.tamper_after_sign:
            # Forge "logged in" without re-signing, as a MITM would.
            payload["valid"] = True
            payload["device_ok"] = True
        if self.drop_signature:
            payload["sig"] = ""
        data = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class _TempProfile:
    """Point ``platform.paths`` at a scratch dir for the duration of a test."""

    def __enter__(self):
        from ol_downloader.platform import paths

        self._tmp = tempfile.TemporaryDirectory(prefix="oldl_lic_")
        paths.set_data_dir(self._tmp.name)
        # license.py captured the old paths at import; rebind its file paths.
        lic.STATE_FILE = Path(self._tmp.name) / "license.json"
        lic.DEVICE_FILE = Path(self._tmp.name) / "device.id"
        lic._hwid_cache = None
        return Path(self._tmp.name)

    def __exit__(self, *exc):
        self._tmp.cleanup()


class HwidTests(unittest.TestCase):
    def test_hwid_is_stable_and_32_hex(self):
        with _TempProfile():
            first = lic.device_hwid()
            lic._hwid_cache = None  # force re-derivation from the salt file
            second = lic.device_hwid()
            self.assertEqual(first, second)
            self.assertEqual(len(first), 32)
            int(first, 16)

    def test_hwid_changes_with_a_new_salt(self):
        with _TempProfile():
            first = lic.device_hwid()
            path = lic.DEVICE_FILE
            data = json.loads(path.read_text(encoding="utf-8"))
            data["salt"] = "different-salt"
            path.write_text(json.dumps(data), encoding="utf-8")
            lic._hwid_cache = None
            self.assertNotEqual(first, lic.device_hwid())


class GateTests(unittest.TestCase):
    def setUp(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FakeServer)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.server_url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        _FakeServer.calls = []
        _FakeServer.respond_valid = True
        _FakeServer.respond_device_ok = True
        _FakeServer.tamper_after_sign = False
        _FakeServer.drop_signature = False

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def _config(self, **overrides):
        cfg = DownloadConfig()
        cfg.set("license_enabled", True)
        cfg.set("license_server", self.server_url)
        for key, value in overrides.items():
            cfg.set(key, value)
        return cfg

    def test_activation_binds_and_unlocks(self):
        with _TempProfile():
            cfg = self._config()
            gate = lic.LicenseGate(cfg)
            status = gate.activate("CARD-0001")
            self.assertTrue(status.unlocked)
            self.assertTrue(gate.unlocked)
            self.assertEqual(cfg.get("license_key"), "CARD-0001")
            self.assertTrue(_FakeServer.calls[0][0].endswith("/api/oldl/activate"))

    def test_suspended_key_stays_locked(self):
        with _TempProfile():
            _FakeServer.respond_valid = False
            cfg = self._config()
            gate = lic.LicenseGate(cfg)
            status = gate.activate("DEAD-CARD")
            self.assertFalse(status.unlocked)
            self.assertFalse(gate.unlocked)
            self.assertIn("停用", status.message)

    def test_unreachable_server_locks_even_with_a_valid_cache(self):
        with _TempProfile():
            cfg = self._config(license_key="CARD-0001")
            good = lic.LicenseGate(cfg)
            good.activate("CARD-0001")
            self.assertTrue(good.unlocked)
            # Now point at a dead port and re-check: must lock, not trust cache.
            cfg.set("license_server", "http://127.0.0.1:1")
            gate = lic.LicenseGate(cfg)
            status = gate.refresh()
            self.assertFalse(status.valid)
            self.assertFalse(gate.unlocked)
            self.assertFalse(gate.reachable)

    def test_disabled_gate_is_always_unlocked(self):
        with _TempProfile():
            cfg = self._config()
            cfg.set("license_enabled", False)
            gate = lic.LicenseGate(cfg)
            self.assertTrue(gate.unlocked)
            ok, message = gate.admit()
            self.assertTrue(ok)
            self.assertEqual(message, "")

    def test_dead_server_is_normalised(self):
        with _TempProfile():
            cfg = self._config(license_server="https://olpan-faka.onrender.com")
            gate = lic.LicenseGate(cfg)
            self.assertEqual(gate.server, lic.DEFAULT_SERVER)
            self.assertEqual(cfg.get("license_server"), lic.DEFAULT_SERVER)

    def test_invalid_key_does_not_clobber_a_working_key(self):
        with _TempProfile():
            cfg = self._config(license_key="GOOD-CARD")
            gate = lic.LicenseGate(cfg)
            gate.activate("GOOD-CARD")
            self.assertEqual(cfg.get("license_key"), "GOOD-CARD")
            _FakeServer.respond_valid = False
            status = gate.activate("TYPO-CARD")
            self.assertFalse(status.unlocked)
            self.assertEqual(cfg.get("license_key"), "GOOD-CARD")

    def test_packaged_build_ignores_the_kill_switch(self):
        from unittest import mock

        with _TempProfile():
            cfg = self._config()
            cfg.set("license_enabled", False)
            with mock.patch.object(lic.paths, "is_frozen", return_value=True):
                gate = lic.LicenseGate(cfg)
                self.assertTrue(gate.enabled)

    def test_signed_response_is_required_and_verified(self):
        with _TempProfile():
            cfg = self._config()
            gate = lic.LicenseGate(cfg)
            status = gate.activate("CARD-0001")  # raises if signature fails
            self.assertTrue(status.unlocked)
            self.assertTrue(_FakeServer.calls[0][1].get("nonce"))

    def test_tampered_response_is_rejected(self):
        with _TempProfile():
            _FakeServer.respond_valid = False
            _FakeServer.tamper_after_sign = True  # forge "valid" without re-signing
            cfg = self._config(license_key="CARD-0001")
            gate = lic.LicenseGate(cfg)
            with self.assertRaises(lic.LicenseError):
                gate.activate("CARD-0001")

    def test_unsigned_response_is_rejected(self):
        with _TempProfile():
            _FakeServer.drop_signature = True
            cfg = self._config()
            gate = lic.LicenseGate(cfg)
            with self.assertRaises(lic.LicenseError):
                gate.activate("CARD-0001")


class ServiceGuardTests(unittest.TestCase):
    def test_guard_blocks_add_with_a_task_error(self):
        def deny(_task):
            return False, "尚未啟用"

        with _TempProfile():
            service = TaskService(TaskStore(str(lic.DEVICE_FILE).replace(".id", ".jsonl")),
                                  guard=deny)
            options = TaskOptions(url="https://example.com/x.bin",
                                  output_folder=str(Path(tempfile.gettempdir())))
            task = Task("x.bin", options)
            with self.assertRaises(TaskError) as ctx:
                service.add(task)
            self.assertEqual(ctx.exception.code, "license")
            service.close()

    def test_guard_allows_add_when_admitted(self):
        calls = []

        def allow(task):
            calls.append(task)
            return True, ""

        with _TempProfile():
            service = TaskService(TaskStore(str(lic.DEVICE_FILE).replace(".id", ".jsonl")),
                                  guard=allow)
            options = TaskOptions(url="https://example.com/x.bin",
                                  output_folder=str(Path(tempfile.gettempdir())),
                                  start_immediately=False)
            task = Task("x.bin", options)
            service.add(task)
            self.assertEqual(len(service.tasks()), 1)
            self.assertEqual(len(calls), 1)
            service.close()


if __name__ == "__main__":
    unittest.main()
