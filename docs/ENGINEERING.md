# Engineering standard

This project is meant to be read, shared and maintained by people who did not write it. Every rule below exists to
keep a file understandable on its own. CI enforces the rules a machine can check. The commands that run those checks
are in `AGENTS.md` section 2.

## 1. One responsibility, in as few files as the design allows

People maintain this project. They should be able to hold its package map in their head, and find things by guessing
the file name.

- **A function does one thing** and hands a typed result to the next one. A class has one reason to change.
  Parsing, deciding, doing and reporting are different jobs.
- **A MODULE is a cohesive responsibility, not a class.** Several small classes and functions that serve one
  responsibility live in one file. Do not create a file for a single small class, a single constant table or a
  single helper; put it next to what uses it. A package directory normally has three to seven modules.
- **Size.** Aim for modules of roughly 100 to 400 lines. `tests/meta` fails the build above 500. Split a module when
  it has two responsibilities, never merely because it is long. Merge modules that are always read together.
- **A small public surface.** Every package directory's `__init__.py` exports the few names other packages may use
  (`__all__`). Everything else is internal. Other packages import from the package, never from its inner modules.
  So the inside can be reorganised without touching anyone else.
- **Real names.** No "utils", "helpers", "common" or "manager" modules. Give the code a real name and a real home.
- **No building for a future that has not arrived:** no layer that only forwards, no interface with one
  implementation and no test double, no option nobody sets, no extension point nobody uses.

## 2. Ports and adapters

A port is the interface the core uses to reach the outside world. An adapter is the code that implements it.

- Anything that talks to the outside world (network, disk, clock, randomness, hardware, a vendor SDK) sits behind a
  port: a `typing.Protocol` or an ABC defined in the package that *uses* it.
- A port earns its place by having at least two implementations, or one implementation plus a fake used by tests.
  No speculative interfaces.
- Vendor SDK types never cross a port. Adapters translate to and from this project's own dataclasses.
- Dependencies are passed in through constructors. No module-level singletons, no service locators, no import-time
  side effects.
- There is exactly one composition root (`app/`). It is the only place that knows every concrete class.
- Time comes from an injected `Clock`, so that tests run on virtual time. `time.time()`, `time.monotonic()`,
  `time.sleep()`, `asyncio.sleep()`, `datetime.now()` and `datetime.utcnow()` are banned outside the two clock
  adapters, in tests too (ruff `TID251`).

## 3. Layering

Imports point inwards. A lower layer never imports a higher one, and sibling adapters never import each other. The
package map in `docs/ARCHITECTURE.md` shows the layers.

`import-linter` (`uv run lint-imports`) enforces eight contracts in `pyproject.toml`:

| Contract | What it forbids |
|---|---|
| `layers` | an import that points outwards: domain < ports < core modules < use cases < adapter < app |
| `core-is-transport-agnostic` | `haso_house` importing the MCP SDK or a web framework |
| `usecases-see-ports-only` | a use case importing a concrete core module |
| `adapter-sees-ports-only` | `haso_mcp`, outside the composition root, importing more of `haso_house` than the domain and the ports |
| `vendor-libraries-stay-in-their-adapter` | `websockets` outside `haso_house.ha`; structlog, OpenTelemetry and Prometheus outside `haso_house.telemetry` |
| `test-doubles-stay-out-of-production` | anything but tests importing `haso_house.testing` or the household fakes |
| `nothing-imports-the-demo` | the server importing `haso_demo`, which sits on top and may use the test doubles |
| `packages-are-imported-whole` | anyone but a package itself importing its inner modules |

What imports alone cannot express (who may CALL what, where command strings may live) is a meta-test in
`tests/meta`.

## 4. Types and data

- `pyright --strict` passes, with no ignore that lacks a reason on the same line.
- Data that crosses a boundary is a frozen dataclass or a pydantic model, never a bare `dict`.
- Configuration is validated once, at start-up, into typed models. Code below the composition root never reads
  environment variables or files for configuration.
- Public functions and classes have a docstring, in Google style. It says what the thing is for, not how it works.
  Comments explain *why*; the code explains *what*.
- Errors are specific exception classes, defined next to the port that raises them. No bare `except`, and no
  swallowing: handle it, translate it, or let it rise.

## 5. Async

- One event loop. Blocking calls run in an executor, behind an adapter.
- Every task has an owner that awaits or cancels it. No fire-and-forget `create_task`.
- Every network call has a timeout. Every retry has a limit and a backoff.
- Cancellation is a normal outcome. Clean up in `finally`; never catch `CancelledError` and continue.

## 6. Structured logging

Logs are for operators who read them without the code at hand. These rules keep them stable and safe.

- `structlog`: JSON lines in production, key-value console output in development.
- An event name is a stable, dotted, lower-case identifier (`policy.decision`, `ha.link.down`), never a sentence.
  Everything variable goes in fields.
- Context is bound once and inherited: `client_id`, `request_id`, and the identifiers listed in `docs/TELEMETRY.md`.
  Do not re-pass them to every call.
- Levels:
  - `debug`: for developers;
  - `info`: a state change an operator wants in a timeline;
  - `warning`: something degraded that recovered;
  - `error`: something that failed and needs a human.
