"""Keeps the files a stranger copies honest: the examples, the deployment files, the documents.

An example that no longer parses, a unit that sets a variable the server does not know, or a
guide that names a file which has moved would each cost that stranger an evening.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
from collections.abc import Callable
from datetime import timedelta
from itertools import chain
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from haso_house.domain import (
    CRITICAL_LABEL,
    ENTRY_POINTS,
    WITNESS_LABEL,
    AnnouncementDraft,
    AuditKind,
    KeyAloneScope,
    Mount,
)
from haso_house.household import parse_household
from haso_house.keys import parse_clients
from haso_house.policy import parse_policy
from haso_house.testing import (
    FakeClock,
    FakeHaLink,
    InMemoryAuditSink,
    InMemoryOutboxStore,
    RecordingTelemetry,
    SequentialIdSource,
    elm_clients,
    elm_cottage,
    elm_policy,
)
from haso_mcp.app import cli
from haso_mcp.app.container import Overrides
from haso_mcp.config import Settings, load_settings
from tests.cli.drafts import keys_that_open_more_when_cut

REPO = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
EXAMPLES = REPO / "examples"
HA_EXAMPLES = EXAMPLES / "home-assistant"
UNIT = REPO / "deploy" / "systemd" / "haso-mcp.service"
UNIT_ENV_FILE = REPO / "deploy" / "systemd" / "haso-mcp.env"
ADDON = REPO / "deploy" / "addon" / "config.yaml"
GUIDES = ("README.md", "docs/RUNBOOK.md", "docs/MAINTAINING.md")

ADDON_KEYS = {
    *("name", "version", "slug", "description", "arch", "init", "startup", "boot"),
    *("homeassistant_api", "map", "environment"),
}
"""Every key the add-on manifest may hold. `homeassistant_api` is its ONE privilege: a key that
is not listed here (`hassio_api`, `host_network`, `privileged`, `ports`, ...) would be another."""

_REPO_PATH = re.compile(
    r"`((?:src|tests|docs|deploy|examples)/[\w./-]*|(?:README|CHANGELOG)\.md|LICENSE|pyproject\.toml)`"
)

_YAML_BLOCK = re.compile(r"^```yaml\n(.*?)^```", re.MULTILINE | re.DOTALL)


def _yaml(path: Path) -> dict[str, Any]:
    return cast("dict[str, Any]", yaml.safe_load(path.read_text(encoding="utf-8")))


def _pair(assignment: str) -> tuple[str, str]:
    name, _, value = assignment.partition("=")
    return name, value


def _assignments(path: Path) -> list[tuple[str, str]]:
    """The `Key=value` lines of a systemd unit or environment file, comments left out."""
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return [_pair(line) for line in lines if "=" in line and not line.startswith("#")]


def _known_settings() -> set[str]:
    """Every variable the server reads. `load_settings` IGNORES any other, typos included."""
    return {f"HASO_MCP_{name.upper()}" for name in Settings.model_fields}


def _unit_environment() -> dict[str, str]:
    """What the server's process sees: `Environment=`, overridden by the file as systemd does."""
    from_unit = [_pair(value) for key, value in _assignments(UNIT) if key == "Environment"]
    return dict(from_unit + _assignments(UNIT_ENV_FILE))


# ------------------------------------------------------------------ examples/


def test_the_example_clients_are_elm_cottages_clients_with_other_keys() -> None:
    example = parse_clients(_yaml(EXAMPLES / "clients.yaml"))
    elm = elm_clients()

    assert example.serial == elm.serial
    assert [entry.client for entry in example.entries] == [entry.client for entry in elm.entries]
    assert [len(entry.keys) for entry in example.entries] == [len(e.keys) for e in elm.entries]


def test_every_example_key_hash_is_a_placeholder_nobody_holds_the_key_of() -> None:
    # The fixtures carry the hashes of PUBLISHED test keys. Copied into an example, they would
    # hand the house of whoever deploys that example to anyone who has read this repository.
    example = parse_clients(_yaml(EXAMPLES / "clients.yaml"))
    hashes = [key.sha256 for entry in example.entries for key in entry.keys]

    assert hashes, "the example shows where a hash goes"
    assert all(len(set(sha256)) == 1 for sha256 in hashes), "one repeated digit: plainly no key's"


def _wall_panel() -> str:
    """The one entry the example keeps switched off, as a list of clients with that one in it."""
    lines = (EXAMPLES / "clients.yaml").read_text(encoding="utf-8").splitlines()
    first = lines.index("  # - id: wall-panel")
    last = next(at for at in range(first, len(lines)) if not lines[at].startswith("  #"))
    return "\n".join(line.replace("  # ", "  ", 1) for line in lines[first:last])


