# Working on haso-mcp: read this first

The map, the commands and the gates, for a coding agent or a contributor in a hurry. It routes into the documents and
never repeats them. A quoted "title" is how a heading BEGINS: search for those words, not for a whole line.
`tests/meta/test_agents_guide.py` fails when a path, test, heading, command or code name written here is gone.

## 1. What this is

A policy-enforcing Model Context Protocol server in front of Home Assistant. Every client (voice node, operator
tool) has its own revocable key with scopes; the server alone holds the Home Assistant credential, decides on
RESOLVED entities (tiers KEY_ALONE, WITNESS, NEVER), verifies confirmations itself and audits every call.

It is NOT a voice assistant (no language model, no audio), NOT a general Home Assistant API (actuation can emit only
a frozen table of 19 services) and NOT a network service: loopback only, no TLS, one worker. A person's phone asks
through a node on this machine (`docs/SECURITY-MODEL.md`). Status: alpha; what never met the real world: `README.md`
"Status: alpha, and what is not verified yet". Diagrams, and what an OWNER edits for each wish: `docs/walkthrough.html`.

## 2. Set-up and commands

| Command | What it does |
|---|---|
| `uv sync --all-groups` | once: every dev tool in .venv (Python 3.12 or newer); X is then `uv run X` |
| `make check` | what CI runs: the five below, in this order, STOPPING at the first that fails |
| `uv run ruff check .` | lint: docstrings, complexity, banned time APIs, no print, no relative import |
| `uv run ruff format --check .` | formatting, line length 100; `uv run ruff format .` fixes it |
| `uv run pyright` | strict, over src/ and tests/ |
| `uv run lint-imports` | the 8 import contracts of pyproject.toml |
| `uv run pytest --cov --cov-report=term-missing` | all of tests/, with the 90 % branch-coverage floor |
| `uv run pytest tests/policy_engine -q` | ONE directory, in seconds; `path::name` runs one test |
| `uv run pytest tests/e2e -q` | the REAL server (gate, keys, policy, SDK) in memory, no Home Assistant |

`--cov` is not a default, so a partial run never trips the coverage floor; two runs at once need a `COVERAGE_FILE` each.
Run your module's test directory first (the last column of section 3: the directories are GROUPINGS, not mirrors of the
module path), then `tests/meta`, and `make check` once at the end.

Without a house: `uv run haso-mcp-demo tour` (or `serve`), Elm Cottage behind the real server; a client's view in
`tests/e2e/`, start-up in `tests/app/`. `haso-mcp serve`, `init`, `lint`, `reach` and `policy-explain` need a house.

## 3. The map

| Directory | Owns | Open first | Under `tests/` |
|---|---|---|---|
| `src/haso_house/` | modules: executor, mirror, resolver, ledgers, audit, outbox, scenes | `executor.py` | below |
| `src/haso_house/domain/` | frozen values, enums, the NEVER list, the service table; no I/O | `calls.py` | `domain` |
| `src/haso_house/ports/` | ports (`typing.Protocol`), the telemetry catalogue | `application.py` | `ports`, `clock` |
| `src/haso_house/usecases/` | admit, ONE actuation path, reads, operator | `actuation.py`, `reads.py` | `usecases_*` |
| `src/haso_house/policy/` | the engine (the only minter), rules, policy.yaml, reach | `engine.py` | `policy_*` |
| `src/haso_house/ha/` | the ONE Home Assistant connection, its ten facades | `facades.py` | `ha_facades`, `ha_link` |
| `src/haso_house/ha/commands/` | the ONLY Home Assistant command strings | `requests.py` | `ha_link` |
| `src/haso_house/fast_path/` | from a sentence to a plan, executing nothing | `planner.py` | `fast_path` |
| `src/haso_house/keys/` | the clients.yaml parser, the key registry and its memory, keygen | `registry.py` | `keys` |
| `src/haso_house/household/` | calendar, notes, mail, to-do, phone, speech; all optional | `service.py` | `household` |
| `src/haso_house/telemetry/` | the production `Telemetry`: logs, traces, metrics | `facade.py` | `telemetry` |
| `src/haso_house/testing/` | shared doubles and Elm Cottage; for tests and the demo only | `elm.py` | `testing` |
| `src/haso_mcp/` | the adapter: gate, auth, arguments, a server per mount | `voice_server.py` | `mcp_*`, `http_gate` |
| `src/haso_mcp/app/` | the ONE composition root, and the `haso-mcp` command | `container.py` | `app`, `cli` |
| `src/haso_mcp/config/` | the settings model and its loader (`HASO_MCP_*`) | `models.py` | `routes_config` |
| `src/haso_demo/` | the demo command: Elm Cottage behind the real server, and a tour | `tour.py` | `demo` |

