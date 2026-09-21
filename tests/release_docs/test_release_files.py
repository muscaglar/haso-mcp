"""Keeps the files a stranger copies honest: the examples, the deployment files, the documents.

An example that no longer parses, a unit that sets a variable the server does not know, or a
guide that names a file which has moved would each cost that stranger an evening.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import tomllib
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from haso_house.domain import (
    CRITICAL_LABEL,
    ENTRY_POINTS,
    WITNESS_LABEL,
    AnnouncementDraft,
    ClientKind,
    KeyAloneScope,
    Mount,
    OutboxPriority,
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

_A_REAL_MACHINE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b|/(?:Users|home|private)/")
"""An IPv4 address or a path under somebody's home directory."""

_REPO_PATH = re.compile(
    r"`((?:src|tests|docs|deploy|examples)/[\w./-]*|(?:README|CHANGELOG)\.md|LICENSE|pyproject\.toml)`"
)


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


def test_the_commented_wall_panel_loads_as_written_once_it_is_uncommented() -> None:
    # The one example of `areas: all` and `domains` that a stranger will copy.
    lines = (EXAMPLES / "clients.yaml").read_text(encoding="utf-8").splitlines()
    first = lines.index("  # - id: wall-panel")
    last = next(at for at in range(first, len(lines)) if not lines[at].startswith("  #"))
    written = "\n".join(line.replace("  # ", "  ", 1) for line in lines[first:last])

    (entry,) = parse_clients({"serial": 1, "clients": yaml.safe_load(written)}).entries

    assert entry.client.key_alone == KeyAloneScope(all_areas=True, domains=frozenset({"light"}))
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


def _announce_fields() -> set[str]:
    """The body fields of the announce hook, read from the table that documents them."""
    contracts = (REPO / "docs" / "CONTRACTS.md").read_text(encoding="utf-8")
    hook = contracts.split("\n## 6. ", 1)[1].split("\n## ", 1)[0]
    return set(re.findall(r"^\| `(\w+)` \|", hook, re.MULTILINE))


def test_the_announce_command_posts_the_documented_body_with_its_key_in_a_header_from_secrets() -> (
    None
):
    command = _ha_yaml("rest_command.yaml")["rest_command"]["haso_announce"]
    port = Settings.model_fields["bind_port"].default

    assert (command["method"], command["url"]) == (
        "post",
        f"http://127.0.0.1:{port}/hooks/announce",
    )
    assert command["headers"] == {"Authorization": ("!secret", "haso_announce_authorization")}
    assert set(re.findall(r'"(\w+)":', command["payload"])) == _announce_fields()
    assert "secret" not in command["payload"], "a template that holds the key shows it in traces"


def test_the_washing_automation_says_what_the_hook_accepts_to_voice_clients_of_the_example() -> (
    None
):
    (automation,) = _ha_yaml("automation_washing_done.yaml")["automation"]
    (action,) = automation["actions"]
    data = action["data"]
    clients = parse_clients(_yaml(EXAMPLES / "clients.yaml")).entries
    voice = {e.client.client_id for e in clients if e.client.kind is ClientKind.VOICE}
    nodes = set(automation["variables"]["nodes"].values())

    assert action["action"] == "rest_command.haso_announce", "the command of rest_command.yaml"
    assert set(data) <= _announce_fields()
    assert nodes and nodes <= voice
    # The values pass the hook's own rules: a draft refuses what the hook would answer 400.
    AnnouncementDraft(nodes.pop(), data["text"], OutboxPriority(data["priority"]), data["ttl_s"])
    assert [c for c in automation["conditions"] if c["condition"] == "time"], "quiet hours"


def test_the_two_guides_name_the_labels_and_the_operator_tools_the_server_really_has() -> None:
    labels = (HA_EXAMPLES / "labels.md").read_text(encoding="utf-8")
    guide = (HA_EXAMPLES / "operator-client.md").read_text(encoding="utf-8")
    (server,) = json.loads(guide.split("```json", 1)[1].split("```", 1)[0])["mcpServers"].values()
    tools = {spec.name.value for spec in ENTRY_POINTS.values() if spec.mount is Mount.OPERATOR}
    clients = [entry.client for entry in parse_clients(_yaml(EXAMPLES / "clients.yaml")).entries]
    widened = {c.client_id for c in clients if WITNESS_LABEL in c.witness_scope.labels}

    assert {f"`{CRITICAL_LABEL}`", f"`{WITNESS_LABEL}`"} <= set(re.findall(r"`\w+`", labels))
    assert "Settings -> Areas, labels & zones -> Labels" in labels
    # The witness label also WIDENS the witness reach of whoever lists it: the guide says whose.
    assert widened and all(f"`{client}`" in labels for client in widened)
    assert server["url"].endswith("/operator/mcp")
    assert server["headers"] == {"Authorization": "Bearer REPLACE_WITH_THE_OPERATOR_KEY"}
    assert tools <= {name.strip("`") for name in re.findall(r"`\w+`", guide)}


# ------------------------------------------------------------------ deploy/


def test_the_unit_runs_as_its_own_user_and_reloads_with_sighup() -> None:
    unit = dict(_assignments(UNIT))

    assert unit["User"] == unit["Group"] == "haso-mcp"
    assert unit["ExecReload"] == "/bin/kill -HUP $MAINPID"
    assert unit["ExecStart"].endswith("haso-mcp serve")


