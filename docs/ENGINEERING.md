# Engineering standard

This project is meant to be read, shared and maintained by people who did not write it. Every rule below
exists to keep a file understandable on its own. CI enforces the ones a machine can check.

## 1. One responsibility per module

- A module does one thing and its name says what. If you need "and" to describe it, split it.
- A source file stays under 300 lines; a function under 40; a class under 200. `tests/meta` fails the build
  when a source file passes 400 lines.
- A class has one reason to change. Parsing, deciding, doing and reporting are four different jobs.
- No "utils", "helpers", "common" or "manager" modules. Put the function next to the thing it serves, or
  give it a real name.

## 2. Ports and adapters

- Anything that talks to the outside world (network, disk, clock, randomness, hardware, a vendor SDK) sits
  behind a port: a `typing.Protocol` or an ABC defined in the package that *uses* it.
- A port earns its place by having at least two implementations, or one implementation plus a fake used by
  tests. No speculative interfaces.
- Vendor SDK types never cross a port. Adapters translate to and from this project's own dataclasses.
- Dependencies are passed in through constructors. No module-level singletons, no service locators, no
  import-time side effects. There is exactly one composition root (`app/`), and it is the only place that
  knows every concrete class.
- Time comes from an injected `Clock`. `time.time()`, `datetime.now()` and `asyncio.sleep()` are banned
  outside adapters so that tests run on virtual time.

## 3. Layering

Imports point inwards. `import-linter` enforces the contracts in `pyproject.toml`; the package map in
`docs/ARCHITECTURE.md` shows the layers. A lower layer never imports a higher one, and sibling adapters never
import each other.

## 4. Types and data

- `pyright --strict` passes with no ignores that lack a reason on the same line.
- Data that crosses a boundary is a frozen dataclass or a pydantic model, never a bare `dict`.
- Configuration is validated once at start-up into typed models. Code below the composition root never reads
  environment variables or files for configuration.
- Public functions and classes have a docstring that says what the thing is for, not how it works. Google
  style. Comments explain *why*; the code explains *what*.
- Errors are specific exception classes defined next to the port that raises them. No bare `except`, no
  swallowing: handle it, translate it, or let it rise.

## 5. Async

- One event loop. Blocking calls run in an executor behind an adapter.
- Every task has an owner that awaits or cancels it. No fire-and-forget `create_task`.
- Every network call has a timeout. Every retry has a limit and a backoff.
- Cancellation is a normal outcome: clean up in `finally`, never catch `CancelledError` and continue.

## 6. Structured logging

- `structlog`, JSON lines in production, key-value console output in development.
- An event name is a stable, dotted, lower-case identifier (`policy.decision`, `ha.reconnect`), never a
  sentence. Everything variable goes in fields.
- Context is bound once and inherited: `client_id`, `request_id`, and the identifiers listed in
  `docs/TELEMETRY.md`. Do not re-pass them to every call.
- Levels: `debug` for developers, `info` for state changes an operator wants in a timeline, `warning` for
  something degraded that recovered, `error` for something that failed and needs a human.
- Never log secrets, tokens, audio, or free text a person said or that came from a third party. The redaction
  processor is a backstop, not a licence. Personal content is only logged at `debug` when the explicit
  `log_content` setting is on.

## 7. Telemetry

- Every unit of work a user would notice is a span; every decision is a counter; every wait is a histogram.
  Names and attributes are fixed in `docs/TELEMETRY.md`; adding one means adding it there.
- Code emits through the `Telemetry` port. Tests use the recording implementation and assert on what was
  emitted: if a stage can fail silently, that is a missing test.
- Telemetry must never break the work it observes: exporters fail open and are time-bounded.

## 8. Tests

- Tests are hermetic: no network, no real clock, no real hardware, no real house. Fakes live in
  `tests/fakes` or next to the port as `fake.py` when other packages need them.
- A test name states the behaviour: `test_never_tier_is_refused_even_when_client_scope_allows_it`.
- Coverage of new code is at least 90 %, and branch coverage counts. Coverage is a floor, not a goal: test
  behaviour and failure paths, not lines.
- Anything security-relevant has a test that fails closed: remove the rule and the test must go red.
- Tests that need an optional extra or real hardware are marked and skipped by default.

## 9. Dependencies

- Add a dependency only when it removes more code and risk than it adds. Pin lower bounds, not exact
  versions, in `pyproject.toml`.
- Optional capabilities are extras with guarded imports and a clear error that names the extra to install.
- No vendored models or binaries. Anything downloaded at install or run time is fetched by checksum.

## 10. Commits and changes

- Small commits with an imperative subject that says what changed and why it matters.
- A behaviour change comes with its test and, where an operator would notice, a `CHANGELOG.md` line.
- A change to a public contract (a tool schema, a config key, a log event name, a metric name) is called out
  in the changelog as such.
