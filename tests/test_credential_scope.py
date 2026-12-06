"""Synthetic credential/auth configuration tests; no live account or requests."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('shipyard_installer', ROOT / 'scripts/install.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)
GATEWAY = 'https://gateway.invalid/v1'


class CredentialScopeTests(unittest.TestCase):
    def setUp(self):
        # Installer subprocesses inherit this synthetic gateway; no real address is used.
        patcher = mock.patch.dict(os.environ, {'SHIPYARD_AI_BASE_URL': GATEWAY})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_creating_provider_without_gateway_url_is_refused(self):
        with self.assertRaises(ValueError):
            installer.configure_auth('model = "x"\n', Path('/fixture'))

    def test_auth_migration_preserves_settings_and_is_idempotent(self):
        home = Path('/synthetic home')
        original = '''model_provider = "shipyard"
model = "my-model"
[model_providers.shipyard]
name = "Shipyard"
base_url = "https://example.invalid/v1"
wire_api = "responses"
env_key = "SHIPYARD_AI_API_KEY"
[unrelated]
keep = true
'''
        updated = installer.configure_auth(original, home)
        data = tomllib.loads(updated)
        provider = data['model_providers']['shipyard']
        self.assertNotIn('env_key', provider)
        self.assertEqual(provider['base_url'], 'https://example.invalid/v1')
        self.assertEqual(provider['auth']['command'], '/synthetic home/.local/bin/shipyard-ai-key')
        self.assertEqual(data['shell_environment_policy']['filters']['SHIPYARD_AI_API_KEY'], 'exclude')
        self.assertEqual(data['model'], 'my-model')
        self.assertEqual(data['unrelated'], {'keep': True})
        self.assertEqual(installer.configure_auth(updated, home), updated)

    def test_existing_environment_rules_are_preserved(self):
        for policy in ['exclude = ["OTHER"]', 'include_only = ["PATH", "HOME"]', 'exclude = [\n "OTHER",\n]',
                       'exclude = ["OTHER_SHIPYARD_AI_API_KEY"]', 'exclude = ["OTHER", # SHIPYARD_AI_API_KEY needs protection\n]']:
            with self.subTest(policy=policy):
                original = '[shell_environment_policy]\n' + policy + '\n'
                updated = installer.configure_auth(original, Path('/home/fixture'), GATEWAY)
                data = tomllib.loads(updated)['shell_environment_policy']
                self.assertNotIn('filters', data)
                self.assertIn('SHIPYARD_AI_API_KEY', data['exclude'])
                self.assertEqual(installer.configure_auth(updated, Path('/home/fixture')), updated)

    def test_unsupported_toml_provider_layout_is_refused_before_install_writes(self):
        layouts = [
            '[model_providers."shipyard"]\nname="fixture"\nenv_key="SHIPYARD_AI_API_KEY"\n',
            '[model_providers]\nshipyard={name="fixture",env_key="SHIPYARD_AI_API_KEY"}\n',
        ]
        for original in layouts:
            with self.subTest(original=original), tempfile.TemporaryDirectory() as home:
                root = Path(home)
                config = root / '.codex/config.toml'
                config.parent.mkdir()
                config.write_text(original)
                result = subprocess.run([sys.executable, str(ROOT / 'scripts/install.py'), '--home', home], capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(config.read_text(), original)
                self.assertFalse((root / '.local/bin').exists())

    def test_commented_policy_header_and_indented_key_migrate_validly(self):
        original = '[model_providers.shipyard]\n  env_key = "SHIPYARD_AI_API_KEY"\n[shell_environment_policy] # keep comment\nexclude = ["OTHER"]\n'
        data = tomllib.loads(installer.configure_auth(original, Path('/fixture'), GATEWAY))
        self.assertNotIn('env_key', data['model_providers']['shipyard'])
        self.assertEqual(data['shell_environment_policy']['exclude'], ['OTHER', 'SHIPYARD_AI_API_KEY'])
        self.assertNotIn('filters', data['shell_environment_policy'])

    def test_auth_update_preserves_following_array_tables_and_indented_tables(self):
        for indent in ['', '  ']:
            with self.subTest(indent=indent):
                original = ('[model_providers.shipyard]\nname="fixture"\n'
                    '[model_providers.shipyard.auth]\ncommand="old-helper"\n'
                    + indent + '[[skills.config]]\npath="/synthetic/skill"\nenabled=false\n'
                    + indent + '[unrelated]\nkeep="yes"\n')
                data = tomllib.loads(installer.configure_auth(original, Path('/fixture')))
                self.assertEqual(data['skills'], {'config': [{'path': '/synthetic/skill', 'enabled': False}]})
                self.assertEqual(data['unrelated'], {'keep': 'yes'})

    def test_helper_reads_file_even_with_stale_environment(self):
        with tempfile.TemporaryDirectory() as home:
            key = Path(home) / '.config/shipyard-ai/api-key'
            key.parent.mkdir(parents=True)
            key.write_text('!literal$credential\n')
            result = subprocess.run([sys.executable, str(ROOT / 'scripts/shipyard-ai-key')],
                env={**os.environ, 'HOME': home, 'SHIPYARD_AI_API_KEY': 'stale'}, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout, '!literal$credential')
            self.assertEqual(result.stderr, '')

    def test_helper_rejects_invalid_credentials_without_echoing_them(self):
        with tempfile.TemporaryDirectory() as home:
            key = Path(home) / '.config/shipyard-ai/api-key'
            key.parent.mkdir(parents=True)
            for value in [None, '', 'secret part', 'secret\nother', 'secret\x00', 'secreté']:
                with self.subTest(value=value):
                    if value is not None: key.write_text(value)
                    result = subprocess.run([sys.executable, str(ROOT / 'scripts/shipyard-ai-key')],
                        env={**os.environ, 'HOME': home}, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stdout, '')
                    self.assertNotIn('secret', result.stderr)

    def test_legacy_zshenv_migration_preserves_unmanaged_content(self):
        original = 'export KEEP=1\n' + installer.BEGIN + '\nexport SHIPYARD_AI_API_KEY=synthetic\n' + installer.END + '\n# user comment\n'
        self.assertEqual(installer.migrate_zshenv(original), 'export KEEP=1\n# user comment\n')

    def test_custom_zshenv_alias_does_not_conflict_with_new_zshrc(self):
        with tempfile.TemporaryDirectory() as home:
            root = Path(home)
            original = "alias -- codex='echo custom-codex'\n"
            (root / '.zshenv').write_text(original)
            subprocess.run([sys.executable, str(ROOT / 'scripts/install.py'), '--home', home, '--shell', 'zsh'], check=True, capture_output=True)
            self.assertEqual((root / '.zshenv').read_text(), original)
            self.assertFalse((root / '.zshrc').exists())

    def test_install_migrates_auth_and_zsh_without_global_key_export(self):
        with tempfile.TemporaryDirectory() as home:
            root = Path(home)
            rc = root / '.zshenv'
            rc.write_text(installer.BEGIN + '\nexport SHIPYARD_AI_API_KEY=synthetic\n' + installer.END + '\n')
            for _ in range(2):
                subprocess.run([sys.executable, str(ROOT / 'scripts/install.py'), '--home', home, '--shell', 'zsh'], check=True, capture_output=True)
            self.assertEqual(rc.read_text(), '')
            self.assertNotIn('SHIPYARD_AI_API_KEY', (root / '.zshrc').read_text())
            self.assertIn('codex()', (root / '.zshrc').read_text())
            self.assertEqual((root / '.local/bin/shipyard-ai-key').stat().st_mode & 0o777, 0o755)
            data = tomllib.loads((root / '.codex/config.toml').read_text())
            self.assertIn('auth', data['model_providers']['shipyard'])


if __name__ == '__main__':
    unittest.main()
