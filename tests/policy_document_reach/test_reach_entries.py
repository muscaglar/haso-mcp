"""What the reach generator makes of the explainer's answers, and how the list is rendered."""

from __future__ import annotations

import pytest

from haso_house.domain import (
    CLAMPED_KEY_ALONE_SERVICES,
    ActionKind,
    ClampKind,
    ClientId,
    ConfirmationKind,
    DecisionOutcome,
    EntityId,
    EntityRef,
    EntityVerdict,
    HouseService,
    LookPart,
    NumericClamp,
    PolicyDocument,
    PolicyExplanation,
    ReachEntry,
    ReasonCode,
    Routine,
    RoutineId,
    Tier,
    VerdictRule,
)
from haso_house.policy import ANY_COLOR, ReachError, render_reach
from haso_house.testing import Elm, FakeClock, elm_policy, elm_snapshot, kitchen_node, lounge_node
from tests.policy_document_reach.reach_script import Answers, generate_with, within_reach

# ------------------------------------------------------------------------------------------------
# The reach generator: which of the explainer's answers become a line, and what the line says.
# ------------------------------------------------------------------------------------------------

SNAPSHOT = elm_snapshot(FakeClock())
DOCUMENT = elm_policy()
HEATING, VOLUME, WHITE = DOCUMENT.clamps
KITCHEN = kitchen_node()
LOUNGE = lounge_node()
KITCHEN_ID = ClientId("kitchen-node")
LOUNGE_ID = ClientId("lounge-node")
GOODNIGHT = RoutineId("goodnight")
AREA = VerdictRule.KEY_ALONE_AREA
CEILING_ON = (KITCHEN_ID, Elm.kitchen_ceiling, ActionKind.TURN_ON)
GOODNIGHT_RUN = (KITCHEN_ID, GOODNIGHT, None)
CEILING_VERDICT = (EntityVerdict(Elm.kitchen_ceiling, Tier.KEY_ALONE, AREA),)


def test_a_key_alone_approval_becomes_one_line_per_service_it_would_call() -> None:
    answers: Answers = {
        CEILING_ON: within_reach(Elm.kitchen_ceiling, AREA, HouseService.LIGHT_TURN_ON),
        (KITCHEN_ID, Elm.kitchen_speaker, ActionKind.MEDIA_PLAY): within_reach(
            Elm.kitchen_speaker, AREA, HouseService.MEDIA_PLAY, HouseService.MEDIA_PAUSE
        ),
    }

    entries, _ = generate_with(answers, (KITCHEN,), DOCUMENT, SNAPSHOT)

    assert entries == (
        ReachEntry(KITCHEN_ID, Elm.kitchen_ceiling, HouseService.LIGHT_TURN_ON, AREA),
        ReachEntry(KITCHEN_ID, Elm.kitchen_speaker, HouseService.MEDIA_PAUSE, AREA),
        ReachEntry(KITCHEN_ID, Elm.kitchen_speaker, HouseService.MEDIA_PLAY, AREA),
    )


def test_a_soft_confirmation_is_within_reach_because_the_client_answers_it_itself() -> None:
    shared = VerdictRule.KEY_ALONE_SHARED
    answers: Answers = {
        (KITCHEN_ID, Elm.hallway_ceiling, ActionKind.TURN_OFF): within_reach(
            Elm.hallway_ceiling, shared, HouseService.LIGHT_TURN_OFF, soft=True
        )
    }

    entries, _ = generate_with(answers, (KITCHEN,), DOCUMENT, SNAPSHOT)

    assert entries == (
        ReachEntry(KITCHEN_ID, Elm.hallway_ceiling, HouseService.LIGHT_TURN_OFF, shared),
    )