One line per MODULE, each with its test directory: `docs/ARCHITECTURE.md` "3. Package map". The single modules are
tested in `tests/executor`, `tests/house_model_resolver`, `tests/challenges_witness`, `tests/audit_log`, `tests/outbox`
and `tests/agent_scenes` (with the scenes in force); `taint.py`, `ratelimit.py` and admission in
`tests/admission_limits`; `service_table.py` in `tests/policy_rules`; `routes.py` in `tests/routes_config`. Across
packages: `tests/integration_core` (the core wired, no protocol), `tests/e2e` (the real server), `tests/release_docs`
(`examples/`, `deploy/`, CI), `tests/meta`, `tests/fixtures`.

## 4. How a request flows

Every stage with its log events and spans, and every other entry point: `docs/MAINTAINING.md` "1. How a request flows".

1. Every call: `src/haso_mcp/gate.py` (ahead of SDK parsing), `src/haso_mcp/auth.py` (key to principal, visible tools),
   the mount's server, `src/haso_mcp/arguments.py` (a typed request), `src/haso_house/usecases/admission.py`: kind,
   suspension, scope, rate; it concludes every call and audits all but a good hello or outbox read. Taint comes LATER.
2. A read: `ReadService` in `src/haso_house/usecases/reads.py` filters with `PolicyDecider.readable` (inside a scope
   and not NEVER) BEFORE it searches. NO ORACLE: a named id the caller may not read gets `no_match`, exactly as an
   absent one does (`_answered`). Out go ids, names, states and units, never the raw `EntityState.attributes`.
3. An actuation: `src/haso_house/usecases/actuation.py`, the ONE path: resolve on one snapshot (never truncating),
   decide in `src/haso_house/policy/engine.py`, write the DECISION audit record BEFORE anything runs, confirm when
   owed (`src/haso_house/challenges.py`, `src/haso_house/witness.py`, a retry of the call), run in
   `src/haso_house/executor.py`: one call per entity, and `VoiceHa` re-checks NEVER on its own.
4. `src/haso_mcp/envelope.py`: the answer is a `ToolEnvelope`; a refusal is a normal result, not an MCP error.
5. The audit trail is `audit.jsonl` in `data_dir`: the record is `AuditRecord` in `src/haso_house/domain/audit.py`,
   the writer and its allow-list `src/haso_house/audit.py`, pinned by `tests/audit_log/test_line_contents.py`.

## 5. To do X, touch Y

A name a client, an operator or a dashboard can see is a contract: write the document FIRST and give the change a
`CHANGELOG.md` line marked **contract**. The full recipes: `docs/MAINTAINING.md` "2. How to add the common things".

- **A tool** (`docs/MAINTAINING.md` "A tool"). Copy `find` for a read over the caller's scope, `weather` for a read
  of ONE entity the owner names (it takes the policy.yaml bullet below too), `act` only to change the house.
  `docs/CONTRACTS.md` "3. Tools"; `EntryPoint` and `_SPECS` in `src/haso_house/domain/calls.py`; a frozen request
  dataclass in `src/haso_house/domain/`, exported in its `__all__`; a method in `src/haso_house/ports/application.py`;
  the use case (`CallGuard.admit` first, `CallGuard.conclude` last; a NEW use-case class is wired as `wire_weather`
  in `src/haso_mcp/app/weather.py` is); `src/haso_mcp/schemas.py`, `src/haso_mcp/descriptions.py`,
  `src/haso_mcp/arguments.py`, `_routes` of the mount's server. First to fail: `tests/mcp_plumbing/test_schemas.py`
  (the schema in CONTRACTS, word for word) and `tests/meta/test_walkthrough.py` (the number of tools on
  `docs/walkthrough.html`). Then `PARSERS` and `DOCUMENTED` of `tests/mcp_plumbing/documented_calls.py`, and search
  `tests/` for the sibling (`"find"`, `EntryPoint.FIND`): each pinned list that names it needs yours, among them
  `tests/domain/test_entry_points_and_scopes.py`, `tests/mcp_servers/test_tool_visibility.py`, `VALID` of
  `tests/mcp_servers/harness.py`, the stubs of `tests/mcp_servers/stubs.py`, `IN_A_TURN` of `tests/e2e/harness.py`.
- **An operator diagnostic** (`docs/MAINTAINING.md` "An operator diagnostic"): EVERY value leaves through
  `src/haso_house/usecases/redaction.py`: `ATTRIBUTE_ALLOW_LIST`, no occupancy, third-party text marked untrusted.
