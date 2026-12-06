import os
from pathlib import Path
import subprocess
import sys
import shutil
import tempfile
import tomllib
import unittest

from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/install.py'
SYNTHETIC_GATEWAY = 'https://gateway.invalid/v1'


class InstallTests(unittest.TestCase):
    def setUp(self):
        # Installer subprocesses inherit this synthetic gateway; no real address is used.
        patcher = mock.patch.dict(os.environ, {'SHIPYARD_AI_BASE_URL': SYNTHETIC_GATEWAY})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_fresh_install_needs_a_gateway_url_and_writes_nothing_without_one(self):
        with tempfile.TemporaryDirectory() as d:
            env = {k: v for k, v in os.environ.items() if k != 'SHIPYARD_AI_BASE_URL'}
            result = subprocess.run([sys.executable, str(SCRIPT), '--home', d], env=env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(list(Path(d).iterdir()), [])

    def test_base_url_option_saves_url_and_sets_provider(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            env = {k: v for k, v in os.environ.items() if k != 'SHIPYARD_AI_BASE_URL'}
            subprocess.run([sys.executable, str(SCRIPT), '--home', d, '--base-url', 'https://first.invalid/v1/'],
                           env=env, check=True, capture_output=True)
            self.assertEqual((p/'.config/shipyard-ai/base-url').read_text(), 'https://first.invalid/v1\n')
            self.assertEqual((p/'.config/shipyard-ai/base-url').stat().st_mode & 0o777, 0o600)
            config = p/'.codex/config.toml'
            self.assertEqual(tomllib.loads(config.read_text())['model_providers']['shipyard']['base_url'],
                             'https://first.invalid/v1')
            # Without --base-url, a reinstall reads the saved file and keeps the provider's URL.
            subprocess.run([sys.executable, str(SCRIPT), '--home', d], env=env, check=True, capture_output=True)
            self.assertEqual(tomllib.loads(config.read_text())['model_providers']['shipyard']['base_url'],
                             'https://first.invalid/v1')
            # An explicit --base-url replaces it, preserving the other provider settings.
            subprocess.run([sys.executable, str(SCRIPT), '--home', d, '--base-url', 'https://second.invalid/v1'],
                           env=env, check=True, capture_output=True)
            provider = tomllib.loads(config.read_text())['model_providers']['shipyard']
            self.assertEqual(provider['base_url'], 'https://second.invalid/v1')
            self.assertIn('auth', provider)
            self.assertIs(provider['supports_websockets'], True)
            self.assertEqual((p/'.config/shipyard-ai/base-url').read_text(), 'https://second.invalid/v1\n')

    def test_unsafe_base_url_is_refused_without_writes(self):
        for url in ['http://gateway.invalid/v1', 'gateway.invalid', 'https://gateway.invalid/v1?token=x']:
            with self.subTest(url=url), tempfile.TemporaryDirectory() as d:
                result = subprocess.run([sys.executable, str(SCRIPT), '--home', d, '--base-url', url], capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(list(Path(d).iterdir()), [])

    def test_fresh_repeat_and_shell(self):
        with tempfile.TemporaryDirectory() as d:
            args = [sys.executable, str(SCRIPT), '--home', d, '--shell', 'bash', '--shell', 'zsh']
            subprocess.run(args, check=True, capture_output=True)
            p = Path(d)
            before = (p/'.bashrc').read_bytes()
            subprocess.run(args, check=True, capture_output=True)
            self.assertEqual(before, (p/'.bashrc').read_bytes())
            self.assertEqual((p/'.local/bin/codex-shipyard').stat().st_mode & 0o777, 0o755)
            provider = tomllib.loads((p/'.codex/config.toml').read_text())['model_providers']['shipyard']
            self.assertIs(provider['supports_websockets'], True)
            self.assertFalse((p/'.codex/shipyard.config.toml').exists())

    def test_shipyard_transport_default_preserves_explicit_choices_and_auth(self):
        for main, overlay in [(None, False), (True, None)]:
            with self.subTest(main=main, overlay=overlay), tempfile.TemporaryDirectory() as d:
                root = Path(d) / '.codex'
                root.mkdir()
                expected = {}
                for filename, setting in [('config.toml', main), ('shipyard.config.toml', overlay)]:
                    path = root / filename
                    choice = '' if setting is None else f'"supports_websockets" = {str(setting).lower()} # keep\n'
                    text = ('model_provider = "shipyard"\n'
                            '[model_providers.shipyard]\nname = "Custom gateway"\n'
                            'base_url = "https://example.invalid/v1"\nwire_api = "responses"\n'
                            + choice + '[model_providers.shipyard.auth]\ncommand = "/custom/token-helper"\n'
                            'args = ["shipyard"]\ntimeout_ms = 1234\nrefresh_interval_ms = 54321\n'
                            '[model_providers.other]\nwire_api = "responses"\n'
                            '[shell_environment_policy.filters]\nSHIPYARD_AI_API_KEY = "exclude"\n')
                    path.write_text(text)
                    expected[path] = tomllib.loads(text)
                    expected[path]['model_providers']['shipyard'].setdefault('supports_websockets', True)
                args = [sys.executable, str(SCRIPT), '--home', d]
                subprocess.run(args, check=True, capture_output=True)
                installed = {p: p.read_bytes() for p in expected}
                for p in expected:
                    self.assertEqual(tomllib.loads(installed[p].decode()), expected[p])
                subprocess.run(args, check=True, capture_output=True)
                self.assertEqual({p: p.read_bytes() for p in expected}, installed)

    def test_symlink_refused_and_alias_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            rc = p/'.bashrc'
            rc.write_text('alias codex="custom"\n')
            args = [sys.executable, str(SCRIPT), '--home', d, '--shell', 'bash']
            subprocess.run(args, check=True, capture_output=True)
            self.assertEqual(rc.read_text(), 'alias codex="custom"\n')
            rc.unlink(); rc.symlink_to('missing')
            self.assertNotEqual(subprocess.run(args, capture_output=True).returncode, 0)
    def test_wrapper_force_backup(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'.local/bin/codex-shipyard';p.parent.mkdir(parents=True);p.write_text('old')
            args=[sys.executable,str(SCRIPT),'--home',d]
            self.assertNotEqual(subprocess.run(args,capture_output=True).returncode,0)
            subprocess.run(args+['--force'],check=True,capture_output=True)
            self.assertEqual(p.with_name('codex-shipyard.pre-install').read_text(),'old')

    def test_alias_spellings_and_inline_routing_are_preserved(self):
        definitions = [
            "alias -- codex='echo custom-codex'\n",
            "alias 'codex'='echo custom-codex'\n",
            'alias -- "codex"="echo custom-codex"\n',
            "true; alias -- codex='echo custom-codex'\n",
            "true; function codex { echo custom-codex; }\n",
            "true; codex() { echo custom-codex; }\n",
        ]
        for shell, filename in [('bash', '.bashrc'), ('zsh', '.zshrc')]:
            for definition in definitions:
                with self.subTest(shell=shell, definition=definition), tempfile.TemporaryDirectory() as d:
                    rc = Path(d) / filename
                    rc.write_text(definition)
                    subprocess.run([sys.executable, str(SCRIPT), '--home', d, '--shell', shell],
                                   check=True, capture_output=True)
                    self.assertEqual(rc.read_text(), definition)

    @unittest.skipUnless(shutil.which('zsh'), 'zsh is not installed')
    def test_preserved_alias_can_be_sourced_and_called_in_zsh(self):
        with tempfile.TemporaryDirectory() as d:
            rc = Path(d) / '.zshrc'
            rc.write_text("true; alias -- 'codex'='echo custom-codex'\n")
            subprocess.run([sys.executable, str(SCRIPT), '--home', d, '--shell', 'zsh'],
                           check=True, capture_output=True)
            # -f skips the user's rc files; eval parses the alias call after sourcing.
            result = subprocess.run(['zsh', '-f', '-c', 'source "$1"; eval codex', 'test', str(rc)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, 'custom-codex\n')
            self.assertEqual(result.stderr, '')

    def test_alias_conflicting_with_managed_block_is_refused_without_writes(self):
        with tempfile.TemporaryDirectory() as d:
            rc = Path(d) / '.zshrc'
            original = ("alias -- codex='echo custom-codex'\n"
                        '# >>> codex-shipyard >>>\ncodex() { :; }\n# <<< codex-shipyard <<<\n')
            rc.write_text(original)
            result = subprocess.run([sys.executable, str(SCRIPT), '--home', d, '--shell', 'zsh'],
                                    capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(rc.read_text(), original)
            self.assertFalse((Path(d) / '.local/bin/codex-shipyard').exists())

if __name__ == '__main__': unittest.main()