@pytest.mark.parametrize(
    ("outcome", "tier", "reason", "confirmation"),
    [
        pytest.param(DecisionOutcome.APPROVED, Tier.WITNESS, None, None, id="witness tier"),
        pytest.param(
            DecisionOutcome.REFUSED, Tier.NEVER, ReasonCode.NEVER_TIER, None, id="never tier"
        ),
        pytest.param(
            DecisionOutcome.REFUSED,
            Tier.KEY_ALONE,
            ReasonCode.UNSUPPORTED_ACTION,
            None,
            id="key-alone but refused",
        ),
        pytest.param(
            DecisionOutcome.NEEDS_CONFIRMATION,
            Tier.KEY_ALONE,
            ReasonCode.WITNESS_REQUIRED,
            ConfirmationKind.WITNESS,
            id="key-alone but waiting for a witness",
        ),
        pytest.param(DecisionOutcome.APPROVED, None, None, None, id="no tier at all"),
        pytest.param(
            DecisionOutcome.NEEDS_CONFIRMATION,
            Tier.WITNESS,
            ReasonCode.WITNESS_REQUIRED,
            None,
            id="witness tier, whoever confirms",
        ),
    ],
)
def test_an_answer_that_is_not_key_alone_and_allowed_produces_nothing(
    outcome: DecisionOutcome,
    tier: Tier | None,
    reason: ReasonCode | None,
    confirmation: ConfirmationKind | None,
) -> None:
    # Each answer names a verdict and a service, so it WOULD be a line if its tier or outcome
    # were not looked at.
    answer = PolicyExplanation(
        outcome,
        tier,
        reason,
        confirmation,
        CEILING_VERDICT,
        policy_serial=7,
        services=(HouseService.LIGHT_TURN_ON,),
    )

    entries, _ = generate_with({CEILING_ON: answer}, (KITCHEN,), DOCUMENT, SNAPSHOT)

    assert entries == ()


@pytest.mark.parametrize(
    ("question", "named"),
    [(CEILING_ON, "turn_on on light.kitchen_ceiling"), (GOODNIGHT_RUN, "routine goodnight")],
    ids=["an entity", "a routine"],
)
def test_a_key_alone_confirmation_that_does_not_say_who_confirms_stops_the_generation(
    question: tuple[str, str, ActionKind | None], named: str
) -> None:
    # Only an explicit WITNESS puts a key-alone answer out of reach. An engine that forgot to
    # say SOFT must not make every such line vanish from the list without a sound.
    unreadable = PolicyExplanation(
        DecisionOutcome.NEEDS_CONFIRMATION,
        Tier.KEY_ALONE,
        ReasonCode.SOFT_CONFIRMATION_REQUIRED,
        None,
        CEILING_VERDICT,
        policy_serial=7,
        services=(HouseService.LIGHT_TURN_ON,),
    )

    with pytest.raises(ReachError, match=f"kitchen-node, {named}: a confirmation of no stated"):
        generate_with({question: unreadable}, (KITCHEN,), DOCUMENT, SNAPSHOT)


def test_a_key_alone_routine_is_listed_with_its_id_and_its_scripts_entity_id() -> None:
    routine_rule = VerdictRule.KEY_ALONE_ROUTINE
    welcome = PolicyExplanation(
        DecisionOutcome.NEEDS_CONFIRMATION,
        Tier.WITNESS,
        ReasonCode.WITNESS_REQUIRED,
        ConfirmationKind.WITNESS,
        (EntityVerdict(Elm.goodnight, Tier.WITNESS, VerdictRule.WITNESS_SERVICE),),
        policy_serial=7,
        services=(HouseService.SCRIPT_TURN_ON,),
    )
    answers: Answers = {
        (KITCHEN_ID, GOODNIGHT, None): within_reach(
            Elm.goodnight, routine_rule, HouseService.SCRIPT_TURN_ON
        ),
        (KITCHEN_ID, RoutineId("welcome_home"), None): welcome,
    }

    entries, _ = generate_with(answers, (KITCHEN,), DOCUMENT, SNAPSHOT)

    assert entries == (
        ReachEntry(
            KITCHEN_ID, Elm.goodnight, HouseService.SCRIPT_TURN_ON, routine_rule, routine=GOODNIGHT
        ),
    )


def test_a_routine_line_names_the_script_the_snapshot_resolves_whatever_the_verdicts_say() -> None:
    # Nothing obliges an explainer to give a routine a verdict, and the list must not depend on it.
    bare = PolicyExplanation(
        DecisionOutcome.APPROVED,
        Tier.KEY_ALONE,
        None,
        None,
        verdicts=(),
        policy_serial=7,
        services=(HouseService.SCRIPT_TURN_ON,),
    )

    entries, _ = generate_with({(LOUNGE_ID, GOODNIGHT, None): bare}, (LOUNGE,), DOCUMENT, SNAPSHOT)

    assert [(entry.entity_id, entry.rule, entry.routine) for entry in entries] == [
        (Elm.goodnight, VerdictRule.KEY_ALONE_ROUTINE, GOODNIGHT)
    ]


