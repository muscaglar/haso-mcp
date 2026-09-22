# Working on haso-mcp: read this first

The map, the commands and the gates, for a coding agent or a contributor in a hurry. It routes into the documents and
never repeats them. A quoted "title" is how a heading BEGINS: search for those words, not for a whole line.
`tests/meta/test_agents_guide.py` fails when a path, test, heading, command, count or code name written here is gone.

## 1. What this is

A policy-enforcing Model Context Protocol server in front of Home Assistant. Every client (voice node, operator
tool) has its own revocable key with scopes; the server alone holds the Home Assistant credential, decides on
RESOLVED entities (tiers KEY_ALONE, WITNESS, NEVER), verifies confirmations itself and audits every call.

It is NOT a voice assistant (no language model, no audio), NOT a general Home Assistant API (a frozen table of
19 services) and NOT a network service (loopback only, no TLS, one worker). Status: alpha; what has never met the
real world: `README.md` "Status: alpha, and what is not verified yet". This guide, drawn: `docs/walkthrough.html`.

## 2. Set-up and commands

```sh
uv sync --all-groups            # once: .venv with every dev tool (Python 3.12 or newer); run one as `uv run X`
make check                      # what CI runs: the five below through `uv run`, STOPPING at the first that fails
ruff check .                    # lint: docstrings, complexity, banned time APIs, no print, no relative import
ruff format --check .           # formatting, line length 100; `ruff format .` fixes it
pyright                         # strict, over src/ and tests/; about 5 s
lint-imports                    # the 7 import contracts of pyproject.toml
pytest --cov --cov-report=term-missing     # all of tests/, with the 90 % branch-coverage floor
.venv/bin/pytest tests/policy_engine -q    # ONE directory: 1 to 3 s; `path::name` runs one test
```

The suite is about 5,500 tests and a minute with coverage. `--cov` is not a default, so a partial run never trips the
coverage floor. Run your module's test directory first (the last column of section 3: the directories are GROUPINGS,
not mirrors of the module path), then `tests/meta`, and `make check` once at the end; pytest is its last step, so a
red meta-test there means lint, format, types and imports passed. Two runs at once need a `COVERAGE_FILE` each.

With no network and no Home Assistant: `.venv/bin/haso-mcp keygen` needs no settings; `.venv/bin/pytest tests/e2e -q`
drives the REAL server (gate, keys, policy, SDK) in memory against the fictional house Elm Cottage; the other
commands run in process through `CommandLine` of `tests/cli/conftest.py`. From a shell `haso-mcp serve`,
`haso-mcp lint`, `haso-mcp reach` and `haso-mcp policy-explain` need a real Home Assistant.

## 3. The map

| Directory | Owns | Open first | Under `tests/` |
|---|---|---|---|
| `src/haso_house/` | single modules: executor, mirror, resolver, ledgers, audit, outbox | `executor.py` | see below |
| `src/haso_house/domain/` | frozen values, enums, the NEVER list, the service table; no I/O | `calls.py` | `domain` |
| `src/haso_house/ports/` | ports (`typing.Protocol`), the telemetry catalogue | `application.py` | `ports`, `clock` |
| `src/haso_house/usecases/` | admit, ONE actuation path, reads, operator | `actuation.py`, `reads.py` | `usecases_*` |
| `src/haso_house/policy/` | the engine (the only minter), rules, policy.yaml, reach | `engine.py` | `policy_*` |
| `src/haso_house/ha/` | the ONE Home Assistant connection, its six facades | `facades.py` | `ha_facades`, `ha_link` |
| `src/haso_house/ha/commands/` | the ONLY Home Assistant command strings | `requests.py` | `ha_link` |
| `src/haso_house/fast_path/` | from a sentence to a plan, executing nothing | `planner.py` | `fast_path` |
| `src/haso_house/keys/` | the clients.yaml parser, the key registry and its reload, keygen | `registry.py` | `keys` |
| `src/haso_house/household/` | the optional calendar, notes, mail and to-do mount | `service.py` | `household` |
| `src/haso_house/telemetry/` | the production `Telemetry`: logs, traces, metrics | `facade.py` | `telemetry` |
| `src/haso_house/testing/` | the shared doubles and Elm Cottage; for tests only | `elm.py` | `testing` |
| `src/haso_mcp/` | the adapter: gate, auth, arguments, a server per mount | `voice_server.py` | `mcp_*`, `http_gate` |
| `src/haso_mcp/app/` | the ONE composition root, and the `haso-mcp` command | `container.py` | `app`, `cli` |
| `src/haso_mcp/config/` | the settings model and its loader (`HASO_MCP_*`) | `models.py` | `routes_config` |

