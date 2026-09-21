"""Clamps bring a requested number inside the owner's bounds; only spoken numbers reach higher."""

from __future__ import annotations

import math
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain.actions import ActionKind
from haso_house.domain.decisions import ValueAdjustment
from haso_house.domain.entities import EntityRef
from haso_house.domain.policy_rules import NumericClamp
from haso_house.policy.transforms import apply_clamp, clamp_for, stated_by_user
from haso_house.service_table import plan_service
from haso_house.testing.builders import make_entity
from haso_house.testing.elm_cottage import elm_policy

PROPERTY = settings(derandomize=True, database=None, deadline=None, max_examples=400)

ELM_CLAMPS = elm_policy().clamps
HEATING, VOLUME = ELM_CLAMPS
LOUNGE_THERMOSTAT = make_entity("climate.lounge_thermostat", area="lounge")
BEDROOM_THERMOSTAT = make_entity("climate.bedroom_thermostat", area="bedroom")
KITCHEN_SPEAKER = make_entity("media_player.kitchen_speaker", area="kitchen")
BEDROOM_ONLY = NumericClamp(
    "elm.bedroom_heating", ActionKind.SET_TEMPERATURE, 15.0, 19.0, entity=BEDROOM_THERMOSTAT.ref
)


def test_a_general_clamp_applies_to_every_target_of_its_action() -> None:
    assert clamp_for(ActionKind.SET_TEMPERATURE, LOUNGE_THERMOSTAT, ELM_CLAMPS) is HEATING
    assert clamp_for(ActionKind.SET_TEMPERATURE, BEDROOM_THERMOSTAT, ELM_CLAMPS) is HEATING
    assert clamp_for(ActionKind.SET_VOLUME, KITCHEN_SPEAKER, ELM_CLAMPS) is VOLUME


@pytest.mark.parametrize("clamps", [(HEATING, BEDROOM_ONLY), (BEDROOM_ONLY, HEATING)])
def test_a_clamp_pinned_to_the_entity_wins_over_a_general_one_wherever_it_is_listed(
    clamps: tuple[NumericClamp, ...],
) -> None:
    assert clamp_for(ActionKind.SET_TEMPERATURE, BEDROOM_THERMOSTAT, clamps) is BEDROOM_ONLY
    assert clamp_for(ActionKind.SET_TEMPERATURE, LOUNGE_THERMOSTAT, clamps) is HEATING


def test_a_clamp_pinned_to_another_entity_does_not_apply() -> None:
    assert clamp_for(ActionKind.SET_TEMPERATURE, LOUNGE_THERMOSTAT, (BEDROOM_ONLY,)) is None


def test_a_pin_follows_the_rename_proof_reference_not_the_entity_id() -> None:
    renamed = make_entity(
        "climate.upstairs", platform="demo", unique_id=BEDROOM_THERMOSTAT.ref.unique_id
    )
    same_id_other_device = make_entity("climate.bedroom_thermostat", unique_id="elm-replacement")

    assert renamed.ref == BEDROOM_THERMOSTAT.ref
    assert clamp_for(ActionKind.SET_TEMPERATURE, renamed, (BEDROOM_ONLY,)) is BEDROOM_ONLY
    assert clamp_for(ActionKind.SET_TEMPERATURE, same_id_other_device, (BEDROOM_ONLY,)) is None


def test_no_clamp_is_returned_when_none_is_configured_for_the_action() -> None:
    assert clamp_for(ActionKind.SET_TEMPERATURE, LOUNGE_THERMOSTAT, ()) is None
    assert clamp_for(ActionKind.SET_TEMPERATURE, LOUNGE_THERMOSTAT, (VOLUME,)) is None
    assert clamp_for(ActionKind.SET_BRIGHTNESS, LOUNGE_THERMOSTAT, ELM_CLAMPS) is None


def test_among_equal_clamps_the_first_in_the_document_wins() -> None:
    later = NumericClamp("elm.heating_later", ActionKind.SET_TEMPERATURE, 10.0, 30.0)
    also_pinned = NumericClamp(
        "elm.bedroom_later", ActionKind.SET_TEMPERATURE, 5.0, 35.0, entity=BEDROOM_THERMOSTAT.ref
    )

    assert clamp_for(ActionKind.SET_TEMPERATURE, LOUNGE_THERMOSTAT, (HEATING, later)) is HEATING
    found = clamp_for(ActionKind.SET_TEMPERATURE, BEDROOM_THERMOSTAT, (BEDROOM_ONLY, also_pinned))
    assert found is BEDROOM_ONLY


def test_twenty_eight_degrees_becomes_twenty_one_and_says_so() -> None:
    applied, adjustment = apply_clamp(28, HEATING, "make the lounge really warm")

    assert applied == 21.0
    assert adjustment == ValueAdjustment("elm.heating", requested=28.0, applied=21.0)


@pytest.mark.parametrize("transcript", ["set the heating to twenty three", "heating to 23 please"])
def test_twenty_three_is_allowed_when_the_transcript_states_it(transcript: str) -> None:
    assert apply_clamp(23, HEATING, transcript) == (23.0, None)


