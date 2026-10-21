"""`set_light` before the engine: each light is sent what it can take, inside the owner's bounds.

A white is a number, so it needs a clamp to run on the key alone, as a set-point does; a colour is
no number, and runs on the key alone only where policy.yaml opens colours. Everything else (size,
scope, NEVER, labels, taint) holds a look as it holds any action. Each rule that raises a look to
the witness has a test here that would approve on the key alone without it.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    Approved,
    ClampKind,
    ConfirmationKind,
    DecisionOutcome,
    EntityId,
    HouseService,
    LightLook,
    LookPart,
    NumericClamp,
    PolicyDocument,
    ReasonCode,
    SessionId,
    Tier,
    TurnClaims,
    ValueAdjustment,
    VerdictRule,
)
from haso_house.testing import Elm, elm_policy, kitchen_node, make_entity
from tests.policy_engine.bench import Bench, approved, asked, lit_light, propose, refused

B, T, C = LookPart.BRIGHTNESS, LookPart.COLOR_TEMP, LookPart.COLOR
ON = HouseService.LIGHT_TURN_ON
TABLE, CEILING, COUNTER = "light.kitchen_table", "light.kitchen_ceiling", "light.kitchen_counter"
"""The kitchen's lights: colour and white, a white that warms and cools, a plug that switches."""
RED, ORANGE = (255, 0, 0), (255, 140, 0)
KITCHEN = kitchen_node()

WITHOUT_COLOURS = replace(elm_policy(), colors_key_alone=False)
"""Elm Cottage's policy had its owner not opened colours to a key."""
WITHOUT_A_WHITE_CLAMP = replace(
    elm_policy(),
    clamps=tuple(c for c in elm_policy().clamps if c.kind is not ClampKind.SET_COLOR_TEMP),
)
"""Elm Cottage's policy with no `set_color_temp` clamp."""


def _sent(decision: Approved) -> dict[str, dict[str, object]]:
    """Each light of an approval, and the data its call carries."""
    calls = decision.action.calls
    assert {call.service for call in calls} == {ON}
    return {target: dict(call.data) for call in calls for target in call.entity_ids}


def _rule(bench: Bench, entity_id: str, look: LightLook) -> VerdictRule:
    """The rule `policy_explain` names for one light given `look` by the kitchen node."""
    explanation = bench.engine.explain(
        propose(KITCHEN, bench.light(entity_id, look=look)), bench.snapshot
    )
    (verdict,) = explanation.verdicts
    return verdict.rule


# ------------------------------------------------------------------------------------------------
# What each light is sent, and what it is not.
# ------------------------------------------------------------------------------------------------


def test_a_colour_lamp_of_the_callers_own_room_takes_a_colour_on_the_key_alone() -> None:
    bench = Bench.build()

    decision = approved(
        bench.evaluate(propose(KITCHEN, bench.light(TABLE, look=LightLook(color=RED))))
    )

    assert decision.action.tier is Tier.KEY_ALONE
    assert _sent(decision) == {TABLE: {"rgb_color": RED}}
    assert decision.left_out == {}


def test_each_light_is_sent_what_it_can_take_and_what_it_cannot_is_left_out() -> None:
    bench = Bench.build()
    mood = LightLook(brightness=30.0, color_temp=2700.0, color=ORANGE)

    decision = approved(
        bench.evaluate(propose(KITCHEN, bench.light(TABLE, CEILING, COUNTER, look=mood)))
    )

    assert _sent(decision) == {
        TABLE: {"brightness_pct": 30.0, "rgb_color": ORANGE},
        CEILING: {"brightness_pct": 30.0, "color_temp_kelvin": 2700},
        COUNTER: {},  # a plug shown as a light: it is switched on, and no more
    }
    assert len(decision.action.calls) == 3
    # Given both, the white was meant for the lights that cannot show the colour: not left out.
    assert decision.left_out == {EntityId(COUNTER): frozenset({B, T, C})}
    assert decision.action.tier is Tier.KEY_ALONE


def test_lights_that_take_the_same_are_sent_one_call_as_any_action_is() -> None:
    bench = Bench.build()

    decision = approved(
        bench.evaluate(
            propose(
                KITCHEN, bench.light(CEILING, Elm.hallway_ceiling, look=LightLook(color_temp=3000))
            )
        )
    )

    (call,) = decision.action.calls
    assert call.entity_ids == (Elm.hallway_ceiling, Elm.kitchen_ceiling)
    assert call.data == {"color_temp_kelvin": 3000}


def test_a_light_whose_modes_cannot_be_read_is_sent_the_brightness_alone() -> None:
    # A light with no state yet: what set_brightness would send it, and nothing that could turn a
    # colour into an unbounded white on the way.
    unknown = make_entity("light.kitchen_new", area="kitchen", platform="hue")
    bench = Bench.build(extra=[unknown])
    look = LightLook(brightness=40.0, color=RED)

    decision = approved(
        bench.evaluate(propose(KITCHEN, bench.light("light.kitchen_new", look=look)))
    )

    assert _sent(decision) == {"light.kitchen_new": {"brightness_pct": 40.0}}
    assert decision.left_out == {EntityId("light.kitchen_new"): frozenset({C})}