One line per MODULE, each with its test directory: `docs/ARCHITECTURE.md` "3. Package map". The single modules are
tested in `tests/executor`, `tests/house_model_resolver`, `tests/challenges_witness`, `tests/audit_log` and
`tests/outbox`; `taint.py`, `ratelimit.py` and admission in `tests/admission_limits`; `service_table.py` in
`tests/policy_rules`; `routes.py` in `tests/routes_config`. Across packages: `tests/integration_core` (the core
wired, no protocol), `tests/e2e` (the real server), `tests/release_docs` (`examples/`, `deploy/`), `tests/meta`, and
the frozen `tests/fixtures`. Import a package from its root (`from haso_house.domain import X`), never from inside.

## 4. How a request flows

Every stage with its log events and spans, and every other entry point: `docs/MAINTAINING.md` "1. How a request flows".

1. Every call: `src/haso_mcp/gate.py` (ahead of all SDK parsing), `src/haso_mcp/auth.py` (key to principal, tool
   visibility), the mount's server and `src/haso_mcp/arguments.py` (a typed request), then
   `src/haso_house/usecases/admission.py`: suspension, scope, rate bucket, taint. It concludes and audits EVERY call.
2. A read: `ReadService` in `src/haso_house/usecases/reads.py` filters with `PolicyDecider.readable` (inside a scope
   and not NEVER) BEFORE it searches. NO ORACLE: a named id the caller may not read gets `no_match`, exactly as an
   absent one does (`_answered`). Out go ids, names, states and units, never the raw `EntityState.attributes`.
3. An actuation: `src/haso_house/usecases/actuation.py`, the ONE path: resolve on one snapshot (never truncating),
   decide in `src/haso_house/policy/engine.py`, write the DECISION audit record BEFORE anything runs, confirm when
   owed (`src/haso_house/challenges.py`, `src/haso_house/witness.py`, a retry of the call), run in
   `src/haso_house/executor.py`: one call per entity, and `VoiceHa` re-checks NEVER on its own.
4. `src/haso_mcp/envelope.py`: the answer is a `ToolEnvelope`; a refusal is a normal result, not an MCP error.

## 5. To do X, touch Y

A name a client, an operator or a dashboard can see is a contract: write the document FIRST and give the change a
`CHANGELOG.md` line marked **contract**. The full recipes: `docs/MAINTAINING.md` "2. How to add the common things".

- **A tool** (`docs/MAINTAINING.md` "A tool"; copy `find`): `docs/CONTRACTS.md` "3. Tools"; `EntryPoint` and `_SPECS`
  in `src/haso_house/domain/calls.py`; a frozen request dataclass in `src/haso_house/domain/`, exported in its
  `__all__`; a method in `src/haso_house/ports/application.py`; the use case (`CallGuard.admit` first,
  `CallGuard.conclude` last; a read is a method of `ReadService`; `src/haso_mcp/app/container.py` changes only for a
  NEW use-case class); `src/haso_mcp/schemas.py`, `src/haso_mcp/arguments.py`, `_routes` of the mount's server.
  Tests: `PARSERS`, `DOCUMENTED` and `CALLS` of `tests/mcp_plumbing/documented_calls.py`, then search `tests/` for a
  sibling (`"find"`, `EntryPoint.FIND`): each table or pinned list that names it needs yours, among them
  `tests/domain/test_entry_points_and_scopes.py`, `tests/mcp_servers/test_tool_visibility.py`, `VALID` of
  `tests/mcp_servers/harness.py`, the stubs of `tests/mcp_servers/stubs.py`, `IN_A_TURN` of `tests/e2e/harness.py`.
