#!/usr/bin/env python3
"""Explicitly opt in to the repository pre-commit guard, without replacing hooks."""
import argparse
from pathlib import Path
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--install', action='store_true', help='opt in to installing the hook')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if not args.install:
        print('No changes made. Pass --install to opt in.')
        return 0
    configured = subprocess.run(['git', '-C', str(root), 'config', '--get', 'core.hooksPath'], capture_output=True)
    if configured.returncode == 0:
        print('Refusing to change an existing core.hooksPath.')
        return 1
    hooks = Path(subprocess.check_output(['git', '-C', str(root), 'rev-parse', '--git-path', 'hooks'], text=True).strip())
    if not hooks.is_absolute():
        hooks = root / hooks
    target = hooks / 'pre-commit'
    source = root / 'scripts/hooks/pre-commit'
    if target.exists() or target.is_symlink():
        if not target.is_symlink() and target.read_bytes() == source.read_bytes():
            print('Hook already installed.')
            return 0
        print('Refusing to replace an existing pre-commit hook.')
        return 1
    hooks.mkdir(parents=True, exist_ok=True)
    # Exclusive create prevents overwriting a concurrently installed hook.
    with target.open('xb') as stream:
        stream.write(source.read_bytes())
    target.chmod(0o755)
    print('Installed pre-commit guard; no Git configuration changed.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
