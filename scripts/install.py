#!/usr/bin/env python3
"""Install the Shipyard Codex wrapper and optional shell routing."""
import argparse
from copy import deepcopy
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
BASE_URL_FILE = '.config/shipyard-ai/base-url'
BEGIN = '# >>> codex-shipyard >>>'
END = '# <<< codex-shipyard <<<'
BLOCK = BEGIN + '\ncodex() { "$HOME/.local/bin/codex-shipyard" "$@"; }\n' + END + '\n'
CODEX_ALIAS = re.compile(r'''(?m)(?:^|;)\s*alias\s+(?:--\s+)?(?:codex|'codex'|"codex")\s*=''')
CODEX_FUNCTION = re.compile(r'(?m)(?:^|;)\s*(?:function\s+codex\b|codex\s*\(\s*\))')


def section(text, name, update):
    """Change one TOML table while preserving unrelated settings and comments."""
    pattern = re.compile(r'(?m)^[ \t]*\[' + re.escape(name) + r'\][ \t]*(?:#[^\n]*)?\n')
    match = pattern.search(text)
    if not match:
        return text.rstrip() + '\n\n[' + name + ']\n' + update('')
    following = re.search(r'(?m)^[ \t]*\[\[?[^\s\]]', text[match.end():])
    end = match.end() + following.start() if following else len(text)
    return text[:match.end()] + update(text[match.end():end]).rstrip() + '\n\n' + text[end:]


def load_launcher():
    """The launcher owns gateway URL validation; reuse it rather than duplicating rules."""
    loader = importlib.machinery.SourceFileLoader('codex_shipyard_launcher', str(ROOT / 'scripts/codex-shipyard'))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def configure_auth(text, home, base_url=None, set_base_url=False):
    """Migrate Shipyard auth. base_url is required only to create the provider table;
    set_base_url also replaces an existing provider's base_url."""
    parsed = tomllib.loads(text)
    providers = parsed.get('model_providers', {})
    existing = providers.get('shipyard', {})
    if 'shipyard' in providers and not re.search(r'(?m)^[ \t]*\[model_providers\.shipyard\][ \t]*(?:#[^\n]*)?\n', text):
        raise ValueError('Shipyard auth migration needs a separate [model_providers.shipyard] table')
    def provider(body):
        # Remove only the legacy Shipyard auth sources, preserving transport settings.
        body = re.sub(r'(?m)^[ \t]*(?:env_key|env_key_instructions|experimental_bearer_token|requires_openai_auth)\s*=.*\n?', '', body)
        if not body.strip():
            if not base_url:
                raise ValueError('Gateway URL needed to create the Shipyard provider; pass --base-url')
            body = ('name = "Shipyard AI Gateway"\nbase_url = ' + json.dumps(base_url) +
                    '\nwire_api = "responses"\n')
        elif set_base_url:
            body = re.sub(r'(?m)^[ \t]*base_url\s*=.*\n?', '', body).rstrip() + '\nbase_url = ' + json.dumps(base_url) + '\n'
        if 'supports_websockets' not in existing:
            body = body.rstrip() + '\nsupports_websockets = true\n'
        return body
    text = section(text, 'model_providers.shipyard', provider)
    if 'auth' not in existing:
        text = section(text, 'model_providers.shipyard.auth', lambda _: (
            'command = ' + json.dumps(str(home / '.local/bin/shipyard-ai-key')) + '\n'
            'timeout_ms = 5000\nrefresh_interval_ms = 300000\n'))
    # Version 0.167 supports canonical filters. Do not mix them with legacy arrays.
    policy = parsed.get('shell_environment_policy', {})
    if 'exclude' in policy or 'include_only' in policy:
        def exclude(body):
            match = re.search(r'(?ms)^[ \t]*exclude\s*=\s*\[(.*?)\]', body)
            if match:
                values = policy.get('exclude', [])
                if 'SHIPYARD_AI_API_KEY' in values: return body
                return body[:match.start()] + 'exclude = ' + json.dumps([*values, 'SHIPYARD_AI_API_KEY']) + body[match.end():]
            return body.rstrip() + '\nexclude = ["SHIPYARD_AI_API_KEY"]\n'
        text = section(text, 'shell_environment_policy', exclude)
    else:
        def filters(body):
            body = re.sub(r'(?mi)^\s*"?SHIPYARD_AI_API_KEY"?\s*=.*\n?', '', body)
            return body.rstrip() + '\n"SHIPYARD_AI_API_KEY" = "exclude"\n'
        text = section(text, 'shell_environment_policy.filters', filters)
    final = tomllib.loads(text)
    if any(key in final['model_providers']['shipyard'] for key in ('env_key', 'experimental_bearer_token', 'requires_openai_auth')):
        raise ValueError('Unsupported Shipyard auth setting syntax; config left unchanged')
    policy = final['shell_environment_policy']
    if 'filters' in policy and ('exclude' in policy or 'include_only' in policy):
        raise ValueError('Cannot mix canonical and legacy shell environment rules')
    # A valid TOML result can still lose unrelated tables. Verify the complete
    # semantic change, including array tables, before the installer writes anything.
    expected = deepcopy(parsed)
    providers = expected.setdefault('model_providers', {})
    old_provider = providers.setdefault('shipyard', {})
    for key in ('env_key', 'env_key_instructions', 'experimental_bearer_token', 'requires_openai_auth'):
        old_provider.pop(key, None)
    if not old_provider:
        old_provider.update(name='Shipyard AI Gateway', base_url=base_url, wire_api='responses')
    elif set_base_url:
        old_provider['base_url'] = base_url
    old_provider.setdefault('supports_websockets', True)
    old_provider.setdefault('auth', dict(command=str(home / '.local/bin/shipyard-ai-key'), timeout_ms=5000, refresh_interval_ms=300000))
    old_policy = expected.setdefault('shell_environment_policy', {})
    if 'exclude' in old_policy or 'include_only' in old_policy:
        exclusions = old_policy.setdefault('exclude', [])
        if 'SHIPYARD_AI_API_KEY' not in exclusions: exclusions.append('SHIPYARD_AI_API_KEY')
    else:
        filters = old_policy.setdefault('filters', {})
        for key in list(filters):
            if key.upper() == 'SHIPYARD_AI_API_KEY': del filters[key]
        filters['SHIPYARD_AI_API_KEY'] = 'exclude'
    if final != expected:
        raise ValueError('Unsupported TOML layout; unrelated settings would change')
    return text.rstrip() + '\n'