def test_a_key_alone_routine_whose_script_is_not_in_the_house_stops_the_generation() -> None:
    vanished = Routine(
        RoutineId("vanished"), EntityRef("script", "script", "elm-vanished"), "Done."
    )
    document = PolicyDocument(serial=8, routines=(vanished,))
    answer = within_reach(Elm.goodnight, VerdictRule.KEY_ALONE_ROUTINE, HouseService.SCRIPT_TURN_ON)

    with pytest.raises(ReachError, match="routine vanished"):
        generate_with({(KITCHEN_ID, "vanished", None): answer}, (KITCHEN,), document, SNAPSHOT)


def test_bounds_are_the_clamp_of_the_verdict_and_only_a_volume_or_set_point_has_any() -> None:
    answers: Answers = {
        CEILING_ON: within_reach(Elm.kitchen_ceiling, AREA, HouseService.LIGHT_TURN_ON),
        (KITCHEN_ID, Elm.kitchen_speaker, ActionKind.MUTE): within_reach(
            Elm.kitchen_speaker, AREA, HouseService.MEDIA_VOLUME_MUTE
        ),
        (KITCHEN_ID, Elm.kitchen_speaker, ActionKind.SET_VOLUME): within_reach(
            Elm.kitchen_speaker, AREA, HouseService.MEDIA_VOLUME_SET, clamp=VOLUME
        ),
        (LOUNGE_ID, Elm.lounge_thermostat, ActionKind.SET_TEMPERATURE): within_reach(
            Elm.lounge_thermostat, AREA, HouseService.CLIMATE_SET_TEMPERATURE, clamp=HEATING
        ),
    }

    entries, _ = generate_with(answers, (KITCHEN, LOUNGE), DOCUMENT, SNAPSHOT)

    assert [(entry.service, entry.bounds) for entry in entries] == [
        (HouseService.LIGHT_TURN_ON, None),
        (HouseService.MEDIA_VOLUME_MUTE, None),
        (HouseService.MEDIA_VOLUME_SET, "0..40, 60 when stated"),
        (HouseService.CLIMATE_SET_TEMPERATURE, "16..21, 23 when stated"),
    ]
    assert {entry.service for entry in entries if entry.bounds} == CLAMPED_KEY_ALONE_SERVICES


@pytest.mark.parametrize(
    ("clamp", "text"),
    [
        (NumericClamp("plain", ClampKind.SET_VOLUME, 0.0, 40.0), "0..40"),
        (NumericClamp("same", ClampKind.SET_VOLUME, 5.0, 40.0, stated_maximum=40.0), "5..40"),
        (
            NumericClamp("fine", ClampKind.SET_VOLUME, 16.5, 21.25, stated_maximum=23.5),
            "16.5..21.25, 23.5 when stated",
        ),
        (NumericClamp("cold", ClampKind.SET_VOLUME, -5.0, 0.0), "-5..0"),
        (
            NumericClamp("exact", ClampKind.SET_VOLUME, 16.123456789, 1234567.0),
            "16.123456789..1234567",
        ),
    ],
)
def test_bounds_read_as_a_person_would_write_them(clamp: NumericClamp, text: str) -> None:
    question = (KITCHEN_ID, Elm.kitchen_speaker, ActionKind.SET_VOLUME)
    answer = within_reach(Elm.kitchen_speaker, AREA, HouseService.MEDIA_VOLUME_SET, clamp=clamp)

    entries, _ = generate_with({question: answer}, (KITCHEN,), DOCUMENT, SNAPSHOT)

    assert [entry.bounds for entry in entries] == [text]


@pytest.mark.parametrize(
    ("client_id", "entity_id", "kind", "service"),
    [
        (KITCHEN_ID, Elm.kitchen_speaker, ActionKind.SET_VOLUME, HouseService.MEDIA_VOLUME_SET),
        (
            LOUNGE_ID,
            Elm.lounge_thermostat,
            ActionKind.SET_TEMPERATURE,
            HouseService.CLIMATE_SET_TEMPERATURE,
        ),
    ],
)
def test_a_volume_or_set_point_within_reach_with_no_clamp_stops_the_generation(
    client_id: ClientId, entity_id: EntityId, kind: ActionKind, service: HouseService
) -> None:
    # Without a clamp these need a witness. An explainer that says otherwise has a hole in it,
    # and a line without bounds would hide the hole from the reviewer.
    answer = within_reach(entity_id, AREA, service)

    with pytest.raises(ReachError, match="with no clamp"):
        generate_with({(client_id, entity_id, kind): answer}, (KITCHEN, LOUNGE), DOCUMENT, SNAPSHOT)