def test_a_reload_during_start_up_cannot_leave_the_unit_dead() -> None:
    # Until `serve` has installed its handler, SIGHUP ends the process, and systemd counts a death
    # by SIGHUP as a CLEAN exit: `Restart=on-failure` would leave voice control off for good.
    assert dict(_assignments(UNIT))["Restart"] == "always"


def test_the_unit_hands_over_the_token_as_a_credential_file_and_never_as_a_value() -> None:
    unit = dict(_assignments(UNIT))
    environment = _unit_environment()

    assert unit["LoadCredential"].startswith("ha_token:/")
    assert environment["HASO_MCP_HA_TOKEN_FILE"] == "%d/ha_token", "%d: the credentials directory"
    assert [name for name in environment if "TOKEN" in name] == ["HASO_MCP_HA_TOKEN_FILE"]


def test_the_units_environment_is_settings_the_server_accepts_on_loopback() -> None:
    environment = _unit_environment()

    assert set(environment) <= _known_settings()
    settings = load_settings(None, environment)
    assert (settings.mode, settings.bind_host) == ("standalone", "127.0.0.1")


def test_the_environment_file_cannot_undo_what_the_unit_pins() -> None:
    # systemd lets EnvironmentFile= override Environment=, whatever the order of the two.
    pinned = {"HASO_MCP_MODE", "HASO_MCP_BIND_HOST", "HASO_MCP_HA_TOKEN_FILE"}

    assert not pinned & {name for name, _ in _assignments(UNIT_ENV_FILE)}


def test_the_environment_file_names_no_real_machine() -> None:
    # The repository's own scan (tests/meta) picks files by suffix, and `.env` is not one of
    # them; yet this is the file where somebody's own address is most likely to be pasted.
    assert not _A_REAL_MACHINE.findall(UNIT_ENV_FILE.read_text(encoding="utf-8"))


def test_the_addon_asks_for_the_home_assistant_api_and_nothing_else() -> None:
    manifest = _yaml(ADDON)

    assert set(manifest) <= ADDON_KEYS, "a new key is a new privilege until shown otherwise"
    assert manifest["homeassistant_api"] is True
    assert manifest["map"] == [{"type": "addon_config", "read_only": True}]


def test_the_addons_environment_is_settings_the_server_accepts() -> None:
    environment = cast("dict[str, str]", _yaml(ADDON)["environment"])

    assert set(environment) <= _known_settings()
    assert load_settings(None, environment).mode == "supervisor"


def test_the_addon_is_the_version_of_the_package_it_installs() -> None:
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]

    assert _yaml(ADDON)["version"] == project["version"]


# ------------------------------------------------------------------ the guides


def test_the_stolen_node_runbook_revokes_first_and_has_its_four_steps_in_order() -> None:
    runbook = (REPO / "docs" / "RUNBOOK.md").read_text(encoding="utf-8")
    stolen = runbook.split("## 2. A node was stolen", 1)[1].split("\n## ", 1)[0]
    steps = ("**1. Delete the client's entry", "**2. Read what the key could do", "haso-mcp reach")
    steps += ("**3. Read the audit trail", "**4. Issue a new key", "haso-mcp keygen")

    assert [stolen.index(step) for step in steps] == sorted(stolen.index(step) for step in steps)
    headings = [line for line in runbook.splitlines() if line.startswith("## ")]
    for other in ("`audit.write.failed` fires", "about to expire", "a cover a device class"):
        assert any(other in heading for heading in headings), other


def test_the_scoping_rules_name_the_two_things_no_scope_bounds() -> None:
    # An owner sizes a stolen key from these texts. A key-alone routine and the members of an
    # integration's zone light are reached whatever `areas` and `domains` say, and a Home Assistant
    # GROUP light is judged as its members: none of it may be left out.
    contracts = (REPO / "docs" / "CONTRACTS.md").read_text(encoding="utf-8")
    clients_yaml = contracts.split("\n## 7. ", 1)[1].split("\n## ", 1)[0]
    runbook = (REPO / "docs" / "RUNBOOK.md").read_text(encoding="utf-8")
    stolen = runbook.split("## 2. A node was stolen", 1)[1].split("\n## ", 1)[0]

    assert "nor to `run_routine`" in clients_yaml
    assert "and nothing else" not in clients_yaml
    assert "GROUP light" in contracts and "room or zone light" in contracts
    assert "GROUP" in stolen and "room or zone light" in stolen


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
        "HASO_MCP_HA_URL": "ws://homeassistant.invalid:8123/api/websocket",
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


def test_the_maintainers_guide_stays_short_enough_to_read_in_one_sitting() -> None:
    lines = (REPO / "docs" / "MAINTAINING.md").read_text(encoding="utf-8").splitlines()

    assert len(lines) <= 300


def test_the_example_household_file_is_valid_and_is_the_one_the_contract_prints() -> None:
    example = yaml.safe_load((REPO / "examples" / "household.yaml").read_text(encoding="utf-8"))
    contracts = (REPO / "docs" / "CONTRACTS.md").read_text(encoding="utf-8")
    printed = contracts.split("# Elm Cottage: examples/household.yaml\n", 1)[1].split("```", 1)[0]

    config = parse_household(example)

    assert config.calendar is not None and config.notes is not None and config.mail is not None
    assert yaml.safe_load(printed) == example