def migrate_zshenv(text):
    # Only known managed blocks are ours to remove; preserve custom shell code.
    for begin, end in [(BEGIN, END), ('# >>> pi-choom codex-shipyard routing >>>', '# <<< pi-choom codex-shipyard routing <<<')]:
        start = text.find(begin)
        if start == -1: continue
        finish = text.find(end, start)
        if finish == -1: raise ValueError('Incomplete legacy shell routing block')
        finish += len(end)
        if text[finish:finish+1] == '\n': finish += 1
        text = text[:start] + text[finish:]
    return text


def target(home, relative):
    path = home
    for part in Path(relative).parts:
        path /= part
        if path.is_symlink():
            raise ValueError('Refusing redirected installation target')
    if path.exists() and not path.is_file():
        raise ValueError('Installation target is not a file')
    return path


def write(path, data, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.codex-install-')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
        os.chmod(name, mode)
        os.replace(name, path)
    finally:
        if os.path.exists(name): os.unlink(name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path, default=Path.home())
    parser.add_argument('--force', action='store_true', help='back up and replace an existing wrapper')
    parser.add_argument('--shell', action='append', choices=['bash', 'zsh'], default=[])
    parser.add_argument('--base-url', help='gateway base URL, e.g. https://gateway.example/v1; '
                        'saved to ~/' + BASE_URL_FILE + ' and set in the Shipyard provider')
    args = parser.parse_args()
    home = args.home.resolve()
    wrapper = target(home, '.local/bin/codex-shipyard')
    data = (ROOT / 'scripts/codex-shipyard').read_bytes()
    updates = []
    launcher = load_launcher()
    base_url_file = target(home, BASE_URL_FILE)
    if args.base_url:
        base_url = launcher.gateway_base_url(args.base_url)
        updates.append((base_url_file, (base_url + '\n').encode(), 0o600))
    else:
        raw = os.environ.get(launcher.BASE_URL_ENV, '').strip() or (base_url_file.read_text() if base_url_file.exists() else '')
        base_url = launcher.gateway_base_url(raw) if raw.strip() else None
    key_helper = target(home, '.local/bin/shipyard-ai-key')
    if key_helper.exists() and key_helper.read_bytes() != (ROOT / 'scripts/shipyard-ai-key').read_bytes() and not args.force:
        raise ValueError('Key helper exists; use --force to replace it')
    configs = [target(home, '.codex/config.toml'), target(home, '.codex/shipyard.config.toml')]
    for config in configs:
        if not config.exists() and config.name != 'config.toml': continue
        original = config.read_text() if config.exists() else 'model_provider = "shipyard"\nmodel_catalog_json = ' + json.dumps(str(home / '.cache/shipyard-ai/codex-models.json')) + '\n'
        updated = configure_auth(original, home, base_url, set_base_url=bool(args.base_url))
        updates.append((config, updated.encode(), config.stat().st_mode & 0o777 if config.exists() else 0o600))
    legacy_zsh_routing = False
    if 'zsh' in args.shell:
        old = target(home, '.zshenv')
        if old.exists():
            original = old.read_text()
            migrated = migrate_zshenv(original)
            if migrated != original and (CODEX_ALIAS.search(migrated) or CODEX_FUNCTION.search(migrated)):
                raise ValueError('Custom codex routing conflicts with legacy managed block')
            legacy_zsh_routing = bool(CODEX_ALIAS.search(migrated) or CODEX_FUNCTION.search(migrated))
            updates.append((old, migrated.encode(), old.stat().st_mode & 0o777))
    for shell in sorted(set(args.shell)):
        rc = target(home, '.bashrc' if shell == 'bash' else '.zshrc')
        text = rc.read_text() if rc.exists() else ''
        if shell == 'zsh' and legacy_zsh_routing:
            if BEGIN in text:
                raise ValueError('Legacy custom codex routing conflicts with managed .zshrc block')
            print('Keeping existing codex shell routing in ~/.zshenv')
            continue
        if BEGIN in text:
            start = text.index(BEGIN)
            if END not in text[start:]: raise ValueError('Incomplete shell routing block')
            end = text.index(END, start) + len(END)
            if text[end:end+1] == '\n': end += 1
            if CODEX_ALIAS.search(text[:start] + text[end:]):
                raise ValueError('Existing codex alias conflicts with shell routing block')
            text = text[:start] + BLOCK + text[end:]
        elif CODEX_ALIAS.search(text) or CODEX_FUNCTION.search(text):
            print('Keeping existing codex shell routing in ' + str(rc))
            continue
        else:
            text += ('' if not text or text.endswith('\n') else '\n') + BLOCK
        updates.append((rc, text.encode(), rc.stat().st_mode & 0o777 if rc.exists() else 0o644))
    if wrapper.exists() and wrapper.read_bytes() != data and not args.force:
        raise ValueError('Wrapper exists; use --force to back up and replace it')
    if wrapper.exists() and wrapper.read_bytes() != data:
        backup = wrapper.with_name('codex-shipyard.pre-install')
        if backup.exists() or backup.is_symlink(): raise ValueError('Wrapper backup already exists; preserve it before replacing')
        shutil.copy2(wrapper, backup)
    write(wrapper, data, 0o755)
    write(key_helper, (ROOT / 'scripts/shipyard-ai-key').read_bytes(), 0o755)
    for path, content, mode in updates: write(path, content, mode)
    print('Installed codex-shipyard. Ensure ~/.local/bin is on PATH.')
    if base_url is None:
        print('Set the gateway URL before launching: rerun with --base-url, or save it to ~/' + BASE_URL_FILE)
    if not args.shell: print('Run codex-shipyard directly, or opt in to --shell bash / --shell zsh.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError):
        raise SystemExit('Installation refused or failed; inspect paths, conflicts and permissions.')
