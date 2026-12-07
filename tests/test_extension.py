"""Tests for the browser extension (``extension/chrome``).

No browser is involved. What is tested is everything that can be wrong
*without* a browser, i.e. every way the extension can be shipped broken:

* the manifest parses, is MV3, and every file it names exists;
* every ``chrome.*`` API the scripts call is covered by a declared
  permission (a missing permission is a runtime error in the user's browser
  and nothing here would otherwise notice);
* the four locale catalogues have identical key sets, and every key the
  scripts ask for exists;
* the scripts parse as ES2017 — the extension has **no build step**, so the
  file that is read is the file that is shipped, and a stray ``?.`` would
  only surface when Chrome refuses to load the worker;
* the extension and the Python bridge agree on the numbers that must match
  (default port, port span, protocol version) and on the routes that exist.

That last group is the reason this file earns its keep: those two halves
live in two languages and are edited by different hands, so nothing but a
test keeps ``PORT_SPAN = 24`` from meaning two things.
"""

from __future__ import annotations

import json
import re
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ol_downloader.core.config.cfg import config  # noqa: E402
from ol_downloader.core.server import DEFAULT_PORT, PORT_SPAN, PROTOCOL_VERSION  # noqa: E402
from ol_downloader.core.server.bridge import BridgeServer  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "extension" / "chrome"
LOCALES = EXTENSION / "_locales"

MANIFEST = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))

SCRIPTS = ("background.js", "content.js", "popup.js")


def _read(name: str) -> str:
    return (EXTENSION / name).read_text(encoding="utf-8")


def _catalogue(locale: str) -> dict[str, dict[str, str]]:
    path = LOCALES / locale / "messages.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _used_i18n_keys(text: str) -> set[str]:
    """Keys asked for via ``chrome.i18n.getMessage`` or the popup's ``t``."""
    keys: set[str] = set()
    for pattern in (
        r"chrome\.i18n\.getMessage\(\s*[\"']([A-Za-z0-9_]+)[\"']",
        # ``\b`` keeps this from matching the ``t`` in ``createElement(``.
        r"\bt\(\s*[\"']([A-Za-z0-9_]+)[\"']",
        # The popup markup labels its strings declaratively; the popup script
        # resolves them through the same catalogue at boot.
        r'data-label="([A-Za-z0-9_]+)"',
    ):
        keys.update(re.findall(pattern, text))
    return keys


def _shipped_text() -> str:
    """Every source file a message key could legitimately appear in.

    The unreachable-key check needs the *whole* shipped surface: a key used
    only by the popup markup or by a per-tab feature script is still live.
    """
    parts = [EXTENSION / name for name in SCRIPTS]
    parts.append(EXTENSION / "popup.html")
    parts.append(EXTENSION / "page-overlay.js")
    parts.append(EXTENSION / "manifest.json")
    parts.extend(sorted((EXTENSION / "features").glob("*.js")))
    return "\n".join(path.read_text(encoding="utf-8") for path in parts)


