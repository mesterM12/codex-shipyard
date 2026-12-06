# codex-shipyard

Run the native **Codex CLI** against a self-hosted
[CLIProxyAPI](https://github.com/router-for-me/CLIProxyAPI)-style gateway ("Shipyard"), with
the model list discovered from the gateway instead of hardcoded, and the API key read through a
command-backed credential helper instead of a global environment variable.

## How it works

The `codex-shipyard` launcher:

1. Reads the gateway URL and API key from `~/.config/shipyard-ai/`.
2. Fetches the gateway's model list from `<base-url>/models`.
3. Uses mise to determine the installed Codex version and downloads the official
   model catalog from that exact `rust-v<version>` tag.
4. Keeps exact gateway model slugs whose native visibility is `list`, then writes
   the filtered catalog to `~/.cache/shipyard-ai/codex-models.json`.
5. Removes any legacy `SHIPYARD_AI_API_KEY` from the child environment and launches
   Codex with your arguments unchanged.

There is no model-name guessing or fabricated metadata. Gateway and catalog HTTP
redirects are refused, and setup errors do not print credentials, URLs or remote bodies.
Codex gets its token through `shipyard-ai-key` when authentication is needed; task
shells do not need a global key export.

## Requirements

- **Python 3.11+**, with no third-party Python packages.
- A POSIX system with directory-fd filesystem operations. macOS and Linux are
  covered by the checks; Windows is unsupported.
- [mise](https://mise.jdx.dev/) at `~/.local/bin/mise`, with Codex installed through it.
- Codex supporting command-backed provider auth and canonical shell environment
  filters; the credential migration was verified with `codex-cli 0.167.0`.
- Network access to your gateway and `raw.githubusercontent.com` at every launcher
  invocation. The installed Codex version must have a matching published
  `rust-v<version>` catalog.

## Install

Save the gateway's client API key (not the management key), readable only by you:

```sh
mkdir -p ~/.config/shipyard-ai && chmod 700 ~/.config/shipyard-ai
(umask 077; read -rs key && printf '%s' "$key" > ~/.config/shipyard-ai/api-key)
```

Clone the repository, then install the launcher and key helper with your gateway URL:

```sh
git clone https://github.com/mesterM12/codex-shipyard.git ~/Development/codex-shipyard
cd ~/Development/codex-shipyard
python3 scripts/install.py --base-url https://your-gateway.example/v1
# Optional: make plain `codex` use the launcher in interactive shells
python3 scripts/install.py --shell bash --shell zsh
```

`--base-url` saves the URL to `~/.config/shipyard-ai/base-url` and sets `base_url` in the
Shipyard provider. It must be `https://`, or plain `http://` on localhost only, because the API
key is sent to it. Later installs without `--base-url` reuse the saved file and keep the
provider's existing URL. `SHIPYARD_AI_BASE_URL` overrides the file for both the installer and
the launcher.

Ensure `~/.local/bin` is on PATH and that `python3 --version` reports 3.11 or later.
The installer copies scripts into that directory; rerun it after updates. Different
existing launchers require `--force`, which saves the old launcher as
`~/.local/bin/codex-shipyard.pre-install`. An existing backup is preserved by
refusing another replacement. The installer does not install Codex, mise, or a gateway.

The installer enables native Responses WebSockets by default for `[model_providers.shipyard]`
in `~/.codex/config.toml` and, if present, `~/.codex/shipyard.config.toml`. To opt
out, set `supports_websockets = false` in the relevant provider table. Reinstalling
preserves explicit choices and existing command-backed auth, including custom token
commands and refresh intervals. The launcher uses the main config by default; it
does not merge the separate file.

To apply only the transport change to an existing install, add `supports_websockets = true`
inside the Shipyard provider table **only if the key is absent**. Do not put it in
`[model_providers.shipyard.auth]`. No token, shell routing, or launcher change is
needed. Start a new Codex process to pick up the setting.

A full install also migrates legacy Shipyard provider auth and excludes the legacy
key from task shells. It preserves unrelated settings and refuses unsupported TOML
layouts before writing. Those updates are not whole-config backups; keep your own
configuration history.

## Use

```sh
codex-shipyard --help
codex-shipyard exec --model <gateway-model-slug> 'Review the current changes'
# With shell routing enabled:
codex
```

All options are forwarded to Codex. Even `--help` performs launcher discovery
first and needs the configured credentials and network. Direct Codex launches
can authenticate through the installed key helper without using the wrapper;
the wrapper is what refreshes the model catalog. To refresh it without starting a
session, run `codex-shipyard --version`.

Shell routing is opt-in and preserves existing custom aliases/functions. Bash
routing goes in `~/.bashrc`; Zsh routing goes in `~/.zshrc`. Known managed Shipyard
blocks are removed from `~/.zshenv`, including their old key exports. Open a new
shell after routing changes and restart existing agent processes to discard
inherited credentials. Symlinked rc files are refused; manage linked dotfiles
manually instead.

## Files and credentials

| Path | Purpose |
| --- | --- |
| `~/.local/bin/codex-shipyard` | Installed launcher |
| `~/.local/bin/shipyard-ai-key` | Private-output provider token helper |
| `~/.config/shipyard-ai/api-key` | Gateway client API key |
| `~/.config/shipyard-ai/base-url` | Gateway base URL ending in `/v1` |
| `~/.codex/config.toml` | Main native Codex config |
| `~/.codex/shipyard.config.toml` | Separate Shipyard config, when present |
| `~/.cache/shipyard-ai/codex-models.json` | Filtered native model catalog |

The key helper's stdout is authentication output; do not run it as a diagnostic
command or log its output. Other clients can read the same credential file without
a global shell export; for OpenCode, see
[opencode-shipyard](https://github.com/mesterM12/opencode-shipyard), which also uses the
filtered catalog for model limits.

Nothing in this repository contains a credential or gateway address. Rotate the gateway
key if a machine that held it is lost.

## Update and develop

```sh
git pull --ff-only
python3 scripts/install.py --force
```

Preserve or relocate an existing `.pre-install` backup before replacing a different
launcher again. Pass the desired `--shell` options again if updating routing.

```sh
python3 -m unittest discover -s tests -p 'test_*.py' -v
python3 scripts/check-secrets.py --all
python3 scripts/check-secrets.py --history
# Optional local pre-commit guard; existing hooks are preserved
python3 scripts/install-hooks.py --install
```

`check-secrets.py` blocks common token and private-key patterns, private file names,
any `*.age` archive, and the exact values of your local `api-key` and `base-url`
(including the gateway hostname), without ever printing what matched.

Tests use synthetic credentials, synthetic `*.invalid` gateways, temporary homes, mocked
gateway/catalog/process calls, and loopback HTTP for redirect checks. No live inference
or paid model call is required. CI runs the suite on Python 3.11/3.14 and macOS/Linux,
including the Git secret guard.

Live gateway availability, native Codex authentication and exact catalog-tag
availability remain external checks. Repository tests do not claim to validate those
services.