- **A log event, span or metric:** FIRST its row in `docs/TELEMETRY.md` "3. Log events", "4. Spans" or "5. Metrics"
  (the steps are at the top of that document), then the catalogue, `src/haso_house/ports/telemetry.py` and its two
  neighbours. Tests: `tests/meta/test_telemetry_doc.py` AND `tests/ports/test_telemetry_catalogue.py`.
- **A server setting:** `docs/CONTRACTS.md` "10. Server settings"; a field of `Settings` in
  `src/haso_mcp/config/models.py`, read ONLY under `src/haso_mcp/app/`. Test: `tests/routes_config/`.
- **A key of clients.yaml or policy.yaml:** `docs/CONTRACTS.md` "7. `clients.yaml`" or "8. `policy.yaml`"; the parser,
  `src/haso_house/keys/document.py` or `src/haso_house/policy/document.py`; `examples/`, `tests/fixtures/`
  (`tests/meta/test_fixture_files.py`). A client's key that changes what a request MAY DO enters `policy_hash` in
  `src/haso_house/policy/rules.py` (of policy.yaml only `serial`, `limits`, `weather`): raise `_FORMAT`, then the pinned
  digest and `WHAT_A_DECISION_DEPENDS_ON` of `tests/policy_rules/test_rules.py` (`docs/MAINTAINING.md` "A policy rule").
- **A rate limit:** per client, `limits` under a client of clients.yaml: `ClientLimits` in
  `src/haso_house/domain/clients.py`, charged in `src/haso_house/usecases/admission.py`, counted in
  `src/haso_house/ratelimit.py`. NOT policy.yaml `limits` (the entity caps), NOT HTTP 429 (`src/haso_mcp/gate.py`).
- **A policy or NEVER rule** (`docs/MAINTAINING.md` "A policy rule" tells four kinds apart). For every house:
  `BUILT_IN_NEVER` in `src/haso_house/domain/policy.py`. What a scope reaches, for acting AND reading: `covers` in
  `src/haso_house/domain/clients.py`; `areas: all` never covers an entity with no area, only a `shared` pin or a
  label does. A tier or a refusal: the steps of `src/haso_house/policy/engine.py`; its two entity caps: `EntityLimits`.
- **A service or a domain** (`docs/MAINTAINING.md` "A service, or a domain"; the contract is in `docs/CONTRACTS.md`
  "8. `policy.yaml`"). "The service table" is two things: `HouseService` in `src/haso_house/domain/services.py`, the
  frozen (domain, service) pairs ACTUATION can emit, and `_ROWS` in `src/haso_house/service_table.py`, from an action
  kind and a domain to a pair. Seven more calls (calendar, weather, to-do, notify, speech) are written by the codec,
  `src/haso_house/ha/commands/`, pinned as a SET in `tests/domain/test_services.py`. The tier is chosen
  in ONE place: WITNESS, unless you argue the pair into `KEY_ALONE_SERVICES` of `src/haso_house/domain/policy.py`. A
  new domain also enters `SCOPE_DOMAINS`, so clients.yaml accepts it (`tests/keys/test_parse_clients.py`). Pinned:
  `tests/domain/test_services.py`, `SUPPORTED` of `tests/policy_rules/test_service_table.py`.
- **A Home Assistant request:** `src/haso_house/domain/ha_messages.py`; `src/haso_house/ha/commands/`; a role port in
  `src/haso_house/ports/ha.py`; `src/haso_house/ha/facades.py`; `src/haso_house/testing/fake_house.py` answers alike.
- **An announcement** is PULLED (`announce_from`): `AnnouncementPull`, `src/haso_house/usecases/announcements.py`.
- **A witness or household source** (`docs/MAINTAINING.md` "A witness source", "A household source"): a port, ONE
  adapter, wired only under `src/haso_mcp/app/`, ONE double and its row in `docs/ARCHITECTURE.md` "13. Test doubles".
- **A CLI command:** `described` in `parse` of `src/haso_mcp/app/cli.py` and a coroutine beside `_lint` (exit 0, 1
  or 2; standard output holds the answer only); tests in `tests/cli/`; the command table of `README.md`.
- **CI or the five checks:** `.github/workflows/ci.yml` and the `Makefile` are held equal (job `checks`, five steps)
  by `tests/release_docs/test_release_files.py::test_make_check_runs_exactly_what_ci_runs`, the walkthrough's count
  by `tests/meta/test_walkthrough.py`. What CI runs when, and what else states the checks: `docs/MAINTAINING.md` "4.".