class ExtensionManifestTests(unittest.TestCase):
    def test_the_manifest_is_mv3_with_every_declared_file_present(self) -> None:
        self.assertEqual(MANIFEST["manifest_version"], 3)
        self.assertEqual(MANIFEST["default_locale"], "en")
        self.assertEqual(
            MANIFEST["background"]["service_worker"], "background.js"
        )
        self.assertEqual(MANIFEST["action"]["default_popup"], "popup.html")

        referenced = {"manifest.json", "popup.html", "background.js"}
        referenced.update(
            script
            for block in MANIFEST.get("content_scripts", [])
            for script in block.get("js", [])
        )
        referenced.update(
            path for path in MANIFEST["action"]["default_icon"].values()
        )
        referenced.update(MANIFEST.get("icons", {}).values())
        for relative in sorted(referenced):
            with self.subTest(file=relative):
                self.assertTrue((EXTENSION / relative).is_file(), relative)

    def test_the_default_locale_directory_exists(self) -> None:
        self.assertTrue((LOCALES / MANIFEST["default_locale"] / "messages.json").is_file())

    def test_every_manifest_message_placeholder_resolves(self) -> None:
        english = _catalogue(MANIFEST["default_locale"])
        text = (EXTENSION / "manifest.json").read_text(encoding="utf-8")
        placeholders = set(re.findall(r"__MSG_([A-Za-z0-9_]+)__", text))
        self.assertTrue(placeholders)
        missing = {name for name in placeholders if name not in english}
        self.assertEqual(missing, set(), f"manifest references undefined messages: {missing}")

    def test_host_permissions_are_loopback_plus_all_urls(self) -> None:
        hosts = set(MANIFEST["host_permissions"])
        self.assertIn("<all_urls>", hosts)
        self.assertIn("http://127.0.0.1/*", hosts)
        self.assertIn("http://localhost/*", hosts)

    def test_the_declared_permissions_cover_the_apis_the_scripts_call(self) -> None:
        # A ``chrome.foo.*`` call with no ``foo`` permission throws in the
        # user's browser; there is no other place this is checked.
        api_to_permission = {
            "alarms": "alarms",
            "contextMenus": "contextMenus",
            "declarativeNetRequest": "declarativeNetRequest",
            "downloads": "downloads",
            "scripting": "scripting",
            "storage": "storage",
            "tabs": "tabs",
        }
        declared = set(MANIFEST["permissions"])
        source = _shipped_text()
        used = set(re.findall(r"chrome\.([A-Za-z]+)\.", source))
        # i18n and runtime are always available and need no permission;
        # webRequest is granted by host permissions in MV3; action and
        # commands are manifest keys rather than permissions.
        always_available = {
            "i18n",
            "runtime",
            "webRequest",
            "action",
            "commands",
        }
        for api in sorted(used - always_available):
            with self.subTest(api=api):
                self.assertIn(api, api_to_permission, f"unknown API chrome.{api}")
                self.assertIn(api_to_permission[api], declared)

    def test_every_declared_permission_is_actually_used(self) -> None:
        # The mirror of the test above: a permission the code never calls is
        # a scary install-time warning for no feature.
        declared = set(MANIFEST["permissions"])
        used = set(re.findall(r"chrome\.([A-Za-z]+)\.", _shipped_text()))
        unused = sorted(declared - used - {"sidePanel"})
        self.assertEqual(unused, [], f"declared but unused permissions: {unused}")

    def test_webrequest_is_used_without_the_forbidden_blocking_mode(self) -> None:
        # ``webRequestBlocking`` was removed in MV3; a listener registered
        # with "blocking" would silently never fire.
        source = _read("background.js")
        self.assertNotIn('"blocking"', source)
        self.assertNotIn("'blocking'", source)

    def test_icons_are_pngs_matching_their_named_size(self) -> None:
        for size in (16, 32, 48, 128):
            path = EXTENSION / "icons" / f"icon{size}.png"
            with self.subTest(icon=path.name):
                data = path.read_bytes()
                self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n", "not a PNG")
                width, height = struct.unpack(">II", data[16:24])
                self.assertEqual((width, height), (size, size))


class ExtensionLocaleTests(unittest.TestCase):
    def test_message_keys_are_names_chrome_accepts(self) -> None:
        """A key with anything but ``[A-Za-z0-9_]`` makes Chrome refuse the
        whole extension: *"Name of a key ... is invalid. Could not load
        manifest."* The dot in ``site.parts`` is exactly that mistake."""
        for locale_dir in sorted(p for p in LOCALES.iterdir() if p.is_dir()):
            for key in _catalogue(locale_dir.name):
                with self.subTest(locale=locale_dir.name, key=key):
                    self.assertRegex(key, r"^[A-Za-z0-9_]+$")

    def test_every_locale_has_the_same_keys_as_the_default(self) -> None:
        english = _catalogue(MANIFEST["default_locale"])
        locales = sorted(p.name for p in LOCALES.iterdir() if p.is_dir())
        self.assertIn(MANIFEST["default_locale"], locales)
        for locale in locales:
            with self.subTest(locale=locale):
                catalogue = _catalogue(locale)
                self.assertEqual(
                    set(catalogue),
                    set(english),
                    f"{locale} key set differs from {MANIFEST['default_locale']}",
                )

    def test_no_message_is_left_empty(self) -> None:
        for locale_dir in sorted(p for p in LOCALES.iterdir() if p.is_dir()):
            for key, entry in _catalogue(locale_dir.name).items():
                with self.subTest(locale=locale_dir.name, key=key):
                    self.assertTrue(str(entry.get("message", "")).strip())

    def test_every_key_the_scripts_ask_for_exists(self) -> None:
        english = set(_catalogue(MANIFEST["default_locale"]))
        used: set[str] = set()
        for name in SCRIPTS:
            used.update(_used_i18n_keys(_read(name)))
        self.assertTrue(used)
        missing = used - english
        self.assertEqual(missing, set(), f"scripts ask for undefined keys: {sorted(missing)}")

    def test_no_message_key_is_unreachable(self) -> None:
        """A key nothing ever asks for is a key that silently rots.

        Dead keys are invisible in review (the catalogue looks tidy either
        way) and they keep every translator busy. This catches them the only
        robust way: a key must be mentioned literally somewhere — the scripts
        or the manifest — so it must be *somewhere* in the shipped text.
        Keys passed as variables (``actionButton(action, id, "retry")``) are
        still literal strings, which is what makes the check work without
        evaluating the JS.
        """
        english = _catalogue(MANIFEST["default_locale"])
        haystack = _shipped_text()
        unreachable = sorted(
            key
            for key in english
            if f'"{key}"' not in haystack
            and f"'{key}'" not in haystack
            and f"__MSG_{key}__" not in haystack
        )
        self.assertEqual(
            unreachable, [], f"message keys referenced nowhere: {unreachable}"
        )

    def test_placeholders_match_the_default_catalogue(self) -> None:
        # A translation that drops a ``$1$`` renders a literal placeholder.
        english = _catalogue(MANIFEST["default_locale"])

        def placeholders(message: str) -> set[str]:
            return set(re.findall(r"\$(\w+)\$", message))

        for locale_dir in sorted(p for p in LOCALES.iterdir() if p.is_dir()):
            catalogue = _catalogue(locale_dir.name)
            for key, entry in catalogue.items():
                with self.subTest(locale=locale_dir.name, key=key):
                    self.assertEqual(
                        placeholders(str(entry.get("message", ""))),
                        placeholders(str(english[key]["message"])),
                    )


