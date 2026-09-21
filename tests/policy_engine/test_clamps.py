"""Clamps: a number is brought inside the owner's bounds before it becomes service data.

The higher `stated_maximum` applies only when the SERVER finds the number in the turn transcript.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.domain.decisions import ProposedAction, ValueAdjustment
from haso_house.domain.policy_rules import NumericClamp
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.services import HouseService
from haso_house.domain.tiers import Tier
from haso_house.ports.telemetry_events import LogEvent
from haso_house.testing.builders import clean_claims, make_entity
from haso_house.testing.elm_cottage import Elm, elm_policy, kitchen_node, lounge_node
from tests.policy_engine.bench import Bench, approved, asked, propose, refused, unattended

K = ActionKind


def heating(
    bench: Bench, value: float | str | None, transcript: str = "", unit: str | None = None
) -> ProposedAction:
    work = bench.act(K.SET_TEMPERATURE, Elm.lounge_thermostat, value=value, unit=unit)
    return propose(lounge_node(), work, claims=clean_claims(transcript=transcript))


def test_28_degrees_is_approved_as_21_and_the_change_is_reported() -> None:
    bench = Bench.build()

    decision = approved(bench.evaluate(heating(bench, 28.0, "make it really warm in here")))

    (call,) = decision.action.calls
    assert call.service is HouseService.CLIMATE_SET_TEMPERATURE
    assert dict(call.data) == {"temperature": 21.0}
    assert decision.adjustment == ValueAdjustment("elm.heating", requested=28.0, applied=21.0)
    assert decision.action.tier is Tier.KEY_ALONE
    (clamped,) = bench.telemetry.events_named(LogEvent.POLICY_CLAMPED)
    assert clamped.fields == {"clamp_id": "elm.heating"}


def test_23_degrees_is_approved_only_when_the_server_finds_it_in_the_transcript() -> None:
    bench = Bench.build()

    said = approved(bench.evaluate(heating(bench, 23.0, "set the heating to twenty three")))
    not_said = approved(bench.evaluate(heating(bench, 23.0, "set the heating to cosy")))

    assert dict(said.action.calls[0].data) == {"temperature": 23.0}
    assert said.adjustment is None
    assert dict(not_said.action.calls[0].data) == {"temperature": 21.0}
    assert not_said.adjustment == ValueAdjustment("elm.heating", requested=23.0, applied=21.0)
    # One event for the one approval whose value a clamp changed.
    assert len(bench.telemetry.events_named(LogEvent.POLICY_CLAMPED)) == 1


def test_saying_a_number_lifts_the_ceiling_to_the_stated_maximum_and_no_further() -> None:
    bench = Bench.build()

    decision = approved(bench.evaluate(heating(bench, 28.0, "set the heating to twenty eight")))

    assert dict(decision.action.calls[0].data) == {"temperature": 23.0}
    assert decision.adjustment == ValueAdjustment("elm.heating", requested=28.0, applied=23.0)


def test_a_value_below_the_minimum_is_raised_to_it() -> None:
    bench = Bench.build()

    decision = approved(bench.evaluate(heating(bench, 5.0)))

    assert dict(decision.action.calls[0].data) == {"temperature": 16.0}
    assert decision.adjustment == ValueAdjustment("elm.heating", requested=5.0, applied=16.0)


def test_a_value_inside_the_bounds_is_sent_as_asked_and_nothing_is_reported() -> None:
    bench = Bench.build()

    decision = approved(bench.evaluate(heating(bench, 19.5)))

    assert dict(decision.action.calls[0].data) == {"temperature": 19.5}
    assert decision.adjustment is None
    assert bench.telemetry.events_named(LogEvent.POLICY_CLAMPED) == []


def test_a_volume_is_clamped_in_percent_and_sent_as_a_fraction() -> None:
    bench = Bench.build()
    work = bench.act(K.SET_VOLUME, Elm.kitchen_speaker, value=150.0, unit="%")

    decision = approved(bench.evaluate(propose(kitchen_node(), work)))

    assert dict(decision.action.calls[0].data) == {"volume_level": 0.4}
    assert decision.adjustment == ValueAdjustment("elm.volume", requested=150.0, applied=40.0)


@pytest.mark.parametrize("value", ["28", None, True, float("nan"), float("inf"), 10**400])
def test_a_value_that_is_no_finite_number_is_refused_and_never_repaired(
    value: float | str | None,
) -> None:
    bench = Bench.build()

    decision = refused(bench.evaluate(heating(bench, value)))

    assert decision.reason is ReasonCode.UNSUPPORTED_ACTION
    assert bench.telemetry.events_named(LogEvent.POLICY_CLAMPED) == []


def test_a_set_point_in_a_unit_that_is_no_temperature_is_refused() -> None:
    bench = Bench.build()

    decision = refused(bench.evaluate(heating(bench, 20.0, unit="%")))

    assert decision.reason is ReasonCode.UNSUPPORTED_ACTION


def test_a_clamp_is_not_reported_for_a_question_or_a_refusal() -> None:
    bench = Bench.build()
    work = bench.act(K.SET_TEMPERATURE, Elm.lounge_thermostat, value=28.0)
    no_wake_word = propose(lounge_node(), work, claims=unattended())
    tainted = propose(lounge_node(), work, session_tainted=True)

    asked(bench.evaluate(no_wake_word))
    refused(bench.evaluate(tainted))

    assert bench.telemetry.events_named(LogEvent.POLICY_CLAMPED) == []


def test_a_clamp_pinned_to_one_entity_wins_and_each_target_gets_its_own_call() -> None:
    nursery = make_entity("media_player.kitchen_radio", area="kitchen")
    quiet = NumericClamp("elm.radio", K.SET_VOLUME, 0.0, 20.0, entity=nursery.ref)
    document = replace(elm_policy(), clamps=(*elm_policy().clamps, quiet))
    bench = Bench.build(document, extra=[nursery])
    work = bench.act(K.SET_VOLUME, Elm.kitchen_speaker, nursery.entity_id, value=90.0)

    decision = approved(bench.evaluate(propose(kitchen_node(), work)))

    sent = {call.entity_ids: dict(call.data) for call in decision.action.calls}
    assert sent == {
        (nursery.entity_id,): {"volume_level": 0.2},
        (Elm.kitchen_speaker,): {"volume_level": 0.4},
    }
    # The first target, in entity id order, whose value a clamp changed.
    assert decision.adjustment == ValueAdjustment("elm.radio", requested=90.0, applied=20.0)