@pytest.mark.parametrize(
    "transcript",
    [
        "",
        "make it warmer",
        "set the heating to twenty two",
        "room 123",
        "set it to 23.5",
        "set the heating to twenty. Three lamps off please",
        "set the heating to twenty, and three lamps off",
        "heating to twenty and three lamps off",
        "keep the heating on until 23:00",
    ],
)
def test_a_number_the_person_did_not_say_never_unlocks_the_stated_maximum(transcript: str) -> None:
    applied, adjustment = apply_clamp(23, HEATING, transcript)

    assert applied == 21.0
    assert adjustment == ValueAdjustment("elm.heating", requested=23.0, applied=21.0)


@pytest.mark.parametrize(
    ("asked", "transcript"),
    [
        (55, "volume to fifty, five minutes from now turn it down"),
        (51, "turn the volume up to fifty and one more thing, lights off"),
    ],
)
def test_two_numbers_the_person_said_never_unlock_a_third_made_of_them(
    asked: float, transcript: str
) -> None:
    assert apply_clamp(50, VOLUME, transcript) == (50.0, None)

    applied, adjustment = apply_clamp(asked, VOLUME, transcript)

    assert applied == 40.0
    assert adjustment == ValueAdjustment("elm.volume", requested=float(asked), applied=40.0)


def test_a_stated_number_above_the_stated_maximum_stops_at_the_stated_maximum() -> None:
    applied, adjustment = apply_clamp(30, HEATING, "set the heating to thirty")

    assert applied == 23.0
    assert adjustment == ValueAdjustment("elm.heating", requested=30.0, applied=23.0)


def test_a_clamp_without_a_stated_maximum_ignores_what_was_said() -> None:
    strict = NumericClamp("elm.strict", ActionKind.SET_TEMPERATURE, 16.0, 21.0)

    assert apply_clamp(23, strict, "set the heating to 23")[0] == 21.0


@pytest.mark.parametrize("value", [16, 16.0, 18.5, 21, 21.0])
def test_a_value_inside_the_bounds_yields_no_adjustment(value: float) -> None:
    assert apply_clamp(value, HEATING, "") == (float(value), None)


def test_a_value_below_the_minimum_is_raised_to_it() -> None:
    applied, adjustment = apply_clamp(4, HEATING, "set the heating to four")

    assert applied == 16.0
    assert adjustment == ValueAdjustment("elm.heating", requested=4.0, applied=16.0)


def test_a_volume_is_clamped_in_percent_before_it_becomes_a_level() -> None:
    applied, adjustment = apply_clamp(80, VOLUME, "turn it up")
    planned = plan_service(ActionKind.SET_VOLUME, "media_player", applied, "%")

    assert adjustment == ValueAdjustment("elm.volume", requested=80.0, applied=40.0)
    assert planned is not None
    assert planned.data == {"volume_level": 0.4}


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, 10**400])
def test_what_is_not_a_number_is_left_alone_and_then_refused_by_the_service_table(
    value: float,
) -> None:
    applied, adjustment = apply_clamp(value, HEATING, "nan inf infinity")

    assert adjustment is None
    assert applied is value
    assert plan_service(ActionKind.SET_TEMPERATURE, "climate", applied, None) is None


@pytest.mark.parametrize("value", [True, False, "35", "18", "warm", None])
def test_a_flag_or_a_text_never_becomes_a_number_on_its_way_through_a_clamp(value: Any) -> None:
    applied, adjustment = apply_clamp(value, HEATING, "one zero 35 18 warm")

    assert adjustment is None
    assert applied is value
    assert plan_service(ActionKind.SET_TEMPERATURE, "climate", applied, None) is None


@PROPERTY
@given(
    value=st.one_of(
        st.floats(allow_nan=False, allow_infinity=False), st.sampled_from([22.0, 23.0, 60.0])
    ),
    transcript=st.one_of(st.just(""), st.text(max_size=60), st.sampled_from(["23", "sixty", "60"])),
    pinned=st.booleans(),
)
def test_a_clamped_number_is_always_inside_the_owners_bounds(
    value: float, transcript: str, pinned: bool
) -> None:
    ref = EntityRef("climate", "demo", "elm-lounge-thermostat") if pinned else None
    clamp = NumericClamp("elm.any", ActionKind.SET_TEMPERATURE, 16.0, 21.0, 23.0, entity=ref)

    applied, adjustment = apply_clamp(value, clamp, transcript)

    assert clamp.minimum <= applied <= 23.0
    assert applied <= clamp.maximum or stated_by_user(value, transcript)
    assert (adjustment is None) == (applied == value)
    if adjustment is not None:
        assert (adjustment.clamp_id, adjustment.requested, adjustment.applied) == (
            "elm.any",
            value,
            applied,
        )


@PROPERTY
@given(value=st.floats(allow_nan=False, allow_infinity=False))
def test_with_nothing_said_no_number_ever_passes_the_maximum(value: float) -> None:
    applied, _ = apply_clamp(value, VOLUME, "")

    assert VOLUME.minimum <= applied <= VOLUME.maximum
