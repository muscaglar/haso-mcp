"""`reach`, `policy-explain` and `lint`: they describe Elm Cottage and change nothing in it."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from haso_house.domain import (
    ActionKind,
    AnnounceSource,
    AreaId,
    ClientEntry,
    ClientsDocument,
    EntityId,
    EntityRef,
    KeyAloneScope,
    NeverRule,
    NumericClamp,
    RecogniseSentence,
    Recognition,
    RecognitionSource,
    Routine,
    RoutineId,
    Scope,
    WitnessScope,
)
from haso_house.ports import HouseEventListener, HouseUnavailableError, Unsubscribe
from haso_house.testing import FakeHaLink, make_entity
from haso_mcp.app import cli
from tests.cli.conftest import CommandLine

GOLDEN_REACH = Path(__file__).parents[1] / "integration_core" / "golden" / "key_alone_reach.txt"
ELM_CLIENTS_FILE = Path(__file__).parents[1] / "fixtures" / "elm_clients.yaml"
NOWHERE = "elm-not-in-the-house"


def _action(entity_id: str, action: str = "turn_on") -> str:
    return json.dumps({"action": action, "targets": {"entity_ids": [entity_id]}})


def _kitchen_node(clients: ClientsDocument, **changed: Any) -> ClientsDocument:
    kitchen, *others = clients.entries
    entry = ClientEntry(replace(kitchen.client, **changed), kitchen.keys)
    return replace(clients, entries=(entry, *others))


# ------------------------------------------------------------------------------------------ reach


async def test_reach_over_elm_cottage_is_the_reviewed_golden_list_summed_up_on_standard_error(
    haso: CommandLine,
) -> None:
    ended = await haso("reach")

    assert ended.code == cli.EXIT_OK
    assert ended.out.encode("utf-8") == GOLDEN_REACH.read_bytes()  # the list, and nothing else
    assert ended.err.splitlines() == [  # counted by hand from the golden list; every client
        "kitchen-node: with no witness it reaches 7 entities through 11 services",
        "lounge-node: with no witness it reaches 7 entities through 12 services",
        "laptop: with no witness it reaches 0 entities through 0 services",
        "retired-node: with no witness it reaches 0 entities through 0 services",
    ]
    assert haso.link.service_calls == ()


async def test_reach_gives_a_group_no_line_of_its_own_its_members_have_theirs(
    haso: CommandLine,
) -> None:
    members = ["light.kitchen_ceiling", "light.kitchen_counter"]
    group = make_entity("light.kitchen_pair", area="kitchen", platform="group")
    haso.house.add_entity(group, entity_id=[*members])

    ended = await haso("reach")

    assert ended.code == cli.EXIT_OK  # asked about as ONE target, it has no verdict of its own
    assert ended.out.encode("utf-8") == GOLDEN_REACH.read_bytes()


# --------------------------------------------------------------------------------- policy-explain


async def test_policy_explain_says_tier_outcome_verdicts_and_services_and_acts_on_nothing(
    haso: CommandLine,
) -> None:
    ended = await haso(
        "policy-explain", "--client", "kitchen-node", "--action", _action("light.kitchen_ceiling")
    )

    detail = json.loads(ended.out)["detail"]
    assert ended.code == cli.EXIT_OK
    assert (detail["outcome"], detail["tier"], detail["reason"]) == ("approved", "key_alone", None)
    assert detail["services"] == ["light.turn_on"]
    assert [verdict["entity_id"] for verdict in detail["verdicts"]] == ["light.kitchen_ceiling"]
    assert haso.link.service_calls == ()


@pytest.mark.parametrize(
    ("client", "entity_id", "reason"),
    [
        ("kitchen-node", "lock.front_door", "never_tier"),
        ("kitchen-node", "light.study_desk", "out_of_scope"),  # the TRUE reason, not `no_match`
        ("nobody-node", "light.kitchen_ceiling", "unknown_client"),
    ],
)
async def test_policy_explain_names_the_true_reason_of_a_refusal_and_exits_1(
    haso: CommandLine, client: str, entity_id: str, reason: str
) -> None:
    ended = await haso("policy-explain", "--client", client, "--action", _action(entity_id))

    answer = json.loads(ended.out)
    assert ended.code == cli.EXIT_FINDINGS
    assert reason in (answer.get("reason"), answer.get("detail", {}).get("reason"))
    assert haso.link.service_calls == ()


@pytest.mark.parametrize(
    ("change", "admission"),
    [
        ({"suspended": True}, "client_suspended"),
        ({"scopes": frozenset({Scope.HOUSE_READ, Scope.NODE_SELF})}, "scope_missing"),
    ],
)
async def test_policy_explain_exits_1_for_a_client_that_is_turned_away_at_the_door(
    haso: CommandLine, change: dict[str, Any], admission: str
) -> None:
    haso.clients = _kitchen_node(haso.clients, **change)

    ended = await haso(
        "policy-explain", "--client", "kitchen-node", "--action", _action("light.kitchen_ceiling")
    )

    detail = json.loads(ended.out)["detail"]
    assert (detail["outcome"], detail["admission"]) == ("approved", admission)  # policy alone
    assert ended.code == cli.EXIT_FINDINGS


async def test_policy_explain_plans_a_recognised_sentence_and_carries_nothing_out(
    haso: CommandLine,
) -> None:
    heard = Recognition(
        RecognitionSource.BUILTIN, "HassTurnOn", candidates=(EntityId("light.kitchen_ceiling"),)
    )
    haso.house.script_sentence("turn on the kitchen light", heard)
    asked = ("policy-explain", "--client", "kitchen-node", "--utterance")

    planned = await haso(*asked, "turn on the kitchen light")
    missed = await haso(*asked, "open sesame")

    detail = json.loads(planned.out)["detail"]
    assert planned.code == cli.EXIT_OK
    assert (detail["outcome"], detail["intent"]) == ("approved", "HassTurnOn")
    assert detail["services"] == ["light.turn_on"]
    answer = json.loads(missed.out)
    assert missed.code == cli.EXIT_FINDINGS
    assert (answer["status"], answer["reason"]) == ("miss", "not_recognised")
    assert haso.link.service_calls == ()


async def test_a_house_that_stops_answering_while_it_explains_is_exit_2(haso: CommandLine) -> None:
    haso.link.fail_next(RecogniseSentence, HouseUnavailableError("the link dropped"))

    ended = await haso("policy-explain", "--client", "kitchen-node", "--utterance", "lights on")

    assert ended.code == cli.EXIT_UNUSABLE
    assert json.loads(ended.out)["status"] == "unavailable"


async def test_an_action_the_tool_would_not_take_is_one_line_and_exit_2(haso: CommandLine) -> None:
    ended = await haso("policy-explain", "--client", "kitchen-node", "--action", '{"action": 1}')

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")
    assert ended.err.startswith("haso-mcp: ")
    assert ended.err.count("\n") == 1


def test_policy_explain_takes_exactly_one_of_a_sentence_and_an_action() -> None:
    with pytest.raises(SystemExit) as usage:
        cli.parse(["policy-explain", "--client", "kitchen-node"])

    assert usage.value.code == cli.EXIT_UNUSABLE


# ------------------------------------------------------------------------------------------- lint


def _findings(out: str) -> tuple[list[str], str]:
    """The errors of a `lint` run, and the one summary line that always ends it."""
    *lines, summary = out.splitlines()
    return [line for line in lines if not line.startswith("warning: ")], summary


async def test_elm_cottage_is_clean_but_for_a_warning_about_its_unclassified_cover(
    haso: CommandLine,
) -> None:
    ended = await haso("lint")

    warning, summary = ended.out.splitlines()
    assert ended.code == cli.EXIT_OK
    assert warning.startswith("warning: cover.study_hatch: ")
    assert "treated as NEVER until you give it one" in warning
    expected = "no problems found: 4 clients, 18 references checked, 1 cover without a device class"
    assert summary == expected


async def test_a_house_where_everything_resolves_still_gets_an_answer(haso: CommandLine) -> None:
    haso.house.add_entity(make_entity("cover.study_hatch", device_class="shutter"))

    ended = await haso("lint")

    assert ended.code == cli.EXIT_OK
    assert ended.out == (
        "no problems found: 4 clients, 18 references checked, 0 covers without a device class\n"
    )


async def test_lint_names_the_file_and_the_entry_of_everything_the_house_does_not_have(
    haso: CommandLine,
) -> None:
    gone = EntityRef("binary_sensor", "esphome", NOWHERE)
    haso.clients = _kitchen_node(
        haso.clients,
        area=AreaId("pantry"),
        witness_pin=gone,
        anchor=EntityRef("media_player", "demo", NOWHERE),
        key_alone=KeyAloneScope(
            frozenset({AreaId("larder")}), frozenset({EntityRef("light", "hue", NOWHERE)})
        ),
        witness_scope=WitnessScope(frozenset({AreaId("attic")})),
        announce_from=(AnnounceSource(EntityRef("input_text", "input_text", NOWHERE)),),
    )
    script = EntityRef("script", "script", NOWHERE)
    haso.policy = replace(
        haso.policy,
        routines=(Routine(RoutineId("siesta"), script, "Sleep well."),),
        audited_scenes=frozenset({EntityRef("scene", "homeassistant", NOWHERE)}),
        clamps=(NumericClamp("elm.one_speaker", ActionKind.SET_VOLUME, 0.0, 30.0, entity=gone),),
        never=(
            NeverRule("elm.gone", domain="light", platform="intercom", unique_id=NOWHERE),
            NeverRule("elm.no_fans", domain="fan"),  # pins no one entity: nothing to resolve
        ),
    )

    ended = await haso("lint")

    clients, policy = haso.root / "clients.yaml", haso.root / "policy.yaml"
    unresolved = f"{NOWHERE} does not resolve to exactly one entity"
    errors, summary = _findings(ended.out)
    assert ended.code == cli.EXIT_FINDINGS
    assert summary.startswith("11 problems found: 4 clients, ")
    assert errors == [
        f"{clients}: client kitchen-node: witness binary_sensor/esphome/{unresolved}",
        f"{clients}: client kitchen-node: anchor media_player/demo/{unresolved}",
        f"{clients}: client kitchen-node: key_alone.shared light/hue/{unresolved}",
        f"{clients}: client kitchen-node: announce_from input_text/input_text/{unresolved}",
        f"{clients}: client kitchen-node: area pantry is not an area of the house",
        f"{clients}: client kitchen-node: key_alone.areas larder is not an area of the house",
        f"{clients}: client kitchen-node: witness_scope.areas attic is not an area of the house",
        f"{policy}: routine siesta: script script/script/{unresolved}",
        f"{policy}: audited_scenes: scene/homeassistant/{unresolved}",
        f"{policy}: clamp elm.one_speaker: entity binary_sensor/esphome/{unresolved}",
        f"{policy}: never elm.gone: pins no entity of the house, so it protects nothing",
    ]
    hashes = [key.sha256 for entry in haso.clients.entries for key in entry.keys]
    assert not [sha256 for sha256 in hashes if sha256 in ended.out]


@pytest.mark.parametrize(
    ("key_alone", "warned"),
    [
        (KeyAloneScope(all_areas=True), True),
        (KeyAloneScope(all_areas=True, domains=frozenset({"light"})), False),
    ],
    ids=["all-areas", "all-areas-of-one-domain"],
)
async def test_lint_warns_of_a_key_that_reaches_all_areas_of_every_domain_and_never_fails(
    haso: CommandLine, key_alone: KeyAloneScope, warned: bool
) -> None:
    haso.clients = _kitchen_node(haso.clients, key_alone=key_alone)

    ended = await haso("lint")

    wide = [line for line in ended.out.splitlines() if "client kitchen-node" in line]
    assert ended.code == cli.EXIT_OK
    assert [line.startswith("warning: ") and "areas: all" in line for line in wide] == (
        [True] if warned else []
    )


async def test_a_witness_that_is_not_a_binary_sensor_is_refused_with_the_file_and_the_client(
    haso: CommandLine,
) -> None:
    good, bad = "witness: {domain: binary_sensor,", "witness: {domain: switch,"
    written = ELM_CLIENTS_FILE.read_text(encoding="utf-8")
    assert good in written  # or the file below would be Elm Cottage's own, and load
    clients_file = haso.root / "clients.yaml"
    clients_file.write_text(written.replace(good, bad), encoding="utf-8")
    haso.clients_from_file = True

    ended = await haso("lint")

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")  # the file is refused whole
    assert ended.err.count("\n") == 1
    assert str(clients_file) in ended.err
    assert "kitchen-node" in ended.err


# ------------------------------------------------------------ what none of them works without


@pytest.mark.parametrize("command", ["lint", "reach"])
async def test_a_home_assistant_that_cannot_be_reached_is_one_line_and_exit_2(
    haso: CommandLine, command: str
) -> None:
    haso.link = FakeHaLink(haso.house, haso.clock, connected=False)

    ended = await haso(command, passing_s=60.0)

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")
    assert ended.err.startswith("haso-mcp: ")
    assert ended.err.count("\n") == 1


class _DeafLink(FakeHaLink):
    """A link that cannot be listened to: the house mirror ends on its own at once."""

    def listen(self, listener: HouseEventListener) -> Unsubscribe:
        raise RuntimeError("not a message anybody may see")


async def test_a_mirror_that_ends_on_its_own_is_said_at_once_and_not_blamed_on_the_house(
    haso: CommandLine,
) -> None:
    haso.link = _DeafLink(haso.house, haso.clock)

    ended = await haso("lint", passing_s=1.0)  # far less than the 30 s a silent house is given

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")
    assert ended.err == "haso-mcp: haso-house-model ended on its own (RuntimeError)\n"


async def test_a_clients_file_that_cannot_be_loaded_is_one_line_and_exit_2(
    haso: CommandLine,
) -> None:
    haso.key_source.failing = True

    ended = await haso("lint")

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")
    assert ended.err.startswith("haso-mcp: ")
    assert "Traceback" not in ended.err


async def test_lint_reports_a_listed_calendar_the_house_does_not_have(
    haso: CommandLine, tmp_path: Path
) -> None:
    household = tmp_path / "household.yaml"
    household.write_text(
        "calendar:\n  calendars:\n"
        "    - {domain: calendar, platform: caldav, unique_id: elm-family}\n"
        "    - {domain: calendar, platform: caldav, unique_id: moved-away}\n"
    )
    haso.house.add_entity(make_entity("calendar.family", platform="caldav", unique_id="elm-family"))

    ended = await haso("lint", environ=haso.environ() | {"HASO_MCP_HOUSEHOLD_FILE": str(household)})

    errors, summary = _findings(ended.out)
    assert ended.code == cli.EXIT_FINDINGS
    assert summary.startswith("1 problem found: 4 clients, 20 references checked, ")
    assert errors == [
        f"{household}: calendar calendar/caldav/moved-away does not resolve to exactly one entity"
    ]


@pytest.mark.parametrize(("mode", "warned"), [(0o700, False), (0o770, True)])
async def test_lint_warns_of_a_notes_directory_that_others_can_write_and_never_fails(
    haso: CommandLine, tmp_path: Path, mode: int, warned: bool
) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    notes.chmod(mode)
    household = tmp_path / "household.yaml"
    household.write_text(f"notes: {{directory: {notes}}}")

    ended = await haso("lint", environ=haso.environ() | {"HASO_MCP_HOUSEHOLD_FILE": str(household)})

    said = [line for line in ended.out.splitlines() if "notes.directory" in line]
    assert ended.code == cli.EXIT_OK
    assert [line.startswith("warning: ") and "chmod go-w" in line for line in said] == (
        [True] if warned else []
    )
    assert str(notes) not in ended.out