class ExtensionScriptTests(unittest.TestCase):
    def test_the_scripts_parse_as_the_es2017_they_ship_as(self) -> None:
        try:
            import esprima  # noqa: PLC0415
        except ImportError:  # pragma: no cover - optional tool
            self.skipTest("esprima is not installed")
        for name in SCRIPTS:
            with self.subTest(script=name):
                try:
                    esprima.parseScript(_read(name), {"tolerant": False})
                except Exception as exc:  # noqa: BLE001 - surface the line
                    self.fail(f"{name} does not parse: {exc}")

    def test_no_optional_chaining_that_es2017_would_reject(self) -> None:
        # Belt and braces for the parse test: also catches the constructs in
        # comments, which is where a copy-pasted snippet usually lands.
        for name in SCRIPTS:
            source = _read(name)
            with self.subTest(script=name):
                self.assertNotIn("?.", source, "optional chaining is not ES2017")
                self.assertNotIn("??", source, "nullish coalescing is not ES2017")

    def test_every_element_the_popup_looks_up_exists_in_its_html(self) -> None:
        html = _read("popup.html")
        ids = set(re.findall(r'id="([A-Za-z0-9_-]+)"', html))
        looked_up = set(re.findall(r'\$\(\s*"([A-Za-z0-9_-]+)"\s*\)', _read("popup.js")))
        # ``$`` accepts a dynamic id in one place (the capture/task lists are
        # addressed by fixed ids, so anything not found would be a typo).
        missing = looked_up - ids
        self.assertEqual(missing, set(), f"popup.js looks up missing ids: {sorted(missing)}")

    def test_the_content_script_never_injects_markup(self) -> None:
        # XSS hygiene: text must be assigned as text.
        source = _read("content.js")
        self.assertNotIn("innerHTML", source)
        self.assertNotIn("insertAdjacentHTML", source)

    def test_the_worker_only_ever_targets_loopback(self) -> None:
        """The worker's only *destination* is the app on loopback.

        Host patterns such as ``http://*/*`` are ``webRequest`` filters — they
        say which traffic to observe, they can never be fetched — so wildcard
        patterns are excluded. Anything else must name loopback.
        """
        source = _read("background.js")
        allowed_prefixes = (
            "http://127.0.0.1",
            "http://localhost",
            # TikTok's own page is quoted in the mobile-UA comment only.
            "https://www.tiktok.com",
        )
        for url in re.findall(r"https?://[^\s\"'`)]+", source):
            if "*" in url:
                continue
            with self.subTest(url=url):
                self.assertTrue(
                    url.startswith(allowed_prefixes),
                    f"worker talks to a non-loopback host: {url}",
                )


class BridgeContractTests(unittest.TestCase):
    """The halves that must agree: JS constants vs the Python bridge."""

    def test_port_span_and_protocol_version_match_the_python_bridge(self) -> None:
        source = _read("background.js")

        def number(name: str) -> int:
            match = re.search(rf"const {name}\s*=\s*(\d+)", source)
            self.assertIsNotNone(match, f"{name} missing from background.js")
            return int(match.group(1))

        self.assertEqual(number("DEFAULT_PORT"), DEFAULT_PORT)
        self.assertEqual(number("PORT_SPAN"), PORT_SPAN)
        self.assertEqual(number("PROTOCOL_VERSION"), PROTOCOL_VERSION)

    def test_the_popup_auth_header_matches_a_name_the_bridge_accepts(self) -> None:
        # The bridge accepts ``X-OL-Token`` and ``Authorization``; the
        # extension must use one of them, not an invented header name.
        source = _read("background.js")
        self.assertTrue("X-OL-Token" in source or "Authorization" in source)

    def test_every_route_the_extension_calls_is_registered(self) -> None:
        app = BridgeServer(config=config, port=0)._build_app()  # noqa: SLF001
        registered = {route.resource.canonical for route in app.router.routes()}

        source = "\n".join(_read(name) for name in SCRIPTS)
        called = set(re.findall(r"/api/v1/[a-zA-Z0-9_/{}-]*", source))
        # Trailing slashes in template literals are how the dynamic route is
        # written in JS (``/api/v1/tasks/${id}/action``).
        called = {route.rstrip("/") or route for route in called}
        registered = {route.rstrip("/") or route for route in registered}

        missing = called - registered
        self.assertEqual(
            missing, set(), f"extension calls routes the bridge does not serve: {sorted(missing)}"
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