def test_an_example_that_is_cut_short_gives_no_key_more_than_the_whole_file_does() -> None:
    # Whoever copies an entry copies the place of `keys:` with it. Written last, a file that a full
    # disk cut short holds an entry without its key, and not a key without its limits.
    whole = (EXAMPLES / "clients.yaml").read_text(encoding="utf-8")

    for text in (whole, f"serial: 1\nclients:\n{_wall_panel()}\n"):
        assert keys_that_open_more_when_cut(text) == []


def test_every_client_the_contract_shows_ends_with_its_keys() -> None:
    contract = (REPO / "docs/CONTRACTS.md").read_text(encoding="utf-8")
    blocks = [block for block in _YAML_BLOCK.findall(contract) if "\n    keys:" in block]
    shown = map(yaml.safe_load, blocks)
    lists = [each["clients"] if isinstance(each, dict) else each for each in shown]
    clients = [each for each in chain.from_iterable(lists) if "keys" in each]

    assert clients, "the contract shows clients, with their keys"
    assert [each["id"] for each in clients if [*each][-1] != "keys"] == []


def test_the_commented_wall_panel_loads_as_written_once_it_is_uncommented() -> None:
    # The one example of `areas: all`, `domains` and `max_entities` that a stranger will copy.
    (entry,) = parse_clients({"serial": 1, "clients": yaml.safe_load(_wall_panel())}).entries

    assert entry.client.key_alone == KeyAloneScope(
        all_areas=True, domains=frozenset({"light"}), max_entities=4
    )
    assert len(set(entry.keys[0].sha256)) == 1  # a placeholder, like every other hash of the file


def test_the_example_policy_is_elm_cottages_policy() -> None:
    assert parse_policy(_yaml(EXAMPLES / "policy.yaml")) == elm_policy()


# ------------------------------------------------------------------ examples/home-assistant/


class _HomeAssistantYaml(yaml.SafeLoader):
    """Home Assistant's dialect of YAML: `!secret name` stands for a value kept in secrets.yaml."""


_HomeAssistantYaml.add_constructor("!secret", lambda _, node: ("!secret", node.value))


def _ha_yaml(name: str) -> dict[str, Any]:
    text = (HA_EXAMPLES / name).read_text(encoding="utf-8")
    return cast("dict[str, Any]", yaml.load(text, Loader=_HomeAssistantYaml))  # noqa: S506  safe


def test_the_washing_automation_sets_a_helper_the_example_clients_list_and_clears_it_again() -> (
    None
):
    (automation,) = _ha_yaml("automation_washing_done.yaml")["automation"]
    said, _, cleared = automation["actions"]
    clients = parse_clients(_yaml(EXAMPLES / "clients.yaml")).entries
    listed = {source.entity for entry in clients for source in entry.client.announce_from}
    helper = next(e for e in elm_cottage(FakeClock()).registries().entities if e.ref in listed)

    assert {said["action"], cleared["action"]} == {"input_text.set_value"}
    assert said["target"] == cleared["target"] == {"entity_id": helper.entity_id}
    assert cleared["data"] == {"value": ""}, (
        "only a CHANGE is spoken: cleared, it can be said again"
    )
    AnnouncementDraft(clients[0].client.client_id, said["data"]["value"])  # a sentence it accepts
    assert [c for c in automation["conditions"] if c["condition"] == "time"], "quiet hours"
    assert not (HA_EXAMPLES / "rest_command.yaml").exists(), "the hook is gone, and so is its key"


def test_the_two_guides_name_the_labels_and_the_operator_tools_the_server_really_has() -> None:
    labels = (HA_EXAMPLES / "labels.md").read_text(encoding="utf-8")
    guide = (HA_EXAMPLES / "operator-client.md").read_text(encoding="utf-8")
    (server,) = json.loads(guide.split("```json", 1)[1].split("```", 1)[0])["mcpServers"].values()
    tools = {spec.name.value for spec in ENTRY_POINTS.values() if spec.mount is Mount.OPERATOR}
    clients = [entry.client for entry in parse_clients(_yaml(EXAMPLES / "clients.yaml")).entries]
    widened = {c.client_id for c in clients if WITNESS_LABEL in c.witness_scope.labels}

    assert {f"`{CRITICAL_LABEL}`", f"`{WITNESS_LABEL}`"} <= set(re.findall(r"`\w+`", labels))
    # The witness label also WIDENS the witness reach of whoever lists it: the guide says whose.
    assert widened and all(f"`{client}`" in labels for client in widened)
    assert server["url"].endswith("/operator/mcp")
    assert server["headers"] == {"Authorization": "Bearer REPLACE_WITH_THE_OPERATOR_KEY"}
    assert tools <= {name.strip("`") for name in re.findall(r"`\w+`", guide)}