def test_policy_explain_says_what_each_light_leaves_out() -> None:
    bench = Bench.build()
    work = bench.light(TABLE, COUNTER, look=LightLook(brightness=20.0, color=RED))

    explanation = bench.engine.explain(propose(KITCHEN, work), bench.snapshot)

    assert explanation.outcome is DecisionOutcome.APPROVED
    assert explanation.left_out == {EntityId(COUNTER): frozenset({B, C})}
    assert explanation.services == (ON,)


# ------------------------------------------------------------------------------------------------
# A colour, and the owner's word for it.
# ------------------------------------------------------------------------------------------------


def test_without_the_owners_word_a_colour_needs_the_button() -> None:
    bench = Bench.build(WITHOUT_COLOURS)

    decision = asked(
        bench.evaluate(propose(KITCHEN, bench.light(TABLE, look=LightLook(color=RED))))
    )

    assert (decision.kind, decision.tier) == (ConfirmationKind.WITNESS, Tier.WITNESS)
    assert _rule(bench, TABLE, LightLook(color=RED)) is VerdictRule.WITNESS_COLOR
    # The rule is the reason: with colours opened, the same request runs on the key alone.
    assert _rule(Bench.build(), TABLE, LightLook(color=RED)) is VerdictRule.KEY_ALONE_AREA


def test_a_colour_a_light_cannot_show_asks_for_nothing_since_none_is_sent() -> None:
    bench = Bench.build(WITHOUT_COLOURS)
    look = LightLook(brightness=50.0, color=RED)

    decision = approved(bench.evaluate(propose(KITCHEN, bench.light(CEILING, look=look))))

    assert _sent(decision) == {CEILING: {"brightness_pct": 50.0}}
    assert decision.left_out == {EntityId(CEILING): frozenset({C})}


def test_a_white_is_not_a_colour_and_needs_no_word_of_the_owner_for_colours() -> None:
    bench = Bench.build(WITHOUT_COLOURS)

    decision = approved(
        bench.evaluate(propose(KITCHEN, bench.light(TABLE, look=LightLook(color_temp=2700.0))))
    )

    assert _sent(decision) == {TABLE: {"color_temp_kelvin": 2700}}


def test_a_light_labelled_for_the_witness_needs_it_for_a_colour_too() -> None:
    # The owner's way to keep one signal light out of a key's hands while colours are open.
    signal, lit = lit_light("kitchen_signal", "hs", labels=("haso_witness",))
    bench = Bench.build(groups=[(signal, lit)])
    work = bench.light(signal.entity_id, look=LightLook(color=RED))

    decision = asked(bench.evaluate(propose(KITCHEN, work)))

    assert decision.tier is Tier.WITNESS
    assert _rule(bench, signal.entity_id, LightLook(color=RED)) is VerdictRule.WITNESS_LABEL


# ------------------------------------------------------------------------------------------------
# A white is a number: no clamp, no key-alone, and inside the clamp when there is one.
# ------------------------------------------------------------------------------------------------


def test_with_no_clamp_a_white_needs_the_button() -> None:
    bench = Bench.build(WITHOUT_A_WHITE_CLAMP)

    decision = asked(
        bench.evaluate(propose(KITCHEN, bench.light(CEILING, look=LightLook(color_temp=3000.0))))
    )

    assert (decision.kind, decision.tier) == (ConfirmationKind.WITNESS, Tier.WITNESS)
    assert _rule(bench, CEILING, LightLook(color_temp=3000.0)) is VerdictRule.NO_CLAMP
    assert _rule(Bench.build(), CEILING, LightLook(color_temp=3000.0)) is VerdictRule.KEY_ALONE_AREA


def test_an_empty_policy_file_opens_neither_a_white_nor_a_colour() -> None:
    bench = Bench.build(PolicyDocument(serial=1))
    mood = LightLook(color_temp=2700.0, color=RED)

    for light, rule in ((CEILING, VerdictRule.NO_CLAMP), (TABLE, VerdictRule.WITNESS_COLOR)):
        assert _rule(bench, light, mood) is rule
    # A light that takes neither is only switched on: as the key alone always could.
    assert _rule(bench, COUNTER, mood) is VerdictRule.KEY_ALONE_AREA


@pytest.mark.parametrize(
    ("kelvin", "applied"),
    [(1800.0, 2200.0), (9000.0, 6500.0), (2200.0, None), (4000.0, None)],
)
def test_a_white_is_brought_inside_its_clamp_and_the_change_is_reported(
    kelvin: float, applied: float | None
) -> None:
    bench = Bench.build()

    decision = approved(
        bench.evaluate(propose(KITCHEN, bench.light(CEILING, look=LightLook(color_temp=kelvin))))
    )

    (call,) = decision.action.calls
    assert call.data == {"color_temp_kelvin": round(applied or kelvin)}
    expected = None if applied is None else ValueAdjustment("elm.white", kelvin, applied)
    assert decision.adjustment == expected