- **An operator diagnostic** (`docs/MAINTAINING.md` "An operator diagnostic"): EVERY value leaves through
  `src/haso_house/usecases/redaction.py`: `ATTRIBUTE_ALLOW_LIST`, no occupancy, third-party text marked untrusted.
- **A log event, span or metric:** FIRST its row in `docs/TELEMETRY.md` "3. Log events", "4. Spans" or "5. Metrics":
  exactly five cells, field names back-quoted or `-`, the level word as in the code; a `|` inside a cell silently
  drops the row. Then `src/haso_house/ports/telemetry.py`: the `LogEvent` member AND its `LOG_EVENTS` entry (`_info`,
  `_warning` or `_error` sets the level); a metric in `src/haso_house/ports/telemetry_metrics.py`. In
  `src/haso_house/ports/telemetry_fields.py`: an `ErrorEvent` member for an error-level event, and for a new field
  name a `FIELD_TYPES` entry plus its row in `docs/TELEMETRY.md` "Field and attribute types". By hand, no test asks:
  `docs/TELEMETRY.md` "Events worth an alert". Tests: `tests/meta/test_telemetry_doc.py` AND
  `tests/ports/test_telemetry_catalogue.py`; assert the emission with `RecordingTelemetry`.
- **A server setting:** `docs/CONTRACTS.md` "10. Server settings"; a field of `Settings` in
  `src/haso_mcp/config/models.py`, read ONLY under `src/haso_mcp/app/`. Test: `tests/routes_config/`.
- **A key of clients.yaml or policy.yaml:** `docs/CONTRACTS.md` "7. `clients.yaml`" or "8. `policy.yaml`"; the parser,
  `src/haso_house/keys/document.py` or `src/haso_house/policy/document.py`; `policy_hash` in
  `src/haso_house/policy/rules.py` MUST cover it; `examples/`, `tests/fixtures/` (`tests/meta/test_fixture_files.py`).
- **A policy or NEVER rule** (`docs/MAINTAINING.md` "A policy rule" tells four kinds apart). For every house:
  `BUILT_IN_NEVER` in `src/haso_house/domain/policy.py`. What a scope reaches, for acting AND reading: `covers` in
  `src/haso_house/domain/clients.py`; `areas: all` never covers an entity with no area, only a `shared` pin or a
  label does. A tier or a refusal: the steps of `src/haso_house/policy/engine.py`; its two entity caps: `EntityLimits`.
- **A service or a domain** (`docs/MAINTAINING.md` "A service, or a domain"; the contract is in `docs/CONTRACTS.md`
  "8. `policy.yaml`"). "The service table" is two things: `HouseService` in `src/haso_house/domain/services.py`, the
  frozen (domain, service) pairs a call can emit, and `_ROWS` in `src/haso_house/service_table.py`, from an action
  kind and a domain to a pair. The tier is chosen in ONE place: WITNESS, unless you argue the pair into
  `KEY_ALONE_SERVICES` of `src/haso_house/domain/policy.py`. A new domain also enters `SCOPE_DOMAINS`, which changes
  what clients.yaml accepts (`tests/keys/test_parse_clients.py` and `docs/CONTRACTS.md` "7. `clients.yaml`" name
  `switch` as refused). Pinned: `tests/domain/test_services.py`, `SUPPORTED` of
  `tests/policy_rules/test_service_table.py`. By hand, no test asks: the count in `README.md` and CONTRACTS section 8.
