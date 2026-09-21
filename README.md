# haso-mcp

A policy-enforcing [Model Context Protocol](https://modelcontextprotocol.io) server in front of Home Assistant.

A voice node in a room, a diagnostic tool on a laptop or an automation each get their **own revocable API
key with scopes**. The server alone holds the Home Assistant credential. It decides server-side, on resolved
entities, what each key may do; asks for a confirmation **it can verify itself** when an action is wide or
hard to undo; refuses a hard-coded NEVER list for everyone; and writes down who asked for what.

It assumes its clients can be wrong (a language model that read a poisoned web page) or hostile (a stolen
node), and bounds the harm either can do.

**What it is not.** Not a voice assistant: it holds no language model and no audio. Not a replacement for
Home Assistant's own users and permissions. Not a general Home Assistant API: a client can only reach the
tools in `docs/CONTRACTS.md`, and the server can only emit a frozen table of nineteen (domain, service)
pairs. And not yet a network service: **v0.1 binds to localhost only**, has no TLS, and refuses requests
that arrived through a proxy. Clients run on the same machine, as separate Unix users.

## The three tiers

Decided by the server on the entities a request RESOLVES to, never on what the client says about itself.

| Tier | What falls in it | What it takes |
|---|---|---|
| **KEY_ALONE** | The client's own area plus a small named shared set; at most 6 entities; reversible services only: lights, scenes the owner has read, media transport, and volume or a heating set-point inside a configured clamp. Also the routines the owner marked `key_alone: true`, and those are house-wide: EVERY voice key with `house:act` reaches them, whatever its room. | The key. When the turn had no wake word or media is playing, also a spoken or pressed "yes", which defeats a television, not a stolen node. |
| **WITNESS** | Everything wider: another area inside the client's witness scope, 7 to 12 entities, covers, the vacuum, climate mode, every other routine, anything labelled `haso_witness`, a number no clamp bounds. | A single-use challenge bound to that exact request, and evidence the SERVER observes through Home Assistant: a press of the physical button pinned to that client. Nothing a client sends counts. |
| **NEVER** | Locks, alarm panels, garage doors, doors and gates (and covers with no device class), cameras, people and trackers, sirens, valves, automations, updates, anything labelled `critical_power`, and every administrative service. | Nothing: refused for every client, operators included. Enforced in the policy engine and again in the lowest layer. |

More than 12 entities is refused, never trimmed. What each key can do with NO witness is generated as a
list (`haso-mcp reach`); reading that list is the acceptance test of your configuration.

## Five-minute start (`standalone` mode)

You need Python 3.12 or newer, a Home Assistant you can reach, and a long-lived access token for a
dedicated, non-admin Home Assistant user.

```sh
# 1. Install, from a checkout of this repository.
python3 -m venv .venv && .venv/bin/pip install .          # or: uv sync

# 2. The token goes in a FILE only you can read. It is never a setting or an environment variable.
#    `secrets/`, `data/` and `*.local.yaml` are already in .gitignore.
mkdir -p secrets data
install -m 600 /dev/null secrets/ha_token && ${EDITOR:-vi} secrets/ha_token

# 3. Start from the examples. Every client has its OWN key, so run keygen once per client: here
#    once for `laptop` and once for a node. A hash that appears twice refuses the whole file.
cp examples/policy.yaml policy.local.yaml
cp examples/clients.yaml clients.local.yaml
.venv/bin/haso-mcp keygen          # prints a key ONCE, and the sha256 line for clients.yaml
${EDITOR:-vi} clients.local.yaml   # paste each hash over a placeholder

# 4. Settings come from HASO_MCP_* variables (docs/CONTRACTS.md section 10).
export HASO_MCP_MODE=standalone
export HASO_MCP_HA_URL=ws://homeassistant.local:8123/api/websocket
export HASO_MCP_HA_TOKEN_FILE=$PWD/secrets/ha_token
export HASO_MCP_POLICY_FILE=$PWD/policy.local.yaml
export HASO_MCP_CLIENTS_FILE=$PWD/clients.local.yaml
export HASO_MCP_DATA_DIR=$PWD/data

# 5. Check, then serve on 127.0.0.1:8765. `serve` stays in the foreground.
.venv/bin/haso-mcp lint            # references that do not resolve in YOUR house
.venv/bin/haso-mcp serve
```

In a second terminal:

```sh
curl -s http://127.0.0.1:8765/healthz                     # {"status": "ok"}
```

The examples describe a fictional house, Elm Cottage, so the first `lint` lists every reference your house
does not have; every key hash in them is a placeholder that authenticates nobody. Point any MCP client at
`http://127.0.0.1:8765/operator/mcp` with the header `Authorization: Bearer <the laptop key>`: `registry_list`
and `entity_get` show the area ids and the `platform` and `unique_id` of your entities, which is how
`clients.yaml` and `policy.yaml` name things. Edit, run `lint` until it is clean, then run `haso-mcp reach`
and read every line. A voice client connects to `http://127.0.0.1:8765/voice/mcp` with its own key.

| Command | What it does |
|---|---|
| `haso-mcp serve` | Runs the server: one process, one worker, loopback only. SIGHUP re-reads `clients.yaml`. |
| `haso-mcp keygen` | Prints a new key once, with the hash to store. Nothing is written anywhere. |
| `haso-mcp lint` | Reports references that do not resolve and covers that lack a device class. Exit 0 clean, 1 findings, 2 when the files or Home Assistant cannot be read. |
| `haso-mcp reach` | Prints everything each key can do with no witness. |
| `haso-mcp policy-explain --client ID (--utterance TEXT \| --action JSON)` | Says what policy would answer, and why. Evaluates only; it cannot act. |

To run it for real, as its own Unix user with the token as a systemd credential, use
`deploy/systemd/haso-mcp.service` and follow `docs/RUNBOOK.md` section 1. `deploy/addon/config.yaml` is the
manifest for running as a Home Assistant app (`supervisor` mode); read the note at its top first.

## Threat model, in one paragraph

A manipulated model on an honest node is stopped by session taint (the node refuses, the server mirrors the
taint and refuses too) and by scopes it cannot talk its way out of. A stolen node or key is bounded to the
KEY_ALONE tier under a rate limit: a small, reviewable, reversible list; everything wider needs a button
the key cannot press, NEVER is refused twice and is mostly unrepresentable, a refusal never reveals what
exists outside the key's scopes, and revoking the key is deleting one entry of `clients.yaml`, effective
within seconds. A network attacker without a key meets a loopback listener, a gate ahead of all protocol
parsing, constant-time key checks and an audit record for every 401 and 403. A manipulated operator tool
gets a separate, read-only mount with redacted results and no path to actuation. Forged confirmations fail
because evidence must be of local origin, on a pinned `binary_sensor`, after the request, and only the
server can construct it. The full table, and the residual risks stated rather than hidden, are in
[`docs/ARCHITECTURE.md` section 12](docs/ARCHITECTURE.md#12-threat-model-in-brief).

## Documents

| | |
|---|---|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | How it is put together and why; the request path; the threat model; the roadmap |
| [`docs/CONTRACTS.md`](docs/CONTRACTS.md) | Everything a client, an operator or an automation can depend on: tools, envelopes, confirmation rounds, `clients.yaml`, `policy.yaml`, the audit record, settings |
| [`docs/TELEMETRY.md`](docs/TELEMETRY.md) | Every log event, span and metric, and which deserve an alert |
| [`docs/RUNBOOK.md`](docs/RUNBOOK.md) | Installing as a service; a node was stolen; the audit log cannot be written; key rotation; covers |
| [`docs/MAINTAINING.md`](docs/MAINTAINING.md) | For whoever changes the code: the flow with file names, how to add things, where to look, the tests |
| [`docs/ENGINEERING.md`](docs/ENGINEERING.md) | The coding standard CI enforces |
| [`examples/`](examples/) | A commented `clients.yaml` and `policy.yaml` for Elm Cottage |
| [`CHANGELOG.md`](CHANGELOG.md) | What changed; contract changes are marked |

## Development

```sh
uv sync --all-groups
uv tool install ruff && uv tool install pyright    # once: neither is in the dev group
ruff check . && ruff format --check . && pyright && .venv/bin/lint-imports && .venv/bin/pytest --cov
.venv/bin/pytest examples -q                       # the checks of examples/ and deploy/: NOT in the default run
```

Tests are hermetic and socket-free: an in-memory house, a virtual clock, a strict telemetry recorder.
`docs/MAINTAINING.md` section 4 has the details.

## Licence

MIT. See `LICENSE`.
