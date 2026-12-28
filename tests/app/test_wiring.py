"""How the container wires the graph: the parts of the security design that are wiring.

The container's collaborators are spied on where the container looks them up (its own module
namespace, or the `ha` and `usecases` packages it names them through), so every assertion here
is about what the REAL constructors were handed.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import logging
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from haso_house.domain import (
    ApprovalMinter,
    ApprovalSeal,
    AuditedTargets,
    Mount,
    SealAlreadyClaimedError,
    SpokenForms,
)
from haso_house.ports import ConfigSource, LogEvent
from haso_house.telemetry import OtlpExtraMissingError
from haso_house.testing import elm_policy
from haso_mcp.app import container as container_module
from haso_mcp.app import core as core_module
from haso_mcp.app import startup as startup_module
from haso_mcp.app.container import Container, Overrides
from haso_mcp.asgi import NonLoopbackBindError
from haso_mcp.config import ConfigError
from tests.app.harness import Elm, elm_settings

SRC = Path(__file__).resolve().parents[2] / "src"
MARKER = "zx-marker-of-a-body"


class Spy:
    """Stands in for one name of the container module; remembers each call and its result."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
        places = (
            container_module,
            core_module,
            startup_module,
            container_module.ha,
            container_module.usecases,
        )
        owner = next(place for place in places if hasattr(place, name))
        self._real: Callable[..., Any] = getattr(owner, name)
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any], Any]] = []
        monkeypatch.setattr(owner, name, self)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        result = self._real(*args, **kwargs)
        self.calls.append((args, kwargs, result))
        return result

    @property
    def only(self) -> tuple[tuple[Any, ...], dict[str, Any], Any]:
        (call,) = self.calls
        return call


