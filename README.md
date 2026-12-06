# haso-mcp

A policy-enforcing [Model Context Protocol](https://modelcontextprotocol.io) server in front of Home Assistant.

**Status: alpha.** What has never met a real house is listed under
[Status](#status-alpha-and-what-is-not-verified-yet). One maintainer: no promise of support, and none of
compatibility before 1.0. To try it with no Home Assistant: `uv sync --all-groups`, then
`uv run pytest tests/e2e -q`. Problems and questions go to the repository's
[Issues](https://github.com/muscaglar/haso-mcp/issues); a security problem goes privately through the
Security tab, as [`SECURITY.md`](SECURITY.md) says.

A voice node in a room and a diagnostic tool on a laptop each get their **own revocable API
key with scopes**. The server alone holds the Home Assistant credential. It decides server-side, on resolved
entities, what each key may do; asks for a confirmation **it can verify itself** when an action is wide or
hard to undo; refuses a hard-coded NEVER list for everyone; and writes down who asked for what.

It assumes its clients can be wrong (a language model that read a poisoned web page) or hostile (a stolen
node), and bounds the harm either can do.

Two small abilities make it safe to live with. **Dry run:** any actuating call with `dry_run: true` is
decided in full and then stops, so yesterday's conversations can be replayed against a new model or prompt
and compared by what each WOULD have done to the house, with zero actuation. **Undo:** "no, undo that" puts
back what that client's last action changed, within five minutes, as an ordinary request under the same policy.

**The weather** comes from Home Assistant's own weather entity, the one `policy.yaml` names: the server calls
no weather service of its own. What a provider sent is untrusted, so the `weather` tool answers typed
fields only (a condition of a fixed vocabulary, numbers inside their ranges), never a provider's text.

**Where the house is** comes from Home Assistant's own configuration, and only when `policy.yaml` has a
`location` key: the `location` tool answers the owner's own words for the place, the latitude and
longitude rounded to the decimals the owner chose (two, about a kilometre, unless the file says
otherwise), the country and the time zone, for anything local a person asks about. Without the key the
tool is not listed and the server asks Home Assistant nothing about where the house is.

**Spoken forms.** A language model told `06:58` says "seven minutes to seven". So `find`, `query`, `weather`
and `agenda` keep every value as it is and add its words beside it, for the model to say as given:
`"spoken": {"temperature": "eight and a half degrees"}`, "two minutes to seven in the morning", "an hour and
a half", "Sunday the sixth of December". British English, in the house's time zone (`policy.yaml`'s `spoken`,
or its weather's zone); `spoken: {language: none}` switches them off.

**Agent scenes**, when `policy.yaml` says `agent_scenes`: "save this as date night" keeps how the lights of
one room look, after the speaker has asked "Shall I save the Lounge as date night?", and "date night" later
sets them so again. The server keeps them itself, never as Home Assistant scenes (a voice node creates or
edits no scene, script or automation of Home Assistant), and a run is `act` on each light under every rule
of this page, so a scene can do nothing its lights could not be told directly. The owner lists and deletes
them with `haso-mcp scenes`, offline, as a dashboard can.

**Shopping and to-do lists** are Home Assistant's own to-do entities, and only the ones `household.yaml`
names, each under the household's own word for it ("shopping"): `todo_list`, `todo_add` and `todo_done` on
the household mount. A shared list is somebody else's text, so its items are served as untrusted data,
reading them ends house control and list writing for that conversation (unless `household.yaml` says
`reads_taint: false`, which the tools then tell the model), and the three services behind the tools stay
outside the frozen table and the executor, on a narrow path of their own.

**What it is not.** Not a voice assistant: it holds no language model and no audio. Not a replacement for
Home Assistant's own users and permissions. Not a general Home Assistant API: a client can only reach the
tools in `docs/CONTRACTS.md`, and what changes the house can only emit a frozen table of nineteen (domain,
service) pairs. Beside the table the server knows five fixed calls and no more: it reads a calendar, a
forecast and a to-do list, and adds or ticks off a to-do item. Not part of Home Assistant: haso-mcp is an
independent project, not affiliated with or endorsed by the Home Assistant project. And never a network
service: see the next paragraph.

**Local and in person, by design.** The server listens on the loopback address only, refuses any other
bind address and any request that arrived through a proxy, and its clients run on the same machine as
separate Unix users. There is no remote access, no cloud relay, no companion app and no LAN listener, and
none is planned: the way to control a house through this server is to be in the room, speaking to a node
that stands there. Being local is the security posture of this project, not a stage on the way to
something else. The one thing that reaches out is the server's own connection to Home Assistant, and
that is also how the house SPEAKS: an automation writes a sentence into a text helper, the server sees
the change and queues it for the voice nodes that list the helper (`announce_from` in `clients.yaml`).
Home Assistant holds no key of this server and calls nothing.

## Status: alpha, and what is not verified yet

v0.1 has been exercised by its own test-suite, which runs the whole server in memory against a fictional
house, and by manual runs against one real Home Assistant. Not verified:

- **A real Home Assistant, beyond those runs.** They exercised `lint`, `reach`, `policy-explain`, `serve`
  and the fast path (`handle_utterance`) through `/voice/mcp` with a scoped key: one light switched on and
  off, and a sentence about another room answered as a silent miss with `out_of_scope` in the audit trail
  only. Still unverified there: `act` and the confirmation rounds; the household mount; `dry_run`;
  `undo`, which reads the state real lights, players, thermostats and covers were in; a reconnect after
  Home Assistant restarts (the mirror now loads names and feature masks again when they arrive with the
  first real states, against the scripted one only); the fast path's second question, with the words of a
  sentence it missed made singular for a name said in the plural (`docs/CONTRACTS.md`, `handle_utterance`),
  which only the scripted recogniser has answered; the credential question `auth/current_user`, whose
  reply shape is tested only against the scripted Home Assistant; and the intent names of cover sentences:
  that a real one answers "open the lounge blind" with `HassTurnOn` and a `cover` domain is UNVERIFIED (the
  fast path plans both those and the older `HassOpenCover` / `HassCloseCover`; save one real
  `conversation/agent/homeassistant/debug` reply, its names and entity ids rewritten to Elm Cottage's, as
  the fixture of `tests/fast_path/test_cover_sentences.py`).
  How `lint`, `reach` and `policy-explain` report a refused token and an unreachable Home Assistant has
  met only the scripted transport. The Home Assistant side of every test is an in-memory double.
- **The witness button (hardware).** The witness tier needs a physical button that Home Assistant shows as
  a `binary_sensor` of LOCAL origin. Nobody has pressed a real one: every press in the tests is scripted.
  So the 2-second debounce is UNVERIFIED against a real button's bounce, chatter and `delayed_off`, and
  so is "Press once more.": no voice node speaks the `say` of a LATER witness round yet
  (`docs/CONTRACTS.md` section 5 says when a client must).
- **A voice node.** Two voice clients have spoken to this server in front of a real Home Assistant: one on a
  laptop, in typed and spoken turns, and since 18 October 2026 one on a Raspberry Pi 5 of its own, beside
  the server on the same Pi, in spoken turns. Apart from those turns, the turn claims in `_meta`, both confirmation rounds, `node_hello`, the outbox resource
  and `dry_run` have only been driven by the test-suite's own MCP client, and so has a sentence that names a
  routine, which `handle_utterance` answers as `run_routine` (`docs/CONTRACTS.md`, `handle_utterance`).
- **Real sockets.** The listener of `haso-mcp serve` and the WebSocket transport are covered only by the
  tests marked `live`, which are skipped by default (`pytest --run-live`) and have not been run.
- **Deployment.** `deploy/systemd/haso-mcp.service` has run on a machine once: on 18 October 2026, as
  shipped, on a Raspberry Pi 5 with Raspberry Pi OS Lite (Debian 13), in `standalone` mode on the token of a
  NON-admin user, with the household mount on; it connected, read the house and served its three mounts.
  `deploy/addon/config.yaml` is checked as a file and has never been installed. `supervisor` mode has never met a real Supervisor and has no container image:
  only the manifest ships.
- **The household mount** (`/household/mcp`: calendar, notes, mail ingest, to-do lists). UNVERIFIED against a real CalDAV
  calendar and a real mailbox: `calendar.get_events` and IMAP are imitated in the tests. It is off unless
  `household_file` is set. Before enabling it on a real house, the server's Home Assistant token must
  belong to a dedicated NON-admin user (`standalone` mode); see `docs/RUNBOOK.md` section 6.
- **Announcements by pull.** UNVERIFIED against a real Home Assistant: a text helper's `state_changed`
  events (the first one after a restart included), what an empty `input_text` reports, and the example
  automation of `examples/home-assistant/`, which a test parses and no Home Assistant has loaded. The
  systemd command that runs `insights` as the service's user (`docs/RUNBOOK.md` section 7) has not been run
  on an installed unit, and `insights` has only read audit logs the tests wrote.
- **The entity caps of policy.yaml** (`limits`, and a client's `key_alone.max_entities`). UNVERIFIED against a
  real Home Assistant: that a room's group lights list their members under `entity_id` exactly as the
  in-memory house does, which is what makes a group count as its members, each once, has only met the
  doubles. `haso-mcp reach` on the real house shows it: a group with a line of its own is NOT being read so.
  The question a speaker with no confirm button asks about many things at once ("That's 11 things at
  once. Shall I go ahead?") has been answered by the test harness only, never by a real voice node.
- **The `weather` tool.** UNVERIFIED against a real Home Assistant, the shape of what `weather.get_forecasts`
  answers above all: it was written from the documented service and parsed defensively (rows that cannot
  be read are dropped, an envelope that cannot be read answers "I can't look that up right now."), and has
  only met the in-memory house. `docs/RUNBOOK.md` section 10 says what to report if a forecast stays empty.
- **The `location` tool.** UNVERIFIED against a real Home Assistant: the reply of the WebSocket command
  `get_config` is assumed to hold `latitude`, `longitude`, `country`, `time_zone` and `location_name` as
  Home Assistant's core configuration names them, and to be served to a NON-admin user as to its own
  frontend; it has only met the in-memory house. It is read defensively: a field of another shape is left
  out, and a reply without a latitude and a longitude answers "The house isn't answering right now.".
  `docs/RUNBOOK.md` section 10 says what to check if it does.
- **The to-do tools** (`todo_list`, `todo_add`, `todo_done`). UNVERIFIED against a real Home Assistant:
  `todo.get_items`, `todo.add_item` and `todo.update_item` are imitated by the in-memory house. Assumed of
  `todo.get_items` with `return_response`: `{"response": {<entity id>: {"items": [{"summary", "uid",
  "status"}]}}}`, that `status: [needs_action]` filters to open items, and that `todo.update_item` accepts a
  uid as `item`. It is parsed defensively (a row that cannot be read is skipped, an envelope that cannot be
  read answers "The house isn't answering right now."); `docs/RUNBOOK.md` section 11 says what to report.
- **Colours and whites** (`act` with `set_light`). UNVERIFIED against a real Home Assistant and real lights:
  that `light.turn_on` takes `color_temp_kelvin` and `rgb_color` as they are sent, that a light reports
  `supported_color_modes`, `color_mode`, `color_temp_kelvin` and `rgb_color` as the in-memory house does (what
  each light is sent, and what `undo` puts back, are read from them), and that a colour-only light shows a
  white it is given as its nearest colour. Only the test-suite's own client has asked for a look. On the
  fast path, that a real recogniser answers "make the lounge lights red" or a sentence with a temperature
  as `HassLightSet` with a `color` name or a `temperature` in kelvin, as the scripted one does.
- **Agent scenes** (`save_scene`, `run_scene`, `haso-mcp scenes`). UNVERIFIED against a real Home Assistant
  and real lights: what a scene keeps is read from `brightness`, `color_mode`, `color_temp_kelvin` and
  `rgb_color` as the in-memory house reports them, and a run sends what `set_light` sends. Only the
  test-suite's own client has saved or run one; no voice node has asked "save this as date night" yet, nor
  has a dashboard run the two commands as the service's user.
- **The vocabulary** (`house://vocabulary`: the names a key may say, most likely first, for a node's speech
  to text). UNVERIFIED against a real voice node's speech to text: whether the list helps it spell the
  house's names is unmeasured. A real Home Assistant's entity registry list does carry `hidden_by` (`user` or
  `integration`) and `entity_category`, as the scripted one does (seen on 19 October 2026). A node may send
  these names, with every request, to a speech-to-text service outside the house. `docs/RUNBOOK.md` section
  12 shows how to read the list a node is given, and why a name may be missing from it.
- **The `otlp` extra.** It is not installed where the tests run, so the one test of the exporter skips
  itself and exporting traces to a collector is untested; logs and `/metrics` need no extra.
- **CI, Linux, other versions.** What this file vouches for is a local run of the five checks: macOS,
  Python 3.13, the dependency versions installed that day. `.github/workflows/ci.yml` runs them on Linux,
  on Python 3.12 for a push to `main` and a pull request, on 3.12 and 3.13 once a week; no result of it
  is recorded here, so read the repository's Actions page before relying on Linux or on Python 3.12. No
  lock file is committed: each run resolves the newest versions `pyproject.toml` allows, and its lower
  bounds are untried.
- **Review.** `tests/integration_core/golden/key_alone_reach.txt` is held still by a test, but only a
  person reading it line by line can say it is RIGHT, and that reading is the acceptance test of the tier
  model. Nobody outside the project has reviewed the code for security.

## The walkthrough: the repository in one page

[`docs/walkthrough.html`](docs/walkthrough.html) shows the repository with diagrams: what a request passes before anything in the house moves, the tier decision, the layers, where to open the code for a change. It is ONE
complete HTML file that loads nothing from the network, so it works anywhere:

- **From a clone:** open `docs/walkthrough.html` in any browser (`open docs/walkthrough.html` on macOS,
  `xdg-open docs/walkthrough.html` on Linux).
- **Online:** the repository's GitHub Pages site, linked as Website in the About box on the repository's
  front page. The walkthrough is its front page; `docs/index.html` and `docs/.nojekyll` are there for
  exactly that.

A test keeps it true: every path, command, key and log event the page names is checked against the code.

## The three tiers

Decided by the server on the entities a request RESOLVES to, never on what the client says about itself.

| Tier | What falls in it | What it takes |
|---|---|---|
| **KEY_ALONE** | The client's own area plus a small named shared set; at most 6 entities a request (policy.yaml `limits.key_alone_max_entities`, 1 to 32); reversible services only: lights, scenes the owner has read, media transport, and volume, a heating set-point or a light's colour temperature inside a configured clamp; a light's colour where policy.yaml says `colors: {key_alone: true}`. Also the routines the owner marked `key_alone: true`, and those are house-wide: EVERY voice key with `house:act` reaches them, whatever its room. | The key. When the turn had no wake word or media is playing, also a spoken or pressed "yes", which defeats a television, not a stolen node. The same "yes" is asked for MORE entities than that, up to the witness cap, from a speaker with no confirm button set up ("That's 11 things at once. Shall I go ahead?"; `limits.many_without_witness: ask`, the default). |
| **WITNESS** | Everything wider: another area inside the client's witness scope, more entities than that (up to `limits.witness_max_entities`, 12 by default) for a speaker that HAS a confirm button, covers, the vacuum, climate mode, every other routine, anything labelled `haso_witness`, a number no clamp bounds, a colour policy.yaml does not open. | A single-use challenge bound to that exact request, and evidence the SERVER observes through Home Assistant: a press of the physical button pinned to that client. Nothing a client sends counts. |
| **NEVER** | Locks, alarm panels, garage doors, doors and gates (and covers with no device class), cameras, people and trackers, sirens, valves, automations, updates, anything labelled `critical_power`, and every administrative service. | Nothing: refused for every client, operators included. Enforced in the policy engine and again in the lowest layer. |

More entities than the witness cap is refused, never trimmed; a group light counts as its members, each once. A tool that can do nothing is not listed: `run_routine` appears only when policy.yaml declares a routine, and its description then names every routine (with its `about` line), so no client's prompt has to. What each key can do with NO witness is generated as a
list (`haso-mcp reach`); reading that list is the acceptance test of your configuration.

"The client's own area" is what `clients.yaml` usually says, not a limit of the file: either scope may list
several areas or say `areas: all`, and `domains: [light]` narrows it to those entity types ("all lights").
That only widens WHERE a key reaches: NEVER, `critical_power`, `haso_witness`, the service table, the clamps,
the two entity caps, the rate limits and the taint rule apply on top, unchanged, and an entity with no
area is never covered by `all`. `docs/CONTRACTS.md` section 7 has the rules; `reach` shows the result.

## Five-minute start (`standalone` mode)

You need Python 3.12 or newer, a Home Assistant you can reach, and a long-lived access token for a
dedicated, non-admin Home Assistant user. The server asks Home Assistant whose token it holds and warns
once at start-up (`ha.credential.admin`) when it is an administrator's: such a token makes this server
the only thing between a client and the whole house.

Every comment below stands on a line of its own. zsh, the default shell of macOS, reads a pasted `#` line
as a command unless you run `setopt interactive_comments` first.

```sh
# 1. Install, from a checkout of this repository. With uv instead: uv sync
python3 -m venv .venv && .venv/bin/pip install .

# 2. The token goes in a FILE only you can read. It is never a setting or an environment variable.
#    The folders secrets and data, and every .local.yaml file, are already in .gitignore.
mkdir -p secrets data
install -m 600 /dev/null secrets/ha_token && ${EDITOR:-vi} secrets/ha_token

# 3. Start from the examples. Every client has its OWN key, so run keygen once per client: here
#    once for the laptop and once for a node. A hash that appears twice refuses the whole file.
cp examples/policy.yaml policy.local.yaml
cp examples/clients.yaml clients.local.yaml
#    keygen prints a key ONCE, and the sha256 line for clients.yaml. Paste each hash over a placeholder.
.venv/bin/haso-mcp keygen
${EDITOR:-vi} clients.local.yaml

# 4. Settings come from variables that begin with HASO_MCP_: docs/CONTRACTS.md section 10.
#    Home Assistant over TLS: docs/RUNBOOK.md section 8.
export HASO_MCP_MODE=standalone
export HASO_MCP_HA_URL=wss://homeassistant.local/api/websocket
#    No TLS on your Home Assistant yet: ws://homeassistant.local:8123/api/websocket works only with
#    HASO_MCP_HA_ALLOW_CLEARTEXT=true, and the token then crosses your network unencrypted. On the SAME
#    machine, ws://localhost:8123/api/websocket needs neither.
export HASO_MCP_HA_TOKEN_FILE=$PWD/secrets/ha_token
export HASO_MCP_POLICY_FILE=$PWD/policy.local.yaml
export HASO_MCP_CLIENTS_FILE=$PWD/clients.local.yaml
export HASO_MCP_DATA_DIR=$PWD/data

# 5. Check, then serve on 127.0.0.1:8765. lint lists the references that do not resolve in YOUR house,
#    and serve stays in the foreground.
.venv/bin/haso-mcp lint
.venv/bin/haso-mcp serve
```

In a second terminal:

```sh
curl -s http://127.0.0.1:8765/healthz
```

It answers `{"status":"ok"}`. That is liveness only, and it says so with Home Assistant down: whether the
house is reachable is `haso_ha_link_up` on `/metrics`.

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
| `haso-mcp lint` | Reports references that do not resolve, and warns of covers that lack a device class, of a client whose `key_alone` says `areas: all` with no `domains`, of a client whose anchor the fast path ignores (another room, no area, no device), and of a notes directory its group or others can write. Its last line always sums up: `no problems found: 4 clients, 19 references checked, 1 cover without a device class`. Exit 1 when a reference does not resolve; a warning never changes the exit code; 2 when the files or Home Assistant cannot be read. |
| `haso-mcp reach` | Prints everything each key can do with no witness, one line each, on standard output; then, on standard error, one line per client that counts the entities and services it reaches alone. |
| `haso-mcp insights [--since 7d] [--json]` | Sums up the audit log, offline and read-only: requests per client and tool (one column per way a call ended, and a row adds up), refusals by reason (`out_of_scope` included, although the client heard a plain miss), how often each sentence the house did not recognise came up (by digest: the log does not keep the words of a miss), how the witness button is used, dry runs and undos, p50 and p95 of each tool's duration. `docs/RUNBOOK.md` section 7 says how to read it once a week. It takes no key: it reads the audit files directly, so only the service's user and root can run it. |
| `haso-mcp scenes list [--json]`, `haso-mcp scenes delete ID` | The agent scenes, offline: every scene with its id, room, number of lights, when and by which speaker it was saved, as text or as JSON for a dashboard; and deleting one, which the server notices within 5 seconds and the audit trail records. Like `insights` it takes no key, reads `data_dir` and runs as the service's user (`docs/RUNBOOK.md` section 13). Exit 1: no scene has that id; 2: the file cannot be read or written. |
| `haso-mcp policy-explain --client ID (--utterance TEXT \| --action JSON)` | Says what policy would answer, and why. Evaluates only; it cannot act. Exit 1 when the answer is a refusal, also for a client that is suspended or lacks the scope. |
| `haso-mcp --config FILE COMMAND` | Names the optional YAML settings file; `HASO_MCP_*` variables override it. |

`lint`, `reach` and `policy-explain` only evaluate: they write nothing into the audit log of `data_dir`. A
token Home Assistant refuses ends them at once with a line that names `ha_token_file`; a Home Assistant
they cannot reach ends them after 30 seconds with the link's last cause and `ha_url`. A `policy_file`,
`clients_file` or `household_file` path that does not exist is said to not exist.

To run it as its own Unix user with the token as a systemd credential, use
`deploy/systemd/haso-mcp.service` and follow `docs/RUNBOOK.md` section 1. `deploy/addon/config.yaml` is the
manifest for running as a Home Assistant app (`supervisor` mode); read the note at its top first. Both are
untried (see Status).

No Home Assistant at hand? There is no demo mode, on purpose. `uv run pytest tests/e2e -q` (after the
Development install below) drives the real server, keys and policy included, against the in-memory Elm Cottage.

## Threat model

A manipulated model on an honest node is stopped by session taint and by scopes. A stolen node or key is
bounded to the KEY_ALONE tier under a rate limit (per client: `limits` in `clients.yaml`,
`docs/CONTRACTS.md` section 7); everything wider needs a button the key cannot press, and
revoking the key is deleting one entry of `clients.yaml`, effective within seconds. A network attacker
meets a loopback listener and a gate ahead of all protocol parsing. An operator tool gets a separate,
read-only mount, which serves what people SAID as a digest only unless its key also holds
`operator:transcripts`; a short sentence can still be confirmed from that digest by guessing. The full
table, and the residual risks, are in
[`docs/ARCHITECTURE.md` section 12](docs/ARCHITECTURE.md#12-threat-model-in-brief).

Please report a security problem privately, through the repository's Security tab (Report a
vulnerability), not in a public issue: [`SECURITY.md`](SECURITY.md) says what to include.

## Documents

| | |
|---|---|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | How it is put together and why; the request path; the threat model; the roadmap |
| [`docs/CONTRACTS.md`](docs/CONTRACTS.md) | Everything a client, an operator or an automation can depend on: tools, envelopes, confirmation rounds, `clients.yaml`, `policy.yaml`, the audit record, settings |
| [`docs/TELEMETRY.md`](docs/TELEMETRY.md) | Every log event, span and metric, and which deserve an alert |
| [`docs/RUNBOOK.md`](docs/RUNBOOK.md) | Installing as a service; a node was stolen; the audit log cannot be written; key rotation; covers; the household mount; listing and deleting agent scenes |
| [`docs/walkthrough.html`](docs/walkthrough.html) | The repository in one page, with diagrams: what a request passes before the house moves, where to open the code for a change, the files an owner edits, the audit trail, the checks, the known gaps. Open it in a browser; it loads nothing from the network, and a test holds every name on it to the code |
| [`AGENTS.md`](AGENTS.md) | Read first by whoever changes the code, person or coding agent: the commands, the map, what to touch for each change, the gates CI enforces |
| [`docs/MAINTAINING.md`](docs/MAINTAINING.md) | For whoever changes the code: the flow with file names, how to add things, where to look, the tests |
| [`docs/ENGINEERING.md`](docs/ENGINEERING.md) | The coding standard CI enforces |
| [`examples/`](examples/) | A commented `clients.yaml`, `policy.yaml` and `household.yaml` for Elm Cottage |
| [`examples/home-assistant/`](examples/home-assistant/) | Ready to paste into Home Assistant: an automation that says "The washing is done" by writing it into a text helper the voice nodes list (`automation_washing_done.yaml`); the labels that change what voice can do (`labels.md`); pointing an MCP client at the operator mount (`operator-client.md`) |
| [`CHANGELOG.md`](CHANGELOG.md) | What changed; contract changes are marked |

## Development

```sh
uv sync --all-groups
make check
```

`make check` is exactly what CI runs: ruff check, ruff format --check, pyright, lint-imports, pytest --cov.

Tests are hermetic and socket-free: an in-memory house, a virtual clock, a strict telemetry recorder.
`docs/MAINTAINING.md` section 4 has the details.

**Contributing.** Open an issue before a large change. A change needs its test, a green `make check`,
and a line in `CHANGELOG.md` when an operator or a client would notice it (marked **contract** when a
contract changes); [`AGENTS.md`](AGENTS.md) says what to touch. Before you paste output of your own
house into an issue, a test or a fixture, replace its entity ids, names and list items by made-up ones.

## Licence

MIT. See `LICENSE`.
