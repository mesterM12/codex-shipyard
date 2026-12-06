#!/usr/bin/env python3
"""Offline Git secret guard. Never displays matching bytes or source credentials."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit

PATTERNS = [
    rb'AGE-SECRET-KEY-[A-Z0-9]+',
    rb'-----BEGIN (?:OPENSSH |RSA |EC |DSA |ENCRYPTED )?PRIVATE KEY-----',
    rb'gh[pousr]_[A-Za-z0-9]{30,}', rb'github_pat_[A-Za-z0-9_]{30,}',
    rb'\bsk-[A-Za-z0-9_-]{16,}', rb'\bfc-[A-Za-z0-9_-]{16,}',
    rb'\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}',
]
# Local values that must never be committed: the gateway client key, and the private
# gateway address (this repository is public; the address lives only in the base-url file).
KEY_FILE = '.config/shipyard-ai/api-key'
BASE_URL_FILE = '.config/shipyard-ai/base-url'


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], stderr=subprocess.DEVNULL)


def known_values(home):
    """Read local private values only in memory; missing sources are ignored."""
    values = set()

    def add(value):
        if isinstance(value, str):
            value = value.encode()
        if len(value) >= 8:
            values.add(value)

    key = home / KEY_FILE
    if key.is_file():
        add(key.read_bytes().strip())
    base_url = home / BASE_URL_FILE
    if base_url.is_file():
        url = base_url.read_text(errors='replace').strip()
        add(url)
        add(urlsplit(url).hostname or '')
    for name, value in os.environ.items():
        if re.search(r'(API_KEY|TOKEN|SECRET|PASSWORD)$', name) and len(value) >= 12:
            add(value)
        elif name == 'SHIPYARD_AI_BASE_URL':
            add(value.strip())
            add(urlsplit(value.strip()).hostname or '')
    return values


def reasons(path, data, values):
    found = []
    if any(value in data for value in values):
        found.append('known private value')
    pattern_data = data
    if path == 'tests/test_secret_scanner.py':
        # Exactly these public synthetic fixtures test detection; other tokens still fail.
        pattern_data = pattern_data.replace(b'-----BEGIN ' + b'OPENSSH PRIVATE KEY-----', b'')
        pattern_data = pattern_data.replace(b'eyJabcdefghi.' + b'abcdefghijk.abcdefghijk', b'')
    if any(re.search(pattern, pattern_data) for pattern in PATTERNS):
        found.append('private-key/token pattern')
    parts = Path(path).parts
    name = Path(path).name
    if any(part in {'node_modules', '.git'} for part in parts):
        found.append('excluded directory')
    if (name in {'.env', 'config.private.json', 'auth.json', 'api-key', 'base-url'}
            or (name.startswith('id_ed25519') and not name.endswith('.pub')) or name.endswith('.agekey')):
        found.append('plaintext private file')
    if name.endswith('.age'):
        # Encrypted credentials stay out of this public repository too.
        found.append('encrypted credential archive')
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--all', action='store_true', help='scan tracked working-tree files')
    mode.add_argument('--staged', action='store_true', help='scan index changes (empty is an error)')
    mode.add_argument('--history', action='store_true', help='scan reachable Git blobs across all refs')
    parser.add_argument('--allow-empty', action='store_true', help='hook mode: allow no staged content to scan')
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    try:
        values = known_values(Path.home())
        staged = git(root, 'diff', '--cached', '--name-only', '--diff-filter=ACMRT', '-z').split(b'\0')
        staged = [p for p in staged if p]
        if args.staged and not staged:
            if args.allow_empty:
                print('No staged content to scan (deletions/message-only commit allowed)')
                return 0
            print('BLOCKED: no staged non-deleted files; use --all for the tracked tree')
            return 1
        items = []
        label = 'tracked tree'
        if args.history:
            label = 'reachable history'
            for line in git(root, 'rev-list', '--objects', '--all').splitlines():
                oid, _, path = line.partition(b' ')
                if git(root, 'cat-file', '-t', oid.decode()).strip() == b'blob':
                    items.append((os.fsdecode(path), git(root, 'cat-file', 'blob', oid.decode())))
        elif args.staged or (staged and not args.all):
            label = 'staged index'
            items = [(os.fsdecode(p), git(root, 'show', ':' + os.fsdecode(p))) for p in staged]
        else:
            for raw in git(root, 'ls-files', '-z').split(b'\0'):
                if not raw:
                    continue
                path = root / os.fsdecode(raw)
                # Do not follow tracked symlinks into private or external files.
                if path.is_symlink():
                    data = os.fsencode(os.readlink(path))
                elif path.is_file():
                    data = path.read_bytes()
                elif not path.exists():
                    continue  # working-tree deletion
                else:
                    continue  # submodule directory
                items.append((os.fsdecode(raw), data))
        problems = 0
        for number, (path, data) in enumerate(items, 1):
            for reason in reasons(path, data, values):
                # Paths can themselves contain credentials. Do not print them.
                print('BLOCKED: scanned item %d: %s' % (number, reason))
                problems += 1
        if not items:
            print('BLOCKED: no files to scan')
            return 1
        print('%s %s secret check: %d files; no secret values printed' %
              ('Failed' if problems else 'Passed', label, len(items)))
        return int(bool(problems))
    except (OSError, ValueError, subprocess.CalledProcessError):
        print('BLOCKED: scanner could not safely complete (details suppressed)', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
