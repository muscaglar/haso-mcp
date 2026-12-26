"""`reach`, `policy-explain` and `lint`: they describe Elm Cottage and change nothing in it."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from haso_house.domain import (
    AnnounceSource,
    AreaId,
    ClampKind,
    ClientEntry,
    ClientsDocument,
    EntityId,
    EntityLimits,
    EntityRef,
    FetchNotifyActions,
    KeyAloneScope,
    ManyWithoutWitness,
    NeverRule,
    NumericClamp,
    RecogniseSentence,
    Recognition,
    RecognitionSource,
    Routine,
    RoutineId,
    Scope,
    WeatherConfig,
    WitnessScope,
)
from haso_house.ports import HouseEventListener, HouseUnavailableError, Unsubscribe
from haso_house.testing import KITCHEN_SPEAKER, Elm, FakeHaLink, make_entity
from haso_mcp.app import cli
from tests.cli.conftest import CommandLine

GOLDEN_REACH = Path(__file__).parents[1] / "integration_core" / "golden" / "key_alone_reach.txt"
ELM_CLIENTS_FILE = Path(__file__).parents[1] / "fixtures" / "elm_clients.yaml"
NOWHERE = "elm-not-in-the-house"
KITCHEN_SPEAKER_DEVICE = "device-kitchen-speaker"
"""The device of Elm Cottage's kitchen speaker, which is the kitchen node's anchor."""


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
        "kitchen-node: with no witness it reaches 7 entities through 11 services, "
        "at most 6 in one request (12 with a witness)",
        "lounge-node: with no witness it reaches 8 entities through 12 services, "
        "at most 6 in one request; more is asked about, up to 12 after a yes "
        "(no witness is set up)",
        "laptop: with no witness it reaches 0 entities through 0 services",
        "retired-node: with no witness it reaches 0 entities through 0 services",
    ]
    assert haso.link.service_calls == ()


async def test_reach_says_the_caps_each_client_meets_so_the_owner_sees_what_he_chose(
    haso: CommandLine,
) -> None:
    haso.policy = replace(haso.policy, limits=EntityLimits(16, 20))
    lowered = replace(haso.clients.entries[0].client.key_alone, max_entities=4)
    haso.clients = _kitchen_node(haso.clients, key_alone=lowered)

    ended = await haso("reach")

    assert ended.code == cli.EXIT_OK
    assert ended.out.encode("utf-8") == GOLDEN_REACH.read_bytes()  # WHAT a key reaches is as it was
    kitchen, lounge, *_ = ended.err.splitlines()
    assert kitchen.endswith("11 services, at most 4 in one request (20 with a witness)")
    assert lounge.endswith(
        "12 services, at most 16 in one request; more is asked about, up to 20 after a yes "
        "(no witness is set up)"
    )


@pytest.mark.parametrize(
    ("limits", "told"),
    [
        (
            EntityLimits(many_without_witness=ManyWithoutWitness.REFUSE),
            "at most 6 in one request; more is refused (no witness is set up)",
        ),
        (EntityLimits(16, 16), "at most 16 in one request; more is refused (no witness is set up)"),
        (
            EntityLimits(6, 64),
            "at most 6 in one request; more is asked about, up to 32 after a yes "
            "(no witness is set up)",
        ),
    ],
)
async def test_reach_says_whether_many_at_once_is_asked_about_or_refused(
    haso: CommandLine, limits: EntityLimits, told: str
) -> None:
    haso.policy = replace(haso.policy, limits=limits)

    ended = await haso("reach")

    kitchen, lounge, *_ = ended.err.splitlines()
    assert ended.out.encode("utf-8") == GOLDEN_REACH.read_bytes()
    assert lounge.endswith(f"12 services, {told}")  # the lounge speaker has no confirm button
    assert kitchen.endswith(f"({limits.witness_max_entities} with a witness)")  # it has one


async def test_a_client_cap_above_the_policys_is_one_line_naming_key_and_bound_and_exit_2(
    haso: CommandLine,
) -> None:
    raised = replace(haso.clients.entries[0].client.key_alone, max_entities=7)
    haso.clients = _kitchen_node(haso.clients, key_alone=raised)

    ended = await haso("reach")  # `lint` and `policy-explain` load the clients the same way

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")
    assert ended.err == (
        "haso-mcp: the clients document was not loaded: clients[0].key_alone.max_entities: must "
        "not be above key_alone_max_entities of policy.yaml (6): a client can only lower it\n"
    )


@pytest.mark.parametrize(
    ("written", "told"),
    [
        ("{key_alone_max_entities: 33}", "limits.key_alone_max_entities: must be 1 to 32"),
        (
            "{key_alone_max_entities: 16}",
            "limits.witness_max_entities: must be at least key_alone_max_entities and at most 64 "
            "(12 when not written)",
        ),
        ("{witness_max_entities: twelve}", "limits.witness_max_entities: must be a whole number"),
    ],
)
async def test_lint_reports_a_cap_outside_its_bounds_like_any_policy_error(
    haso: CommandLine, written: str, told: str
) -> None:
    policy_file = haso.root / "policy.yaml"
    policy_file.write_text(f"serial: 8\nlimits: {written}\n", encoding="utf-8")
    haso.policy_from_file = True

    ended = await haso("lint")

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")
    assert ended.err == f"haso-mcp: policy file {policy_file}: {told}\n"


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


@pytest.mark.parametrize(
    ("device_class", "warnings", "covers"),
    [(None, ["cover.study_hatch"], "1 cover"), ("shutter", [], "0 covers")],
    ids=["elm-cottage-as-it-is", "once-its-hatch-has-a-device-class"],
)
async def test_a_clean_house_still_gets_an_answer_and_a_warning_for_a_cover_of_no_class(
    haso: CommandLine, device_class: str | None, warnings: list[str], covers: str
) -> None:
    if device_class is not None:  # the first row is Elm Cottage untouched
        haso.house.add_entity(make_entity("cover.study_hatch", device_class=device_class))

    ended = await haso("lint")

    *warned, label, media, summary = ended.out.splitlines()
    assert ended.code == cli.EXIT_OK
    assert label.startswith("warning: the label haso_witness, ")  # the cottage has not used it yet
    assert media.startswith("warning: soft_confirm.when_media_playing ")  # nor does any node say so
    assert [line.split(": ")[:2] for line in warned] == [["warning", name] for name in warnings]
    assert all("treated as NEVER until you give it one" in line for line in warned)
    assert summary == (
        f"no problems found: 4 clients, 20 references checked, {covers} without a device class"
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
        clamps=(NumericClamp("elm.one_speaker", ClampKind.SET_VOLUME, 0.0, 30.0, entity=gone),),
        never=(
            NeverRule("elm.gone", domain="light", platform="intercom", unique_id=NOWHERE),
            NeverRule("elm.no_fans", domain="fan"),  # pins no one entity: nothing to resolve
        ),
        weather=WeatherConfig(EntityRef("weather", "met", NOWHERE)),
    )

    ended = await haso("lint")

    clients, policy = haso.root / "clients.yaml", haso.root / "policy.yaml"
    unresolved = f"{NOWHERE} does not resolve to exactly one entity"
    errors, summary = _findings(ended.out)
    assert ended.code == cli.EXIT_FINDINGS
    assert summary.startswith("12 problems found: 4 clients, ")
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
        f"{policy}: weather: entity weather/met/{unresolved}",
        f"{policy}: never elm.gone: pins no entity of the house, so it protects nothing",
    ]
    hashes = [key.sha256 for entry in haso.clients.entries for key in entry.keys]
    assert not [sha256 for sha256 in hashes if sha256 in ended.out]


async def test_lint_names_an_audited_scene_that_sets_more_than_it_was_reviewed_for(
    haso: CommandLine,
) -> None:
    sets = [Elm.kitchen_ceiling, Elm.lounge_blind, Elm.front_door]
    haso.house.set_state(EntityId("scene.kitchen_cooking"), "unknown", entity_id=[*sets])
    haso.house.set_state(EntityId("scene.lounge_movie"), "unknown", entity_id=None)

    ended = await haso("lint")

    errors, _ = _findings(ended.out)
    policy = haso.root / "policy.yaml"
    assert ended.code == cli.EXIT_FINDINGS
    assert errors == [
        f"{policy}: audited_scenes: scene.kitchen_cooking sets cover.lounge_blind, "
        "lock.front_door, which its entry does not cover: take that out of the scene, or name "
        "the domain under `holds` (nothing on the NEVER list can be named)",
        f"{policy}: audited_scenes: scene.lounge_movie does not list what it sets",
    ]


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


@pytest.mark.parametrize(
    ("area", "device_id", "why"),
    [
        ("lounge", KITCHEN_SPEAKER_DEVICE, "it stands in lounge, not in kitchen"),
        (None, KITCHEN_SPEAKER_DEVICE, "it stands in no area, not in kitchen"),
        ("kitchen", None, "it has no device"),
        ("kitchen", KITCHEN_SPEAKER_DEVICE, None),
    ],
    ids=["another-room", "no-area", "no-device", "where-the-client-is"],
)
async def test_lint_warns_of_an_anchor_the_fast_path_ignores_and_never_fails(
    haso: CommandLine, area: str | None, device_id: str | None, why: str | None
) -> None:
    # It resolves, so nothing else in `lint` speaks up; yet a sentence that names no room then
    # never gets the kitchen (`FastPathPlanner` sends no device for such an anchor).
    speaker = make_entity(
        "media_player.kitchen_speaker",
        unique_id=KITCHEN_SPEAKER.unique_id,
        area=area,
        device_id=device_id,
    )
    haso.house.add_entity(speaker)

    ended = await haso("lint")

    about = [line for line in ended.out.splitlines() if " anchor " in line]
    assert ended.code == cli.EXIT_OK
    assert ended.out.splitlines()[-1].startswith("no problems found: 4 clients, 20 references ")
    assert about == (
        []
        if why is None
        else [
            "warning: client kitchen-node: anchor media_player.kitchen_speaker is ignored: "
            f"{why}; a sentence that names no area will miss on the fast path"
        ]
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


# ------------------------------------------------------- what none of them leaves behind


async def test_no_evaluating_command_leaves_a_record_in_the_servers_audit_trail(
    haso: CommandLine,
) -> None:
    # The server runs beside them on the same data_dir. A `clients_loaded` record there is how an
    # owner proves a revocation took effect: a `lint` by hand must not be able to forge one.
    explain = ("policy-explain", "--client", "kitchen-node", "--action")
    for argv in (("lint",), ("reach",), (*explain, _action("light.kitchen_ceiling"))):
        assert (await haso(*argv)).code == cli.EXIT_OK

    assert haso.audit.records == []


# ------------------------------------------------------------ what none of them works without


async def test_a_home_assistant_that_cannot_be_reached_is_one_line_and_exit_2(
    haso: CommandLine,
) -> None:
    haso.link = FakeHaLink(haso.house, haso.clock, connected=False)

    ended = await haso("lint", passing_s=60.0)  # every evaluating command waits the same way

    assert (ended.code, ended.out) == (cli.EXIT_UNUSABLE, "")
    assert ended.err.startswith("haso-mcp: ")
    assert ended.err.count("\n") == 1


class _DeafLink(FakeHaLink):
    """A link that turns the house mirror away: it ends on its own at once.

    The command itself listens first (for why the link goes down), and is let in.
    """

    listeners = 0

    def listen(self, listener: HouseEventListener) -> Unsubscribe:
        self.listeners += 1
        if self.listeners > 1:
            raise RuntimeError("not a message anybody may see")
        return super().listen(listener)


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


async def test_lint_reports_a_listed_calendar_and_a_to_do_list_the_house_does_not_have(
    haso: CommandLine, tmp_path: Path
) -> None:
    household = tmp_path / "household.yaml"
    household.write_text(
        "calendar:\n  calendars:\n"
        "    - {domain: calendar, platform: caldav, unique_id: elm-family}\n"
        "    - {domain: calendar, platform: caldav, unique_id: moved-away}\n"
        "todo:\n  lists:\n"
        "    - {name: shop, entity: {domain: todo, platform: local_todo, unique_id: elm-shop}}\n"
        "    - {name: jobs, entity: {domain: todo, platform: local_todo, unique_id: moved-away}}\n"
    )
    haso.house.add_entity(make_entity("calendar.family", platform="caldav", unique_id="elm-family"))
    haso.house.add_entity(make_entity("todo.shopping", platform="local_todo", unique_id="elm-shop"))

    ended = await haso("lint", environ=haso.environ() | {"HASO_MCP_HOUSEHOLD_FILE": str(household)})

    errors, summary = _findings(ended.out)
    assert ended.code == cli.EXIT_FINDINGS
    assert summary.startswith("2 problems found: 4 clients, 24 references checked, ")
    unresolved = "does not resolve to exactly one entity"
    assert errors == [
        f"{household}: calendar calendar/caldav/moved-away {unresolved}",
        f"{household}: todo list jobs: todo/local_todo/moved-away {unresolved}",
    ]


async def test_lint_reports_a_phone_that_home_assistant_has_no_action_for_and_sends_nothing(
    haso: CommandLine, tmp_path: Path
) -> None:
    household = tmp_path / "household.yaml"
    household.write_text(
        "phones:\n  people:\n"
        "    - {name: Alice, notify: mobile_app_alice_phone}\n"
        "    - {name: Ben, notify: mobile_app_bens_phone}\n"
    )
    haso.house.phones |= {"mobile_app_alice_phone": [], "mobile_app_ben_phone": []}

    ended = await haso("lint", environ=haso.environ() | {"HASO_MCP_HOUSEHOLD_FILE": str(household)})

    errors, summary = _findings(ended.out)
    assert ended.code == cli.EXIT_FINDINGS
    assert errors == [
        f"{household}: phones Ben: Home Assistant has no action notify.mobile_app_bens_phone"
    ]
    assert summary.startswith("1 problem found: 4 clients, 22 references checked, ")
    assert not any(haso.house.phones.values()), "a phone is never sent a note to find out"


async def test_lint_does_not_ask_for_the_phones_of_a_house_that_lists_none(
    haso: CommandLine,
) -> None:
    await haso("lint")

    assert not [each for each in haso.link.asked if isinstance(each, FetchNotifyActions)]


@pytest.mark.parametrize("furnished", [True, False], ids=["there", "set-up-again"])
async def test_lint_reports_a_speech_script_the_house_does_not_have(
    haso: CommandLine, tmp_path: Path, furnished: bool
) -> None:
    household = tmp_path / "household.yaml"
    household.write_text(
        "speech:\n"
        "  script: {domain: script, platform: script, unique_id: elm-speak-in-room}\n"
        "  rooms: [{name: Kitchen}]\n"
    )
    if furnished:
        speaker = make_entity("script.speak", platform="script", unique_id="elm-speak-in-room")
        haso.house.add_entity(speaker)

    ended = await haso("lint", environ=haso.environ() | {"HASO_MCP_HOUSEHOLD_FILE": str(household)})

    errors, summary = _findings(ended.out)
    unresolved = "script/script/elm-speak-in-room does not resolve to exactly one entity"
    assert errors == ([] if furnished else [f"{household}: speech script: {unresolved}"])
    assert ended.code == (cli.EXIT_OK if furnished else cli.EXIT_FINDINGS)
    assert ", 21 references checked, " in summary, "the script is one more reference"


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
