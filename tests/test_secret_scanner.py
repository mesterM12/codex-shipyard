"""Synthetic-only tests: never access the operator's credential sources."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('scanner', SOURCE / 'scripts/check-secrets.py')
scanner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scanner)


class ScannerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.repo = self.base / 'repo'
        self.repo.mkdir()
        self.home = self.base / 'home'
        self.home.mkdir()
        self.env = {'PATH': os.environ['PATH'], 'HOME': str(self.home),
                    'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
                    'GIT_AUTHOR_NAME': 'Test', 'GIT_AUTHOR_EMAIL': 'test@example.invalid',
                    'GIT_COMMITTER_NAME': 'Test', 'GIT_COMMITTER_EMAIL': 'test@example.invalid'}
        self.git('init', '-q')
        for name in ['scripts/check-secrets.py', 'scripts/install-hooks.py', 'scripts/hooks/pre-commit']:
            dest = self.repo / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SOURCE / name, dest)
        self.put('safe.txt', b'safe')
        self.git('add', 'safe.txt')
        self.git('commit', '-qm', 'initial')

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], env=self.env, stderr=subprocess.DEVNULL)

    def put(self, path, data):
        dest = self.repo / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)

    def run_script(self, name, *args):
        return subprocess.run([sys.executable, str(self.repo / 'scripts' / name), *args],
                              env=self.env, capture_output=True, text=True)

    def scan(self, *args):
        return self.run_script('check-secrets.py', *args)

    def test_default_and_empty_staged(self):
        self.assertEqual(self.scan().returncode, 0)
        self.assertNotEqual(self.scan('--staged').returncode, 0)
        self.assertIn('tracked tree', self.scan().stdout)

    def test_token_patterns_and_binary(self):
        tokens = [b'sk-' + b'x'*32, b'fc-' + b'x'*32, b'ghp_' + b'x'*36,
                  b'github_pat_' + b'x'*40, b'AGE-SECRET-KEY-' + b'A'*32,
                  b'-----BEGIN OPENSSH PRIVATE KEY-----',
                  b'eyJabcdefghi.abcdefghijk.abcdefghijk']
        for token in tokens:
            with self.subTest(token_type=token[:3]):
                self.put('payload.bin', b'\0\xff' + token)
                self.git('add', 'payload.bin')
                result = self.scan('--staged')
                self.assertEqual(result.returncode, 1)
                self.assertNotIn(token.decode(), result.stdout + result.stderr)

    def test_index_not_worktree_and_all(self):
        self.put('safe.txt', b'safe staged')
        self.git('add', 'safe.txt')
        self.put('safe.txt', b'sk-' + b'a'*32)
        self.assertEqual(self.scan('--staged').returncode, 0)
        self.assertEqual(self.scan('--all').returncode, 1)

    def test_deletions(self):
        self.git('rm', 'safe.txt')
        self.assertEqual(self.scan('--all').returncode, 1)  # empty tracked tree
        self.assertEqual(self.scan('--staged').returncode, 1)

    def test_history_finds_removed_secret(self):
        self.put('old', b'fc-' + b'z'*32)
        self.git('add', 'old')
        self.git('commit', '-qm', 'synthetic')
        self.git('rm', 'old')
        self.git('commit', '-qm', 'remove')
        self.assertEqual(self.scan('--all').returncode, 0)
        self.assertEqual(self.scan('--history').returncode, 1)

    def write_private(self, key='synthetic-gateway-key-value', url='https://gateway.synthetic.invalid/v1'):
        config = self.home / '.config/shipyard-ai'
        config.mkdir(parents=True, exist_ok=True)
        (config / 'api-key').write_text(key + '\n')
        (config / 'base-url').write_text(url + '\n')

    def test_local_key_and_gateway_address_are_blocked_in_all_modes_without_printing(self):
        self.write_private()
        for value in ['synthetic-gateway-key-value', 'https://gateway.synthetic.invalid/v1',
                      'gateway.synthetic.invalid']:
            with self.subTest(value=value):
                self.put('leak.txt', ('prefix ' + value + ' suffix').encode())
                self.git('add', 'leak.txt')
                result = self.scan('--staged')
                self.assertEqual(result.returncode, 1)
                self.assertIn('known private value', result.stdout)
                self.assertNotIn(value, result.stdout + result.stderr)
                self.git('commit', '-qm', 'synthetic leak')
                for mode in ['--all', '--history']:
                    result = self.scan(mode)
                    self.assertEqual(result.returncode, 1)
                    self.assertNotIn(value, result.stdout + result.stderr)
                self.git('rm', '-q', 'leak.txt')
                self.git('commit', '-qm', 'remove synthetic leak')
                self.assertEqual(self.scan('--all').returncode, 0)
                self.git('reset', '-q', '--hard', 'HEAD~2')

    def test_gateway_from_environment_is_blocked(self):
        self.env['SHIPYARD_AI_BASE_URL'] = 'https://env-gateway.synthetic.invalid/v1'
        self.put('safe.txt', b'see env-gateway.synthetic.invalid')
        self.assertEqual(self.scan('--all').returncode, 1)

    def test_credential_references_are_not_values(self):
        self.write_private()
        self.put('README.md', b'Read ~/.config/shipyard-ai/api-key; SHIPYARD_AI_API_KEY is a variable name')
        self.assertEqual(self.scan('--all').returncode, 0)

    def test_empty_hook_mode_and_public_metadata(self):
        self.assertEqual(self.scan('--staged', '--allow-empty').returncode, 0)
        self.assertEqual(scanner.reasons('id_ed25519.pub', b'public-key', set()), [])

    def test_sensitive_names_and_age(self):
        for path in ['api-key', 'base-url', '.env', 'auth.json', 'id_ed25519_shipyard', 'x.agekey', 'node_modules/x']:  # gitleaks:allow (file names)
            self.assertTrue(scanner.reasons(path, b'ordinary', set()))
        # No encrypted archives either, even valid ciphertext.
        self.assertTrue(scanner.reasons('bundle.age', b'not encrypted', set()))
        self.assertTrue(scanner.reasons('bundle.age', b'age-encryption.org/v1\nopaque', set()))

    def test_symlink_not_followed(self):
        external = self.home / 'external'
        external.write_bytes(b'sk-' + b'x'*32)
        (self.repo / 'link').symlink_to(external)
        self.git('add', 'link')
        self.assertEqual(self.scan('--all').returncode, 0)

    def test_hooks_opt_in_idempotent_preserves_existing(self):
        target = self.repo / '.git/hooks/pre-commit'
        self.assertEqual(self.run_script('install-hooks.py').returncode, 0)
        self.assertFalse(target.exists())
        self.assertEqual(self.run_script('install-hooks.py', '--install').returncode, 0)
        self.assertTrue(target.stat().st_mode & 0o100)
        self.assertEqual(self.run_script('install-hooks.py', '--install').returncode, 0)
        target.write_text('custom hook')
        self.assertEqual(self.run_script('install-hooks.py', '--install').returncode, 1)
        self.assertEqual(target.read_text(), 'custom hook')

    def test_hook_accepts_deletion_only_commit(self):
        self.put('gone.txt', b'safe')
        self.git('add', 'gone.txt')
        self.git('commit', '-m', 'safe fixture')
        self.assertEqual(self.run_script('install-hooks.py', '--install').returncode, 0)
        self.git('rm', 'gone.txt')
        self.git('commit', '-m', 'delete safe fixture')

    def test_hooks_custom_path_refused(self):
        self.git('config', 'core.hooksPath', 'custom')
        self.assertEqual(self.run_script('install-hooks.py', '--install').returncode, 1)
        self.assertFalse((self.repo / 'custom').exists())


if __name__ == '__main__':
    unittest.main()