# ------------------------------------------------------------------ deploy/


def test_the_unit_is_what_the_runbook_and_the_server_rely_on() -> None:
    relied_on = {
        "User": "haso-mcp",  # its own user: the agent on the same box is another one
        "Group": "haso-mcp",  # the group the installed policy and clients files are readable by
        "ExecReload": "/bin/kill -HUP $MAINPID",  # SIGHUP is what reloads clients.yaml at once
        # Until `serve` has installed its handler, SIGHUP ends the process, and systemd counts a
        # death by SIGHUP as a CLEAN exit: `on-failure` would leave voice control off for good.
        "Restart": "always",
    }
    unit = dict(_assignments(UNIT))

    assert {key: unit.get(key) for key in relied_on} == relied_on
    assert unit["ExecStart"].endswith("haso-mcp serve")


def test_the_unit_hands_over_the_token_as_a_credential_file_and_never_as_a_value() -> None:
    unit = dict(_assignments(UNIT))
    environment = _unit_environment()

    assert unit["LoadCredential"].startswith("ha_token:/")
    assert environment["HASO_MCP_HA_TOKEN_FILE"] == "%d/ha_token", "%d: the credentials directory"
    assert [name for name in environment if "TOKEN" in name] == ["HASO_MCP_HA_TOKEN_FILE"]


def _addon_environment() -> dict[str, str]:
    return cast("dict[str, str]", _yaml(ADDON)["environment"])


@pytest.mark.parametrize(
    ("environment_of", "mode"),
    [(_unit_environment, "standalone"), (_addon_environment, "supervisor")],
    ids=["systemd", "addon"],
)
def test_a_deployments_environment_is_settings_the_server_accepts_on_loopback(
    environment_of: Callable[[], dict[str, str]], mode: str
) -> None:
    environment = environment_of()

    assert set(environment) <= _known_settings(), "load_settings IGNORES a name it does not know"
    settings = load_settings(None, environment)
    assert (settings.mode, settings.bind_host) == (mode, "127.0.0.1")


def test_the_environment_file_cannot_undo_what_the_unit_pins() -> None:
    # systemd lets EnvironmentFile= override Environment=, whatever the order of the two.
    pinned = {"HASO_MCP_MODE", "HASO_MCP_BIND_HOST", "HASO_MCP_HA_TOKEN_FILE"}

    assert not pinned & {name for name, _ in _assignments(UNIT_ENV_FILE)}


def test_the_addon_asks_for_the_home_assistant_api_and_nothing_else() -> None:
    manifest = _yaml(ADDON)

    assert set(manifest) <= ADDON_KEYS, "a new key is a new privilege until shown otherwise"
    assert manifest["homeassistant_api"] is True
    assert manifest["map"] == [{"type": "addon_config", "read_only": True}]


# ------------------------------------------------------------------ the guides


RUNBOOK = (REPO / "docs" / "RUNBOOK.md").read_text(encoding="utf-8")
_TYPED_COMMAND = re.compile(r"(?:`|bin/)haso-mcp ([a-z][\w-]*)")
"""A command as the runbook prints it: in a code span, or by its installed path."""


def test_every_command_the_runbook_tells_an_operator_to_type_is_one_the_command_line_has() -> None:
    # Somebody whose node was stolen types these from the page. That revoking comes first and
    # works is proven where it happens: tests/e2e/test_revocation_and_limits.py.
    named = sorted(set(_TYPED_COMMAND.findall(RUNBOOK)))
    strangers: list[str] = []
    for command in named:
        with pytest.raises(SystemExit) as ended:  # argparse: 0 after a help, 2 for a stranger
            cli.parse([command, "--help"])
        if ended.value.code != 0:
            strangers.append(command)

    assert named and not strangers


@pytest.mark.parametrize("guide", GUIDES)
def test_every_file_a_guide_names_is_in_the_tree(guide: str) -> None:
    named = set(_REPO_PATH.findall((REPO / guide).read_text(encoding="utf-8")))

    missing = sorted(path for path in named if not (REPO / path).exists())
    assert named, "the pattern found nothing: it no longer matches how the guides quote a path"
    assert not missing, f"{guide} names files that are not there: {missing}"


