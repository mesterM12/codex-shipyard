"""Offline launcher tests: no real API key, network, mise or exec is used."""

from concurrent.futures import ThreadPoolExecutor
import contextlib
import http.client
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest import mock
import urllib.error


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/codex-shipyard"
loader = importlib.machinery.SourceFileLoader("shipyard_launcher", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
launcher = importlib.util.module_from_spec(spec)
loader.exec_module(launcher)


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        key_path = self.home / ".config/shipyard-ai/api-key"
        key_path.parent.mkdir(parents=True)
        key_path.write_text("  test-key-not-a-real-secret\n", encoding="utf-8")
        self.base_url_path = self.home / ".config/shipyard-ai/base-url"
        self.base_url_path.write_text("https://gateway.invalid/v1/\n", encoding="utf-8")
        self.models_url = "https://gateway.invalid/v1/models"
        self.cache = self.home / ".cache/shipyard-ai/codex-models.json"
        self.gateway = {"data": [{"id": "gpt-native"}]}
        self.model = {
            "slug": "gpt-native", "visibility": "list", "display_name": "Native",
            "context_window": 123456, "supported_reasoning_levels": ["high"],
        }
        self.catalog = {"models": [self.model], "catalog_version": 3}
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(launcher.Path, "home", return_value=self.home).start()
        mock.patch.dict(os.environ).start()
        os.environ.pop("SHIPYARD_AI_API_KEY", None)
        os.environ.pop(launcher.BASE_URL_ENV, None)
        self.opener = mock.Mock()
        mock.patch.object(
            launcher.urllib.request, "build_opener", return_value=self.opener
        ).start()
        self.opener.open.side_effect = [
            io.BytesIO(json.dumps(self.gateway).encode()),
            io.BytesIO(json.dumps(self.catalog).encode()),
        ]
        self.version = mock.patch.object(
            launcher.subprocess, "check_output", return_value="codex-cli 0.115.0\n"
        ).start()
        self.execv = mock.patch.object(launcher.os, "execv").start()

    def call_main(self, argv=None):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            result = launcher.main([] if argv is None else argv)
        return result, stderr.getvalue()

    def assert_setup_failure(self):
        result, error = self.call_main()
        self.assertEqual(result, 1)
        self.assertEqual(error, launcher.ERROR_MESSAGE + "\n")
        self.assertNotIn("test-key", error)
        self.execv.assert_not_called()
        self.assertNotIn("SHIPYARD_AI_API_KEY", os.environ)

    def test_import_has_no_side_effects(self):
        with mock.patch.object(launcher.Path, "home") as home:
            loader.exec_module(launcher)
        home.assert_not_called()
        self.opener.open.assert_not_called()
        self.version.assert_not_called()
        self.execv.assert_not_called()

    def test_success_preserves_native_catalog_and_forwards_all_args(self):
        argv = ["exec", "--model", "gpt-native", "space and ; shell $syntax", "", "--"]
        result, error = self.call_main(argv)
        self.assertEqual((result, error), (0, ""))
        self.assertEqual(json.loads(self.cache.read_text()), self.catalog)
        self.assertEqual(stat.S_IMODE(self.cache.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.cache.parent.stat().st_mode), 0o700)
        mise = str(self.home / ".local/bin/mise")
        self.version.assert_called_once_with(
            [mise, "exec", "--", "codex", "--version"],
            text=True, stderr=subprocess.DEVNULL, timeout=launcher.VERSION_TIMEOUT,
        )
        self.execv.assert_called_once_with(mise, [mise, "exec", "--", "codex", *argv])
        self.assertNotIn("SHIPYARD_AI_API_KEY", os.environ)
        first, second = self.opener.open.call_args_list
        self.assertEqual(first.args[0].full_url, self.models_url)
        self.assertEqual(first.args[0].get_header("Authorization"),
                         "Bearer test-key-not-a-real-secret")
        self.assertEqual(first.kwargs, {"timeout": 10})
        self.assertEqual(second.args[0].full_url,
                         launcher.CATALOG_URL.format(version="0.115.0"))
        self.assertIsNone(second.args[0].get_header("Authorization"))
        self.assertEqual(second.kwargs, {"timeout": 15})

    def test_legacy_ambient_key_is_not_forwarded(self):
        os.environ["SHIPYARD_AI_API_KEY"] = "stale-key"
        def version_without_credential(*args, **kwargs):
            self.assertNotIn("SHIPYARD_AI_API_KEY", os.environ)
            return "codex-cli 0.115.0\n"
        self.version.side_effect = version_without_credential
        self.assertEqual(self.call_main(), (0, ""))
        self.assertNotIn("SHIPYARD_AI_API_KEY", os.environ)

    def test_none_argv_uses_sys_argv(self):
        with mock.patch.object(launcher.sys, "argv", [str(SCRIPT), "--help"]):
            self.assertEqual(launcher.main(), 0)
        self.assertEqual(self.execv.call_args.args[1][-1], "--help")

    def test_exact_slug_and_visibility_filter(self):
        gateway = {"data": [{"id": "gpt-native"}, {"id": "hidden"}, {}, None,
                            {"id": ["bad"]}, {"id": 42}]}
        models = [self.model, {"slug": "gpt-native-extra", "visibility": "list"},
                  {"slug": "prefix/gpt-native", "visibility": "list"},
                  {"slug": "hidden", "visibility": "hide"},
                  {"slug": "hidden", "visibility": "List"},
                  {"slug": "hidden"}, {"slug": ["bad"], "visibility": "list"}, None]
        filtered = launcher._filter_catalog({"models": models, "other": {"a": 1}},
                                            launcher._gateway_ids(gateway))
        self.assertEqual(filtered, {"models": [self.model], "other": {"a": 1}})

    def test_exact_prerelease_version_is_not_truncated(self):
        self.version.return_value = "codex-cli 0.115.0-alpha.7\n"
        self.assertEqual(self.call_main(), (0, ""))
        self.assertIn("/rust-v0.115.0-alpha.7/", self.opener.open.call_args.args[0].full_url)

    def test_bad_or_ambiguous_version_fails_closed(self):
        for output in ["unknown", "something 0.115.0", "codex-cli 0.115.0 malicious",
                       "codex-cli 0.115.0/../../main", "codex-cli 0.115.0\nother"]:
            with self.subTest(output=output):
                self.version.return_value = output
                self.opener.open.side_effect = [io.BytesIO(json.dumps(self.gateway).encode())]
                self.assert_setup_failure()
                self.assertFalse(self.cache.exists())

    def test_missing_empty_or_invalid_key_fails_before_network(self):
        key_path = self.home / ".config/shipyard-ai/api-key"
        for value in [" \n", "secret part", "secret\nother", "secret\x00", "secreté"]:
            key_path.write_text(value)
            self.assert_setup_failure()
        key_path.unlink()
        self.assert_setup_failure()
        self.opener.open.assert_not_called()
        self.version.assert_not_called()

    def test_missing_or_unsafe_gateway_url_fails_before_network(self):
        for value in [None, "", "gateway.invalid/v1", "http://gateway.invalid/v1",
                      "ftp://gateway.invalid/v1", "https:///v1", "https://gateway.invalid/v1?x=1",
                      "https://user@gateway.invalid/v1"]:
            with self.subTest(value=value):
                if value is None:
                    self.base_url_path.unlink(missing_ok=True)
                else:
                    self.base_url_path.write_text(value)
                self.assert_setup_failure()
        self.opener.open.assert_not_called()
        self.version.assert_not_called()

    def test_environment_gateway_url_overrides_file_and_loopback_http_is_allowed(self):
        for value, expected in [("https://env.invalid/api/v1", "https://env.invalid/api/v1/models"),
                                ("http://127.0.0.1:8317/v1/", "http://127.0.0.1:8317/v1/models")]:
            with self.subTest(value=value):
                os.environ[launcher.BASE_URL_ENV] = value
                self.opener.open.side_effect = [
                    io.BytesIO(json.dumps(self.gateway).encode()),
                    io.BytesIO(json.dumps(self.catalog).encode()),
                ]
                self.assertEqual(self.call_main(), (0, ""))
                self.assertEqual(self.opener.open.call_args_list[-2].args[0].full_url, expected)

    def test_remote_and_process_errors_do_not_leak_details(self):
        errors = [
            urllib.error.HTTPError(self.models_url, 401, "test-key body", {}, None),
            urllib.error.URLError("test-key upstream body"),
            TimeoutError("test-key timeout"),
            json.JSONDecodeError("test-key body", "test-key", 0),
            http.client.IncompleteRead(b"test-key remote body"),
            http.client.BadStatusLine("test-key remote body"),
        ]
        for error in errors:
            with self.subTest(error=type(error).__name__):
                self.opener.open.side_effect = error
                self.assert_setup_failure()
        self.opener.open.side_effect = lambda *a, **k: io.BytesIO(json.dumps(self.gateway).encode())
        for error in [subprocess.CalledProcessError(1, "test-key", output="test-key"),
                      subprocess.TimeoutExpired("test-key", 10, output="test-key"),
                      FileNotFoundError("test-key")]:
            with self.subTest(error=type(error).__name__):
                self.version.side_effect = error
                self.assert_setup_failure()

    def test_malformed_remote_shapes_and_no_matches_fail_without_cache(self):
        payloads = [([], self.catalog), ({"data": {}}, self.catalog),
                    (self.gateway, []), (self.gateway, {"models": {}}),
                    (self.gateway, {"models": []}),
                    (self.gateway, {"models": [{"slug": "unavailable", "visibility": "list"}]})]
        for gateway, catalog in payloads:
            with self.subTest(gateway=gateway, catalog=catalog):
                self.opener.open.side_effect = [
                    io.BytesIO(json.dumps(gateway).encode()),
                    io.BytesIO(json.dumps(catalog).encode()),
                ]
                self.assert_setup_failure()
                self.assertFalse(self.cache.exists())

    def test_redirects_are_not_followed(self):
        handler = launcher._NoRedirects()
        self.assertIsNone(handler.redirect_request(None, None, 302, "", {}, "https://elsewhere/"))
        self.call_main()
        handler_used = launcher.urllib.request.build_opener.call_args.args[0]
        self.assertIsInstance(handler_used, launcher._NoRedirects)

    def test_exec_failure_is_generic(self):
        self.execv.side_effect = OSError("test-key exec detail")
        result, error = self.call_main()
        self.assertEqual(result, 1)
        self.assertEqual(error, launcher.ERROR_MESSAGE + "\n")

    def test_destination_and_old_fixed_temp_symlinks_cannot_clobber_target(self):
        self.cache.parent.mkdir(parents=True)
        victim = self.home / "victim"
        victim.write_text("do not overwrite")
        self.cache.symlink_to(victim)
        fixed_temp = self.cache.with_suffix(".json.tmp")
        fixed_temp.symlink_to(victim)
        launcher._write_cache(self.home, self.catalog)
        self.assertEqual(victim.read_text(), "do not overwrite")
        self.assertFalse(self.cache.is_symlink())
        self.assertTrue(fixed_temp.is_symlink())
        self.assertEqual(json.loads(self.cache.read_text()), self.catalog)

    def test_symlink_cache_directory_is_rejected(self):
        outside = self.home / "outside"
        outside.mkdir()
        self.cache.parent.parent.mkdir()
        self.cache.parent.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            launcher._write_cache(self.home, self.catalog)
        self.assertEqual(list(outside.iterdir()), [])

    def test_cache_permissions_are_tightened(self):
        self.cache.parent.mkdir(parents=True, mode=0o755)
        self.cache.write_text("old")
        self.cache.chmod(0o666)
        launcher._write_cache(self.home, self.catalog)
        self.assertEqual(stat.S_IMODE(self.cache.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.cache.stat().st_mode), 0o600)

    def test_unique_temp_collision_does_not_follow_symlink(self):
        self.cache.parent.mkdir(parents=True)
        victim = self.home / "victim"
        victim.write_text("safe")
        collision = self.cache.parent / ".codex-models-collision.tmp"
        collision.symlink_to(victim)
        with mock.patch.object(launcher.secrets, "token_hex", side_effect=["collision", "unique"]):
            launcher._write_cache(self.home, self.catalog)
        self.assertEqual(victim.read_text(), "safe")
        self.assertTrue(collision.is_symlink())
        self.assertFalse((self.cache.parent / ".codex-models-unique.tmp").exists())

    def test_failed_write_keeps_old_cache_and_cleans_temporary(self):
        self.cache.parent.mkdir(parents=True)
        self.cache.write_text("old complete cache")
        with mock.patch.object(launcher.os, "replace", side_effect=OSError("replace failed")):
            with self.assertRaises(OSError):
                launcher._write_cache(self.home, self.catalog)
        self.assertEqual(self.cache.read_text(), "old complete cache")
        self.assertEqual(list(self.cache.parent.iterdir()), [self.cache])
        with mock.patch.object(launcher.json, "dump", side_effect=ValueError("serialize failed")):
            with self.assertRaises(ValueError):
                launcher._write_cache(self.home, self.catalog)
        self.assertEqual(self.cache.read_text(), "old complete cache")
        self.assertEqual(list(self.cache.parent.iterdir()), [self.cache])

    def test_concurrent_writes_are_complete_and_leave_no_temps(self):
        catalogs = [{"models": [self.model], "generation": n} for n in range(20)]
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(lambda catalog: launcher._write_cache(self.home, catalog), catalogs))
        self.assertIn(json.loads(self.cache.read_text()), catalogs)
        self.assertEqual(list(self.cache.parent.iterdir()), [self.cache])

    def test_launcher_has_executable_shebang(self):
        self.assertEqual(SCRIPT.read_text().splitlines()[0], "#!/usr/bin/env python3")
        self.assertTrue(os.access(SCRIPT, os.X_OK))


if __name__ == "__main__":
    unittest.main()