def test_a_reachable_answer_with_no_verdict_for_the_entity_stops_the_generation() -> None:
    elsewhere = within_reach(Elm.lounge_lamp, AREA, HouseService.LIGHT_TURN_ON)

    with pytest.raises(ReachError, match="no verdict says why"):
        generate_with({CEILING_ON: elsewhere}, (KITCHEN,), DOCUMENT, SNAPSHOT)


@pytest.mark.parametrize(
    "question", [CEILING_ON, (KITCHEN_ID, GOODNIGHT, None)], ids=["an entity", "a routine"]
)
def test_a_reachable_answer_that_names_no_service_stops_the_generation(
    question: tuple[str, str, ActionKind | None],
) -> None:
    silent = within_reach(Elm.kitchen_ceiling, AREA)

    with pytest.raises(ReachError, match="no service says how"):
        generate_with({question: silent}, (KITCHEN,), DOCUMENT, SNAPSHOT)


def test_the_list_is_sorted_and_says_each_thing_once() -> None:
    # Switching a light on and setting its brightness are the same service: one line, not two.
    answers: Answers = {
        (LOUNGE_ID, Elm.lounge_lamp, ActionKind.TURN_ON): within_reach(
            Elm.lounge_lamp, AREA, HouseService.LIGHT_TURN_ON
        ),
        CEILING_ON: within_reach(Elm.kitchen_ceiling, AREA, HouseService.LIGHT_TURN_ON),
        (KITCHEN_ID, Elm.kitchen_ceiling, ActionKind.SET_BRIGHTNESS): within_reach(
            Elm.kitchen_ceiling, AREA, HouseService.LIGHT_TURN_ON
        ),
        (KITCHEN_ID, Elm.kitchen_ceiling, ActionKind.TURN_OFF): within_reach(
            Elm.kitchen_ceiling, AREA, HouseService.LIGHT_TURN_OFF
        ),
    }

    entries, _ = generate_with(answers, (LOUNGE, KITCHEN), DOCUMENT, SNAPSHOT)

    assert [(entry.client_id, entry.entity_id, entry.service) for entry in entries] == [
        (KITCHEN_ID, Elm.kitchen_ceiling, HouseService.LIGHT_TURN_OFF),
        (KITCHEN_ID, Elm.kitchen_ceiling, HouseService.LIGHT_TURN_ON),
        (LOUNGE_ID, Elm.lounge_lamp, HouseService.LIGHT_TURN_ON),
    ]


# ------------------------------------------------------------------------------------------------
# The rendering of a reach list: the text a person reviews and a golden file pins.
# ------------------------------------------------------------------------------------------------

ENTRIES = (
    ReachEntry(
        LOUNGE_ID,
        EntityId("climate.lounge"),
        HouseService.CLIMATE_SET_TEMPERATURE,
        AREA,
        bounds="16..21, 23 when stated",
    ),
    ReachEntry(
        KITCHEN_ID,
        EntityId("script.goodnight"),
        HouseService.SCRIPT_TURN_ON,
        VerdictRule.KEY_ALONE_ROUTINE,
        routine=RoutineId("goodnight"),
    ),
    ReachEntry(KITCHEN_ID, EntityId("light.kitchen_ceiling"), HouseService.LIGHT_TURN_ON, AREA),
    ReachEntry(KITCHEN_ID, EntityId("light.kitchen_ceiling"), HouseService.LIGHT_TURN_OFF, AREA),
    ReachEntry(
        KITCHEN_ID,
        EntityId("light.hallway_ceiling"),
        HouseService.LIGHT_TURN_ON,
        VerdictRule.KEY_ALONE_SHARED,
    ),
    ReachEntry(
        KITCHEN_ID,
        EntityId("media_player.radio"),
        HouseService.MEDIA_VOLUME_SET,
        AREA,
        bounds="0..40, 60 when stated",
    ),
    ReachEntry(KITCHEN_ID, EntityId("light.kitchen_ceiling"), HouseService.LIGHT_TURN_ON, AREA),
)