- **A Home Assistant request:** `src/haso_house/domain/ha_messages.py`; `src/haso_house/ha/commands/`; a role port in
  `src/haso_house/ports/ha.py`; `src/haso_house/ha/facades.py`; `src/haso_house/testing/fake_house.py` answers alike.
- **An announcement** is PULLED (`announce_from`): `AnnouncementPull`, `src/haso_house/usecases/announcements.py`.
- **A witness or household source** (`docs/MAINTAINING.md` "A witness source", "A household source"): a port, ONE
  adapter, ONE double, wired only in `src/haso_mcp/app/container.py` or `src/haso_mcp/app/household.py`. Every new
  port gets a double in `src/haso_house/testing/` and a row in `docs/ARCHITECTURE.md` "13. Test doubles".
- **A CLI command:** `described` in `parse` of `src/haso_mcp/app/cli.py` and a coroutine beside `_lint` (exit 0, 1
  or 2; standard output holds the answer only); tests in `tests/cli/`; the command table of `README.md`.
- **Elm Cottage** (`src/haso_house/testing/elm.py`): lights in five areas; scenes, scripts, players, thermostats,
  covers, a vacuum, most NEVER domains; `_add_siblings`: a lamp's `switch` twin, sensors, `update`, `button` (ONLY
  domains no action acts on: the reach list). Add to `_add_comfort` or `_add_never_and_witness` and `Elm`, or `furnish`.
- **An end-to-end scenario** in `tests/e2e/` (an attack: `tests/e2e/test_red_team.py`), with `tests/e2e/harness.py`:
  `async with open_cottage() as cottage`, `answer = await cottage.call(key, tool, arguments, claims=, mount=)`, then
  `answer.outcome` (status, reason), `answer.detail`, `cottage.state_of(entity_id)`, `cottage.records(kind)`.
- **The golden reach list:** after ANY change to policy, scopes, services or Elm Cottage run
  `tests/integration_core/test_key_alone_reach_golden.py`; when `tests/integration_core/golden/key_alone_reach.txt`
  moves, read the diff line by line and mark it **contract**. Nothing regenerates it, on purpose: edit it by hand
  from the failing diff; the oracle `WITHIN_REACH_OF_A_KEY` is a literal of that test. `reach` is two things:
  `KeyAloneReach` in `src/haso_house/policy/reach.py` (a verb with a value needs `_PROBE_VALUES`), and
  `haso-mcp reach`, which prints that list for a real house: reading it is the owner's acceptance test.

## 6. The gates that will fail you

- **500-line modules** (a file must read alone): `tests/meta/test_repository_rules.py::test_source_files_stay_small`
  says "split these modules". Split by responsibility; `src/haso_house/policy/engine.py` is close to the cap. Ruff
  also caps a function at complexity 10 and 40 statements (C901, PLR0912, PLR0915): extract a named pure function.
- **Import contracts** (they keep the security review small): `layers`, `core-is-transport-agnostic`,
  `usecases-see-ports-only`, `adapter-sees-ports-only`, `vendor-libraries-stay-in-their-adapter`,
  `test-doubles-stay-out-of-production`, `packages-are-imported-whole`. `lint-imports` prints BROKEN and the import:
  depend on a port and wire the class in `src/haso_mcp/app/container.py`; a new top-level module needs a place in
  `layers`. What imports cannot express is in `tests/meta/test_architecture_rules.py`.
- **Telemetry catalogue** (dashboards and alerts depend on the names): `TelemetryContractError` inside your test
  means an undeclared name, field or type. Declare it as section 5 says; never loosen the recorder.
- **Banned time APIs** (tests run on virtual time): ruff TID251 on `time.time`, `time.monotonic`, `time.sleep`,
  `asyncio.sleep`, `datetime.now`, in tests too. Take a `Clock` (`src/haso_house/ports/clock.py`: `now`, `sleep`,
  `wait_at_most`); a test uses `FakeClock` and `clock.advance(...)`. A test that hangs is waiting on real time.