def test_a_white_said_in_the_turn_may_reach_the_clamps_stated_maximum() -> None:
    white = NumericClamp(
        "elm.white", ClampKind.SET_COLOR_TEMP, 2200.0, 5000.0, stated_maximum=6500.0
    )
    bench = Bench.build(
        replace(WITHOUT_A_WHITE_CLAMP, clamps=(*WITHOUT_A_WHITE_CLAMP.clamps, white))
    )
    said = TurnClaims(SessionId("s-1"), True, False, (), "make the kitchen 6500 kelvin")
    work = bench.light(CEILING, look=LightLook(color_temp=6500.0))

    by_word = approved(bench.evaluate(propose(KITCHEN, work)))
    by_voice = approved(bench.evaluate(propose(KITCHEN, work, claims=said)))

    assert by_word.adjustment == ValueAdjustment("elm.white", 6500.0, 5000.0)
    assert by_voice.adjustment is None


def test_the_brightness_of_a_look_is_held_to_the_brightness_clamp_as_set_brightness_is() -> None:
    dim = NumericClamp("elm.night", ClampKind.SET_BRIGHTNESS, 0.0, 60.0)
    bench = Bench.build(replace(elm_policy(), clamps=(*elm_policy().clamps, dim)))

    decision = approved(
        bench.evaluate(
            propose(KITCHEN, bench.light(TABLE, look=LightLook(brightness=100.0, color=RED)))
        )
    )

    assert _sent(decision) == {TABLE: {"brightness_pct": 60.0, "rgb_color": RED}}
    assert decision.adjustment == ValueAdjustment("elm.night", 100.0, 60.0)


def test_a_clamped_white_a_light_does_not_take_is_not_reported_as_changed() -> None:
    bench = Bench.build()

    decision = approved(
        bench.evaluate(propose(KITCHEN, bench.light(COUNTER, look=LightLook(color_temp=1500.0))))
    )

    assert _sent(decision) == {COUNTER: {}}
    assert decision.adjustment is None
    assert decision.left_out == {EntityId(COUNTER): frozenset({T})}


# ------------------------------------------------------------------------------------------------
# Everything else holds a look as it holds any action.
# ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "look",
    [
        pytest.param(LightLook(brightness=150.0, color=RED), id="too bright"),
        pytest.param(LightLook(color_temp=50000.0), id="a white no clamp brought inside"),
    ],
)
def test_a_part_no_light_could_be_sent_refuses_the_whole_request(look: LightLook) -> None:
    bench = Bench.build(WITHOUT_A_WHITE_CLAMP)

    decision = refused(bench.evaluate(propose(KITCHEN, bench.light(TABLE, COUNTER, look=look))))

    assert decision.reason is ReasonCode.UNSUPPORTED_ACTION


def test_a_look_for_anything_but_a_light_is_unsupported() -> None:
    bench = Bench.build()
    speaker = bench.entities(Elm.kitchen_speaker)
    work = replace(bench.light(TABLE, look=LightLook(color=RED)), entities=speaker)

    decision = refused(bench.evaluate(propose(KITCHEN, work)))

    assert decision.reason is ReasonCode.UNSUPPORTED_ACTION


def test_set_light_without_a_look_is_unsupported() -> None:
    bench = Bench.build()

    decision = refused(bench.evaluate(propose(KITCHEN, bench.light(TABLE))))

    assert decision.reason is ReasonCode.UNSUPPORTED_ACTION


def test_a_door_release_shown_as_a_light_is_never_given_a_look() -> None:
    bench = Bench.build()
    work = replace(
        bench.light(Elm.door_release, look=LightLook(color=RED)),
        named_ids=frozenset({Elm.door_release}),
    )

    decision = refused(bench.evaluate(propose(KITCHEN, work)))

    assert (decision.reason, decision.blocked) == (ReasonCode.NEVER_TIER, (Elm.door_release,))


@pytest.mark.parametrize(
    ("light", "outcome"),
    [
        pytest.param("light.lounge_lamp", Tier.WITNESS, id="another room in the witness scope"),
        pytest.param("light.study_desk", None, id="a room outside both scopes"),
    ],
)
def test_a_look_reaches_no_further_than_any_action(light: str, outcome: Tier | None) -> None:
    bench = Bench.build()
    work = bench.light(light, look=LightLook(color=RED))

    decision = bench.evaluate(propose(KITCHEN, work))

    if outcome is None:
        assert refused(decision).reason is ReasonCode.OUT_OF_SCOPE
    else:
        assert asked(decision).tier is outcome


def test_a_tainted_session_sets_no_look() -> None:
    bench = Bench.build()
    work = bench.light(TABLE, look=LightLook(color=RED))

    decision = refused(bench.evaluate(propose(KITCHEN, work, session_tainted=True)))

    assert decision.reason is ReasonCode.TAINTED_SESSION