- **Elm Cottage**, the test house (`src/haso_house/testing/elm.py`): add an entity to `_add_comfort`,
  `_add_never_and_witness` or `_add_siblings` (ONLY domains no action acts on: the reach list) and to `Elm`.
- **An end-to-end scenario** in `tests/e2e/` (an attack: `tests/e2e/test_red_team.py`), with `tests/e2e/harness.py`:
  `async with open_cottage() as cottage`, `answer = await cottage.call(key, tool, arguments, claims=, mount=)`, then
  `answer.outcome` (status, reason), `answer.detail`, `cottage.state_of(entity_id)`, `cottage.records(kind)`.
- **The golden reach list:** after ANY change to policy, scopes, services or Elm Cottage run
  `tests/integration_core/test_key_alone_reach_golden.py`; when `tests/integration_core/golden/key_alone_reach.txt`
  moves, read the diff line by line, edit it by hand (nothing regenerates it, on purpose) and mark it **contract**.

## 6. The gates that will fail you

- **500-line modules** (a file must read alone): `tests/meta/test_repository_rules.py::test_source_files_stay_small`
  says "split these modules"; what you add to a long module goes into a module of its own.
- **Import contracts:** `layers`, `core-is-transport-agnostic`, `usecases-see-ports-only`, `adapter-sees-ports-only`,
  `vendor-libraries-stay-in-their-adapter`, `test-doubles-stay-out-of-production`, `nothing-imports-the-demo`,
  `packages-are-imported-whole`. `lint-imports` prints BROKEN and the import: depend on a port and wire the class
  under `src/haso_mcp/app/`; a new top-level module needs a place in `layers`. What imports cannot express:
  `tests/meta/test_architecture_rules.py`.
- **Telemetry catalogue:** `TelemetryContractError` in a test is an undeclared name, field or type: section 5.
- **Banned time APIs** (tests run on virtual time): ruff TID251 on `time.time`, `time.monotonic`, `time.sleep`,
  `asyncio.sleep`, `datetime.now`, in tests too. Take a `Clock` (`src/haso_house/ports/clock.py`: `now`, `sleep`,
  `wait_at_most`); a test uses `FakeClock` and `clock.advance(...)`. A test that hangs is waiting on real time.
- **Hermetic, socket-free tests:** warnings are errors, and so is an unregistered marker. A test that needs a socket is
  marked `live` (`--run-live`), one that needs an optional extra `requires_extra("module")`: `tests/conftest.py`.
- **90 % branch coverage** (`fail_under` in `pyproject.toml`): test the failure paths you added, no `pragma: no cover`.
- **Repository hygiene** (`tests/meta/test_repository_rules.py`): no path of a developer's machine, no key, token or
  private network address in any text file git tracks. Use Elm Cottage and `homeassistant.local`.
- **Docstrings:** ruff `D`, Google style, on all that is public in `src/`; `__all__` of an `__init__.py` lists it.
- **CHANGELOG and UNVERIFIED:** no test checks either. A behaviour change an operator would notice gets a line, a
  changed contract a line marked **contract**; within a contract version, changes are additive only. UNVERIFIED
  means run only against the doubles, never the real thing: write it in that line and under the README's status
  heading, and remove it only after a real run. Commits: `docs/ENGINEERING.md` "10. Commits and changes".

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
  operator mount cannot act: `tests/e2e/test_tiers.py`. One posture everywhere: `tests/release_docs/test_posture.py`.

## 8. Read before you touch

- A status, a reason or a spoken answer: `docs/CONTRACTS.md` "1. The ToolEnvelope", "Reason codes"; an error answer:
  `docs/CONTRACTS.md` "11. Which failures are HTTP"; taint and challenges: `docs/CONTRACTS.md` "2. Turn claims",
  "5. The confirmation protocol"; an audit field, and what is never recorded: `docs/CONTRACTS.md` "9. The audit record".
- Anything that could lower a tier or widen a reach: `docs/ARCHITECTURE.md` "12. Threat model, in brief".
- A symptom (a refusal, `witness_required` where an action was expected, `rate_limited`) or a feature that seems
  missing: `docs/MAINTAINING.md` "3. Where to look when something breaks", "5. What is deliberately not built". The
  first says what an owner changes for each rule `haso-mcp policy-explain` names; for a cover nothing, it is code.
- `docs/RUNBOOK.md` is for whoever operates a server, not for code changes.
- The adapter (`src/haso_mcp/`), an MCP client or `tests/e2e/`: the MCP SDK 2.x, protocol `2026-07-28` and `httpx2`
  are not what you remember. Before any SDK code: `docs/ENGINEERING.md` "Where the libraries differ".