- **Hermetic, socket-free tests:** warnings are errors, and so is an unregistered marker. A test that needs a socket is
  marked `live` (`--run-live`), one that needs an optional extra `requires_extra("module")`: `tests/conftest.py`.
- **90 % branch coverage** (`fail_under` in `pyproject.toml`): "Required test coverage of 90.0% not reached". Test the
  failure paths of what you added; do not reach for `pragma: no cover`.
- **Repository hygiene** (`tests/meta/test_repository_rules.py`): no path of a developer's machine, no key, token or
  private network address in any text file, no `utils.py` or `helpers.py`. Use Elm Cottage and `homeassistant.local`.
- **Docstrings:** ruff `D`, Google style, on everything public in `src/`, saying what it is FOR; every `__init__.py`
  has a paragraph of at least twenty words and lists what it re-exports in `__all__`.
- **CHANGELOG and UNVERIFIED:** no test checks either. A behaviour change an operator would notice gets a line, a
  changed contract a line marked **contract**; within a contract version, changes are additive only. UNVERIFIED, in
  capitals, means exercised only against the in-memory doubles, never the real thing (a real Home Assistant, a pressed
  button, a mailbox, a socket, CI): write it in that line and under the README's status heading, and remove it only
  after a real run, saying what was run. Commits: `docs/ENGINEERING.md` "10. Commits and changes".

## 7. Invariants you never weaken to make something pass

If a test of these files goes red, the code is wrong, not the test. `ha.voice.blocked` or `executor.forged_approval`
in a log is a security bug: never "fix" it by relaxing the facade.

- NEVER is refused for every client, by the engine AND again by `VoiceHa`; more entities than policy's cap (12) are
  refused, never trimmed: `tests/policy_engine/test_order_and_never.py`, `tests/ha_facades/test_voice_refusals.py`.
- The frozen service table, which no call data can widen: `tests/domain/test_services.py`.
- What a key can do alone is a REVIEWED list: `tests/integration_core/test_key_alone_reach_golden.py`.
- Only the policy engine mints an approval, a client's own yes never opens the WITNESS tier, and evidence is what the
  SERVER observed: `tests/domain/test_approved.py`, `tests/meta/test_architecture_rules.py`.
- A confirmation is single use, and out of scope looks byte for byte like absent: `tests/e2e/test_red_team.py`.
- The decision is audited before anything runs: `tests/usecases_actuation/test_first_round_order.py`.
- Loopback only, and the token is never a setting: `tests/routes_config/test_settings_model.py`.
- No log field, attribute or label holds an entity id or what somebody said: `tests/e2e/test_telemetry.py`. The
  operator mount cannot act: `tests/e2e/test_tiers.py`.

## 8. Read before you touch

- A status, a reason or a spoken answer: `docs/CONTRACTS.md` "1. The ToolEnvelope", "Reason codes"; an error answer:
  `docs/CONTRACTS.md` "11. Which failures are HTTP"; taint and challenges: `docs/CONTRACTS.md` "2. Turn claims",
  "5. The confirmation protocol"; an audit field: `docs/CONTRACTS.md` "9. The audit record".
- Anything that could lower a tier or widen a reach: `docs/ARCHITECTURE.md` "12. Threat model, in brief".
- A symptom, or a feature that seems to be missing: `docs/MAINTAINING.md` "3. Where to look when something breaks",
  "5. What is deliberately not built". `docs/RUNBOOK.md` is for whoever operates a server, not for code changes.
- The adapter (`src/haso_mcp/`), an MCP client or `tests/e2e/`: the MCP SDK 2.x, protocol `2026-07-28` and `httpx2`
  are not what you remember. Before any SDK code: `docs/ENGINEERING.md` "Where the libraries differ".