- Never log secrets, tokens, audio, or free text that a person said or that came from a third party. The redaction
  processor is a backstop, not a licence.

## 7. Telemetry

`docs/TELEMETRY.md` is the catalogue of every name. These are the rules for adding to it.

- Every unit of work a user would notice is a span. Every decision is a counter. Every wait is a histogram.
- Names and attributes are fixed in `docs/TELEMETRY.md`. Adding one means adding it there.
- A metric label is a closed enum or a bool, nothing else. No metric names a client or counts confirmations:
  `/metrics` needs no key (`docs/TELEMETRY.md` section 5).
- Code emits through the `Telemetry` port. Tests use the recording implementation and assert on what was emitted.
  If a stage can fail silently, that is a missing test.
- Telemetry must never break the work it observes: exporters fail open and are time-bounded.

## 8. Tests

- Tests are hermetic: no network, no real clock, no real hardware, no real house.
- The doubles other packages need live in `src/haso_house/testing/`. A stand-in with a single consumer stays in that
  package's tests.
- A test name states the behaviour: `test_never_tier_is_refused_even_when_client_scope_allows_it`.
- Coverage of new code is at least 90 %, and branch coverage counts. Coverage is a floor, not a goal: test behaviour
  and failure paths, not lines.
- Anything security-relevant has a test that fails closed: remove the rule, and the test must go red.
- Tests that need an optional extra or a real service are marked, and skipped by default.

## 9. Dependencies

Every dependency is code you did not review. Add one only when it pays for itself.

- Add a dependency only when it removes more code and risk than it adds.
- Pin lower bounds, not exact versions, in `pyproject.toml`. `uv.lock` is committed and pins the exact versions that
  CI and a deployment install; CI installs with `uv sync --locked --all-groups`.
- The one upper bound is the MCP SDK, capped to the minor version tested (`mcp>=2.3,<2.4`). The adapter imports SDK
  internals and leans on its bearer, scope, Origin and state-seal checks, including part of authentication
  (`docs/ARCHITECTURE.md` section 2). So a new version is adopted deliberately, with `tests/e2e` green, not resolved
  by accident. Before raising the cap, run `tests/e2e` on the new version and read its auth changelog.
- Optional capabilities are extras with guarded imports, and a clear error that names the extra to install.
- No vendored models or binaries. Nothing is downloaded at install or run time beyond the Python packages of
  `pyproject.toml`.

### Where the libraries differ from what you may remember

Read this before writing code against the MCP SDK, in `src/haso_mcp/` or in `tests/e2e/`. `pyproject.toml` asks for
pydantic 2, and for pytest 8 or newer with pytest-asyncio 1.

- **No FastMCP.** MCP SDK 2.x has no `mcp.server.fastmcp`; its high-level class is `MCPServer`. Every mount here is
  the low-level `mcp.server.Server`. Handlers are constructor keywords (`on_call_tool=`) of the form
  `async (ctx, params)`.
- **No session.** Protocol `2026-07-28` has no `initialize`, no session and no ping. A server cannot send a request
  to a client. A question travels in `types.InputRequiredResult`, and the client retries the SAME call with
  `input_responses`.
- **No single use.** The SDK seals `request_state` to principal, tool and argument digest, but enforces NO single
  use: the challenge ledger is the only authority. The low-level `Server` installs no state boundary;
  `src/haso_mcp/confirmation.py` does.
- **Two spellings.** Python attributes are snake_case (`input_schema`, `structured_content`, `is_error`); the wire is
  camelCase. A middleware's `call_next` returns the wire dict, and `ctx.params` is raw and unvalidated.
- **`httpx2`, not `httpx`.** `streamable_http_client(url, http_client=...)` takes no headers: give it an
  `httpx2.AsyncClient` that carries `Authorization`. `httpx2.ASGITransport` runs no lifespan and buffers a whole
  response. So a long-poll starts as a task (`begin` in `tests/e2e/harness.py`).
- **No `outputSchema`.** A client re-validates structured content against an `outputSchema`, so no tool publishes
  one.
- **Two `Client`s.** `haso_house.domain.Client` is a principal. `mcp.Client` is the SDK's, used in tests only.

## 10. Commits and changes

- Small commits, with an imperative subject that says what changed and why it matters.
- A behaviour change comes with its test. Where an operator would notice it, it also gets a `CHANGELOG.md` line.
- A change to a public contract (a tool schema, a config key, a log event name, a metric name) is called out in the
  changelog as such.

## 11. Handing over to the next person

The next maintainer should be able to work without asking you anything.

- The README gets a stranger running in five minutes.
- `docs/ARCHITECTURE.md` explains the shape in one sitting.
- `docs/MAINTAINING.md` answers the questions a maintainer actually has:
  - how a request flows through the code, with file names;
  - how to add the common things (a tool, a policy rule, a witness source);
  - where to look when something breaks (which log events, which spans, which metrics);
  - how to run and debug the tests;
  - what is deliberately not built.
- Every stage hands the next one a typed value, logs one structured event about what it decided, and records one
  span around the work. If you can follow the log of a request from start to finish without reading the code, the
  hand-overs are clean.
- Prefer boring, well-known Python. If a construct needs a paragraph to explain, find a simpler one.