async def test_lint_passes_the_example_files_over_elm_cottage(tmp_path: Path) -> None:
    clock = FakeClock()
    overrides = Overrides(
        ha_link=FakeHaLink(elm_cottage(clock), clock),
        clock=clock,
        ids=SequentialIdSource(),
        telemetry=RecordingTelemetry(),
        audit=InMemoryAuditSink(),
        outbox_store=InMemoryOutboxStore(),
    )  # policy.yaml and clients.yaml are NOT injected: the examples are read from disk
    environ = {
        "HASO_MCP_MODE": "standalone",
        "HASO_MCP_HA_URL": "wss://homeassistant.invalid/api/websocket",
        "HASO_MCP_HA_TOKEN_FILE": str(tmp_path / "ha-token"),
        "HASO_MCP_POLICY_FILE": str(EXAMPLES / "policy.yaml"),
        "HASO_MCP_CLIENTS_FILE": str(EXAMPLES / "clients.yaml"),
        "HASO_MCP_DATA_DIR": str(tmp_path),
    }
    out, err = io.StringIO(), io.StringIO()

    linting = asyncio.ensure_future(cli.run(cli.parse(["lint"]), overrides, environ, out, err))
    await clock.advance(1.0)

    assert await asyncio.wait_for(linting, 5.0) == cli.EXIT_OK, err.getvalue()
    *warnings, summary = out.getvalue().splitlines()
    assert all(line.startswith("warning: ") for line in warnings)
    assert summary.startswith("no problems found: ")


def test_make_check_runs_exactly_what_ci_runs() -> None:
    workflow = _yaml(REPO / ".github" / "workflows" / "ci.yml")
    steps = [step.get("run", "") for step in workflow["jobs"]["checks"]["steps"]]
    makefile = (REPO / "Makefile").read_text(encoding="utf-8")
    recipe = [line.strip() for line in makefile.splitlines() if line.startswith("\t")]

    assert recipe == [step for step in steps if step and not step.startswith("uv sync")]
    assert len(recipe) == 5  # ruff check, ruff format --check, pyright, lint-imports, pytest --cov


def test_the_example_household_file_is_valid_and_is_the_one_the_contract_prints() -> None:
    example = yaml.safe_load((REPO / "examples" / "household.yaml").read_text(encoding="utf-8"))
    contracts = (REPO / "docs" / "CONTRACTS.md").read_text(encoding="utf-8")
    printed = contracts.split("# Elm Cottage: examples/household.yaml\n", 1)[1].split("```", 1)[0]

    config = parse_household(example)

    assert config.calendar is not None and config.notes is not None and config.mail is not None
    assert yaml.safe_load(printed) == example


def _trail_commands() -> list[str]:
    """Every documented shell command that reads the audit files with jq, continued lines joined."""
    commands: list[str] = []
    for guide in GUIDES:
        blocks = (REPO / guide).read_text(encoding="utf-8").split("```sh\n")[1:]
        for block in blocks:
            joined = re.sub(r"\\?\n\s+", " ", block.split("```", 1)[0])
            commands += [line for line in joined.splitlines() if "/audit" in line and "jq" in line]
    return commands


def test_a_documented_look_into_the_trail_survives_a_torn_line_and_reads_every_file() -> None:
    # A power cut leaves half a line in the file for good, and jq stops at the first of them. What
    # was rotated away from `audit.jsonl` is part of the trail too.
    commands = _trail_commands()

    assert len(commands) >= 4
    for command in commands:
        assert "audit*.jsonl" in command and "jq -cR 'fromjson? | " in command, command


def test_the_look_after_a_stolen_key_shows_every_kind_of_record_the_key_can_leave() -> None:
    section = (REPO / "docs" / "RUNBOOK.md").read_text(encoding="utf-8").split("\n## 2. ", 1)[1]
    kinds = re.search(r"\.kind \| IN\(([^)]*)\)", section)
    table = section.split("| `kind` | What it tells you |", 1)[1].split("\n\n", 1)[0]

    assert kinds is not None
    shown = set(re.findall(r'"(\w+)"', kinds.group(1)))
    # An announcement is somebody else's, and `config` is the server's own.
    assert shown == {kind.value for kind in AuditKind} - {"announcement", "config"}
    assert set(re.findall(r"^\| `(\w+)` \|", table, re.MULTILINE)) == shown


def test_the_oldest_record_is_looked_for_beyond_the_reports_seven_days() -> None:
    section = (REPO / "docs" / "RUNBOOK.md").read_text(encoding="utf-8").split("\n## 2. ", 1)[1]
    check = section.split("still reaches\nback that far:", 1)[1].split("\n\n", 2)[1]

    span = re.search(r"`insights (--since \w+)`", check)
    assert span is not None
    assert cli.parse(["insights", *span.group(1).split()]).since > timedelta(days=365)
