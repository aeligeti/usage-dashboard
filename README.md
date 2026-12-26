# Usage Dashboard

**Know your remaining AI quota before your next task.**

A local, **agent-native** dashboard and CLI for Grok, Codex, and Antigravity.

![Usage Dashboard dark mode](assets/overview-dark.png)

## Problems it solves

- **Fragmented quotas:** see remaining usage and reset times across Grok, Codex, and Antigravity, including reported 5-hour and weekly windows and shared model pools.
- **Mid-task rate limits:** check available capacity before starting work and choose a model with room left. Quota visibility helps planning; it cannot guarantee a task will finish within provider limits.
- **Agent-native automation:** structured `--json` CLI snapshots and the loopback REST endpoint `GET /api/usage` let agents inspect available quota without scraping UIs.

## Quickstart

![Usage Dashboard light mode](assets/overview-light.png)

Requires Python 3.11 or newer and existing provider CLI logins. Run these commands from the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .

python -m usage_dashboard          # CLI snapshot
python -m usage_dashboard --json   # machine-readable snapshot
```

Set `PORT` to an available local port, then start the dashboard:

```bash
python -m usage_dashboard serve --port "$PORT" --open
```

The server binds to loopback (`127.0.0.1`). Open the printed URL for the dashboard. The dashboard refreshes once a minute. The installed `usage-dash` command accepts the same arguments as `python -m usage_dashboard`.

### Account setup

Sign in through the provider tools on the machine running the dashboard:

```bash
grok login
codex login
agy
```

For Antigravity, follow the sign-in flow in `agy`. Missing logins appear as provider-specific guidance in the dashboard.

## Optional environment variables

All settings below are optional. By default, the dashboard shows only the local computer and makes no peer SSH calls. Set peer variables before starting the server; both a name and destination are required to add a peer. Install the dashboard and sign in separately on that peer.

| Variable | Purpose / default |
| --- | --- |
| `USAGE_DASHBOARD_PEER_NAME` | Peer label used in the computer selector; unset disables the peer. Must differ from `local`. |
| `USAGE_DASHBOARD_PEER_DEST` | SSH destination for the peer, such as `user@hostname`; unset disables the peer. |
| `USAGE_DASHBOARD_PEER_KEY` | Optional SSH private-key path passed with `-i`; unset omits `-i`. |
| `USAGE_DASHBOARD_PEER_CMD` | Remote snapshot command; defaults to `python3 -m usage_dashboard --json`. Must work in the peer's SSH environment. |
| `AGY_BIN` | Path to the `agy` executable; otherwise discovered from the local installation. |
| `CODEX_HOME` | Codex configuration directory containing `auth.json`; defaults to `~/.codex`. |
| `GROK_HOME` | Grok configuration directory containing `auth.json`; defaults to `~/.grok`. |

## Tests

With the virtual environment activated, install the test extra and run the Python and UI checks. UI checks require Node.js with its built-in test runner.

```bash
python -m pip install -e '.[test]'
python -m pytest
node --test tests/test_ui.cjs
```

## Related tools

- [agent-sessions](https://github.com/aeligeti/agent-sessions) — zero-dependency local board & REST API for Grok, Codex, and Agy CLI sessions
- [port-checkout](https://github.com/aeligeti/port-checkout) — localhost port lease manager & `PreToolUse` agent guard hook

## License

Licensed under [MITNC-1.0 (MIT + NO CLAUDE)](LICENSE), including its exclusions and redistribution conditions.

SPDX-License-Identifier: LicenseRef-MITNC-1.0