def test_engine_and_facade_share_one_never_list_and_one_audited_list(
    elm: Elm, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, facade = Spy(monkeypatch, "PolicyEngine"), Spy(monkeypatch, "VoiceHa")

    elm.container(tmp_path)

    (_, engine_never, engine_audited, *_), _, _ = engine.only
    (_, _, facade_never, facade_audited, *_), _, _ = facade.only
    assert engine_never is facade_never
    assert engine_audited is facade_audited
    # And the ONE list is the right one: the built-in rules AND what the owner pinned.
    assert set(elm_policy().never) < set(engine_never.rules)
    assert engine_audited == AuditedTargets.of(elm_policy())


@pytest.mark.parametrize(
    ("receiver", "field", "expected"),
    [
        ("ChallengeBook", "ttl_s", 45.0),
        ("ControlService", "routines", elm_policy().routines),
        ("GateSettings", "max_body_bytes", 1234),
        ("JsonlAuditLog", "max_bytes", 3 * 1024 * 1024),
        ("JsonlAuditLog", "keep_files", 2),
    ],
)
def test_what_the_owner_configured_reaches_the_part_that_enforces_it(
    elm: Elm,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    receiver: str,
    field: str,
    expected: object,
) -> None:
    spy = Spy(monkeypatch, receiver)
    policy = dataclasses.replace(elm_policy(), challenge_ttl_s=45.0)
    doubles = dataclasses.replace(elm.overrides(), policy=policy, audit=None)

    elm.container(tmp_path, doubles, max_body_bytes=1234, audit_max_mb=3, audit_keep_files=2)

    _, keywords, built = spy.only  # handed over by keyword, or else kept by what was built
    assert keywords.get(field, getattr(built, field, None)) == expected


def test_the_engine_gets_the_only_minter_and_the_executor_the_seal(
    elm: Elm, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, executor = Spy(monkeypatch, "PolicyEngine"), Spy(monkeypatch, "Executor")

    elm.container(tmp_path)

    minter = engine.only[0][3]
    seal = executor.only[0][1]
    assert isinstance(minter, ApprovalMinter)
    assert isinstance(seal, ApprovalSeal)
    with pytest.raises(SealAlreadyClaimedError):  # the executor's seal is the one that was claimed
        seal.claim_minter()


def test_the_gate_and_both_verifiers_ask_the_same_registry(
    elm: Elm, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = Spy(monkeypatch, "KeyRegistry")
    gate, verifier = Spy(monkeypatch, "PreAuthGate"), Spy(monkeypatch, "StaticKeyVerifier")

    elm.container(tmp_path)

    the_registry = registry.only[2]
    check_key = gate.only[0][2]
    assert check_key == the_registry.authenticate
    assert check_key.__self__ is the_registry
    assert {call[0][1] for call in verifier.calls} == {Mount.VOICE, Mount.OPERATOR}
    assert all(call[0][0] is the_registry for call in verifier.calls)


def test_only_the_security_core_claims_a_minter_in_production() -> None:
    claimants = [
        str(path.relative_to(SRC))
        for path in sorted(SRC.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "claim_minter"
        and "testing" not in path.parts
    ]

    assert claimants == ["haso_mcp/app/core.py"]


@pytest.fixture
def root_logger_restored() -> Generator[None]:
    """`configure_logging` owns the root logger; hand it back to pytest afterwards."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:], root.level = handlers, level


@pytest.mark.usefixtures("root_logger_restored")
def test_once_every_server_is_built_what_the_sdk_logs_still_leaves_through_our_redaction(
    elm: Elm, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The SDK configures the root logger itself when a server object is built before anybody
    # else did, and its handler prints records as they are: a whole request body, for one.
    doubles = Overrides(
        ha_link=elm.link, audit=elm.audit, key_source=elm.key_source, policy=elm_policy()
    )

    Container(elm_settings(tmp_path), doubles)  # real telemetry, so logging IS configured
    capsys.readouterr()
    logging.getLogger("mcp.server.streamable_http").warning(f"a body: {MARKER * 40}")

    (line,) = capsys.readouterr().err.splitlines()  # one handler, so one line
    told = json.loads(line)
    assert (told["level"], told["logger"]) == ("warning", "mcp.server.streamable_http")
    assert MARKER not in line, "a long text is logged as its length"


@pytest.mark.parametrize("bind_host", ["0.0.0.0", "192.0.2.10", "localhost"])  # noqa: S104
def test_a_listener_that_is_not_on_loopback_is_refused_at_construction(
    elm: Elm, tmp_path: Path, bind_host: str
) -> None:
    # Settings built WITHOUT validation: the settings model refuses these hosts itself.
    unchecked = elm_settings(tmp_path).model_copy(update={"bind_host": bind_host})

    with pytest.raises(NonLoopbackBindError):
        Container(unchecked, Overrides(ha_link=elm.link, telemetry=elm.telemetry))


def test_a_data_directory_that_cannot_be_written_stops_the_start(elm: Elm, tmp_path: Path) -> None:
    # The likeliest first-install mistake. Every actuation would fail closed, for ever, for want
    # of an audit trail, in a process that looks healthy.
    with_the_real_audit_log = dataclasses.replace(elm.overrides(), audit=None)

    with pytest.raises(ConfigError) as refused:
        elm.container(tmp_path, with_the_real_audit_log, data_dir=tmp_path / "not-made-yet")

    assert refused.value.source is ConfigSource.SETTINGS_FILE
    assert "data_dir" in str(refused.value)


TWO_NEVER_BLOCKS = b"""\
serial: 7
never:
  - {id: elm.door_release, domain: light, platform: intercom, unique_id: elm-door-release}
challenge_ttl_s: 60
never:
  - {id: elm.heater, domain: switch, platform: plugs, unique_id: elm-heater}
"""
"""PyYAML alone keeps the last block only: the door release would silently stop being NEVER."""


def _holding(content: bytes) -> Callable[[Path], object]:
    return lambda path: path.write_bytes(content)


def _nothing(path: Path) -> None:
    """Nobody copied examples/policy.yaml to that name."""


@pytest.mark.parametrize(
    ("make", "said"),
    [
        # The whole cause: "cannot be read" alone is also how the YAML sentence begins.
        (_nothing, "policy.yaml: does not exist"),
        (Path.mkdir, "policy.yaml: cannot be read (IsADirectoryError)"),
        (_holding(b"serial: [unclosed"), "read as YAML, or a key is written twice (near line 1)"),
        (_holding(b"serial: 7\nnonsense: true\n"), "has a key this file does not know"),
        (_holding(TWO_NEVER_BLOCKS), "a key is written twice (near line 1)"),
    ],
    ids=["missing", "a-directory", "not-yaml", "unknown-key", "repeated-key"],
)
def test_a_policy_file_that_cannot_be_used_is_a_config_error_naming_its_source(
    elm: Elm, tmp_path: Path, make: Callable[[Path], object], said: str
) -> None:
    make(tmp_path / "policy.yaml")
    doubles = Overrides(ha_link=elm.link, telemetry=elm.telemetry, key_source=elm.key_source)

    with pytest.raises(ConfigError) as refused:
        Container(elm_settings(tmp_path), doubles)

    assert refused.value.source is ConfigSource.POLICY_FILE
    assert said in str(refused.value)
    for quoted in ("unclosed", "nonsense", "door_release"):
        assert quoted not in str(refused.value), "a message never quotes the file"
    assert refused.value.__cause__ is None
    assert refused.value.__context__ is None


def test_a_policy_file_is_parsed_and_reported_as_loaded(elm: Elm, tmp_path: Path) -> None:
    (tmp_path / "policy.yaml").write_bytes(b"serial: 9\n")
    doubles = Overrides(
        ha_link=elm.link, telemetry=elm.telemetry, audit=elm.audit, key_source=elm.key_source
    )

    Container(elm_settings(tmp_path), doubles)

    (loaded,) = elm.telemetry.events_named(LogEvent.POLICY_LOADED)
    assert loaded.fields["serial"] == 9


@pytest.mark.usefixtures("root_logger_restored")
@pytest.mark.parametrize("fault", ["persona_file", "quirks_file", "otlp_endpoint"])
def test_a_setting_the_server_cannot_use_is_a_config_error_not_a_traceback(
    elm: Elm, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    def no_exporter(**_settings: object) -> None:
        raise OtlpExtraMissingError

    monkeypatch.setattr(startup_module, "build_tracer", no_exporter)
    (tmp_path / "quirks.txt").write_bytes(b"\xff\xfe not UTF-8")
    faults: dict[str, Any] = {
        "persona_file": {"persona_file": tmp_path / "no-such-persona.txt"},
        "quirks_file": {"quirks_file": tmp_path / "quirks.txt"},
        "otlp_endpoint": {"otlp_endpoint": "http://127.0.0.1:4318"},
    }
    # The tracer is only built with the REAL telemetry, so only that row goes without the double.
    telemetry = None if fault == "otlp_endpoint" else elm.telemetry
    doubles = dataclasses.replace(elm.overrides(), telemetry=telemetry)

    with pytest.raises(ConfigError) as refused:
        elm.container(tmp_path, doubles, **faults[fault])

    assert refused.value.source is ConfigSource.SETTINGS_FILE
    assert fault.split("_", maxsplit=1)[0] in str(refused.value)
    assert refused.value.__cause__ is None


def test_the_owner_written_texts_and_the_vocabulary_reach_the_read_use_case(
    elm: Elm, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    persona = tmp_path / "persona.txt"
    persona.write_text("Speak plainly.", encoding="utf-8")
    reads, vocabularies = Spy(monkeypatch, "ReadService"), Spy(monkeypatch, "Vocabulary")
    settings = elm_settings(tmp_path).model_copy(update={"persona_file": persona})

    Container(settings, elm.overrides())

    (trail, clock), told, vocabulary = vocabularies.only
    spoken = reads.only[1].pop("spoken")
    assert reads.only[1] == {"persona": "Speak plainly.", "quirks": "", "vocabulary": vocabulary}
    assert spoken == SpokenForms.of(elm_policy().spoken, ZoneInfo("Europe/London"))
    agent_scenes = told.pop("agent_scenes")
    assert told == {"routines": elm_policy().routines, "scenes": elm_policy().audited_scenes}
    assert agent_scenes.most == 20, "the agent scenes Elm's policy keeps, names included"
    assert trail is elm.audit, "it counts in the trail the server itself writes"
    assert clock is elm.clock


MAIL_WITHOUT_LOGIN = """
notes: {directory: NOTES}
mail:
  host: imap.mailhost.example
  credentials_file: NOTES/no-such-login
  authserv_id: mx.mailhost.example
  allowed_senders: [alice@elm-cottage.example]
"""

# ------------------------------------------------------------------------------ the household mount


@pytest.mark.parametrize(
    ("text", "told"),
    [
        ("notes: {directory: NOTES/missing}", "notes.directory is missing or not writable"),
        ("notes: {directory: NOTES, pattern: '*.txt'}", "notes.pattern"),
        ("notes: [unclosed", "cannot be read as YAML"),
        (
            "notes:\n  directory: NOTES\n  directory: /elsewhere",
            r"a key is written twice \(near line 2",
        ),
        (MAIL_WITHOUT_LOGIN, "mail credentials file cannot be read"),
        ("", "the file is empty"),  # a copy that failed, not an owner who wants nothing
        ("\n \n", "the file is empty"),
    ],
)
def test_a_household_file_that_cannot_be_served_stops_the_start(
    elm: Elm, tmp_path: Path, text: str, told: str
) -> None:
    household = tmp_path / "household.yaml"
    household.write_text(text.replace("NOTES", str(tmp_path)))

    with pytest.raises(ConfigError, match=told) as caught:
        elm.container(tmp_path, household_file=household)

    assert caught.value.source is ConfigSource.HOUSEHOLD_FILE and caught.value.__cause__ is None


def test_a_household_file_of_comments_alone_starts_the_mount_with_nothing_in_it(
    elm: Elm, tmp_path: Path
) -> None:
    household = tmp_path / "household.yaml"
    household.write_text("# Nothing is switched on yet.\n#calendar:\n")

    wired = elm.container(tmp_path, household_file=household).household

    assert wired is not None
    assert (wired.config.calendar, wired.config.todo, wired.services) == (None, None, ())


def test_a_household_file_that_does_not_exist_is_said_to_be_missing_not_bad_yaml(
    elm: Elm, tmp_path: Path
) -> None:
    with pytest.raises(ConfigError) as caught:
        elm.container(tmp_path, household_file=tmp_path / "houshold.yaml")

    assert caught.value.source is ConfigSource.HOUSEHOLD_FILE
    assert str(caught.value) == f"household file {tmp_path / 'houshold.yaml'}: does not exist"