RENDERED = """\
kitchen-node light.hallway_ceiling light.turn_on key_alone_shared
kitchen-node light.kitchen_ceiling light.turn_off key_alone_area
kitchen-node light.kitchen_ceiling light.turn_on key_alone_area
kitchen-node media_player.radio media_player.volume_set key_alone_area [0..40, 60 when stated]
kitchen-node script.goodnight script.turn_on key_alone_routine via goodnight
lounge-node climate.lounge climate.set_temperature key_alone_area [16..21, 23 when stated]
"""


@pytest.mark.parametrize(
    ("entries", "rendered"),
    [
        pytest.param(ENTRIES, RENDERED, id="sorted, a line per entry, each entry once"),
        pytest.param(ENTRIES[::-1], RENDERED, id="in whatever order the entries arrive"),
        pytest.param((), "", id="a key with no reach renders as nothing at all"),
    ],
)
def test_a_list_renders_as_the_text_a_person_reviews(
    entries: tuple[ReachEntry, ...], rendered: str
) -> None:
    # Every line of RENDERED stands on its own, so that one key can be picked out of the list.
    assert render_reach(entries) == rendered


def test_entries_that_differ_only_in_bounds_or_routine_are_both_kept_in_a_fixed_order() -> None:
    speaker = EntityId("media_player.radio")
    loud = ReachEntry(KITCHEN_ID, speaker, HouseService.MEDIA_VOLUME_SET, AREA, bounds="0..60")
    quiet = ReachEntry(KITCHEN_ID, speaker, HouseService.MEDIA_VOLUME_SET, AREA, bounds="0..40")

    assert render_reach((loud, quiet)) == render_reach((quiet, loud))
    assert render_reach((loud, quiet)).splitlines() == [
        "kitchen-node media_player.radio media_player.volume_set key_alone_area [0..40]",
        "kitchen-node media_player.radio media_player.volume_set key_alone_area [0..60]",
    ]


# ------------------------------------------------------------------------------------------------
# A look: a white is printed with its clamp, a colour as "any colour", and only what is sent.
# ------------------------------------------------------------------------------------------------

TABLE = EntityId("light.kitchen_table")
WHITE_ASKED = (KITCHEN_ID, TABLE, LookPart.COLOR_TEMP)
COLOUR_ASKED = (KITCHEN_ID, TABLE, LookPart.COLOR)
LIGHT_ON = HouseService.LIGHT_TURN_ON


def test_a_white_is_printed_with_its_clamp_and_a_colour_as_any_colour() -> None:
    answers: Answers = {
        WHITE_ASKED: within_reach(TABLE, AREA, LIGHT_ON, clamp=WHITE),
        COLOUR_ASKED: within_reach(TABLE, AREA, LIGHT_ON),
    }

    entries, _ = generate_with(answers, (KITCHEN,), DOCUMENT, SNAPSHOT)

    assert render_reach(entries) == (
        "kitchen-node light.kitchen_table light.turn_on key_alone_area [2200..6500]\n"
        f"kitchen-node light.kitchen_table light.turn_on key_alone_area [{ANY_COLOR}]\n"
    )


def test_a_part_the_light_could_not_take_is_no_reach_of_its_own() -> None:
    # A white light asked for a colour is only switched on: what `turn_on` reaches already.
    answers: Answers = {
        WHITE_ASKED: within_reach(TABLE, AREA, LIGHT_ON, left_out=frozenset({LookPart.COLOR_TEMP})),
        COLOUR_ASKED: within_reach(TABLE, AREA, LIGHT_ON, left_out=frozenset({LookPart.COLOR})),
    }

    entries, _ = generate_with(answers, (KITCHEN,), DOCUMENT, SNAPSHOT)

    assert [(entry.service, entry.bounds) for entry in entries] == [(LIGHT_ON, None)]


def test_a_white_within_reach_with_no_clamp_stops_the_generation() -> None:
    # Without a clamp a white needs a witness, as a set-point does: an explainer that says
    # otherwise has a hole in it, and a line without bounds would hide it.
    with pytest.raises(ReachError, match="with no clamp"):
        generate_with(
            {WHITE_ASKED: within_reach(TABLE, AREA, LIGHT_ON)}, (KITCHEN,), DOCUMENT, SNAPSHOT
        )
