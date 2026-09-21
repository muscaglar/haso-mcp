"""Clamps: a clamp that could never apply, or never as the owner meant it, is refused.

The consumer of the document takes the FIRST clamp of a target, and the frozen service table
sends numbers for four actions only, each inside a fixed range. A clamp outside any of that would
load, be counted in `policy.loaded`, and bound nothing.
"""

from __future__ import annotations

from typing import Any

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.domain.services import SERVICE_DATA, HouseService
from haso_house.policy.document import parse_policy
from tests.policy_document_reach.policy_files import SECRET, broken, refusal_of

NUMERIC = {
    ActionKind.SET_BRIGHTNESS,
    ActionKind.SET_TEMPERATURE,
    ActionKind.SET_VOLUME,
    ActionKind.SET_POSITION,
}
PERCENT = "must stay within 0..100, the range of its action"
DEGREES = "must stay within -30..120, the range of its action"
VOLUME = {"id": "elm.volume", "action": "set_volume", "min": 0, "max": 40, "stated_max": 60}
BEDROOM = {"domain": "climate", "platform": "demo", "unique_id": "elm-bedroom-thermostat"}


def clamp_file(*clamps: dict[str, Any]) -> dict[str, object]:
    return {"serial": 3, "clamps": list(clamps)}


@pytest.mark.parametrize(
    ("where", "value", "path", "problem"),
    [
        pytest.param(("clamps", 0, "min"), 22, "clamps[0].max", "must not be below min", id="min"),
        pytest.param(
            ("clamps", 0, "stated_max"),
            20,
            "clamps[0].stated_max",
            "must not be below max",
            id="stated_max below max",
        ),
        pytest.param(
            ("clamps", 0, "action"),
            SECRET,
            "clamps[0].action",
            "is not an action of the `act` tool",
            id="unknown action",
        ),
        pytest.param(
            ("clamps", 0, "max"), float("inf"), "clamps[0].max", "must be a finite number", id="inf"
        ),
        pytest.param(
            ("clamps", 0, "min"), float("nan"), "clamps[0].min", "must be a finite number", id="nan"
        ),
        pytest.param(("clamps", 0, "min"), "16", "clamps[0].min", "must be a number", id="text"),
        pytest.param(("clamps", 0, "max"), True, "clamps[0].max", "must be a number", id="bool"),
        pytest.param(
            ("clamps", 0, "entity", "domain"),
            "sensor",
            "clamps[0].entity.domain",
            "must be `climate`",
            id="pinned to an entity its action cannot target",
        ),
    ],
)
def test_a_broken_clamp_is_refused_with_its_path(
    where: tuple[str | int, ...], value: object, path: str, problem: str
) -> None:
    error = refusal_of(broken(where, value))

    assert (error.path, error.problem) == (path, problem)


def any_clamp(kind: ActionKind) -> dict[str, object]:
    return clamp_file({"id": "elm.any", "action": kind.value, "min": 1, "max": 2})


@pytest.mark.parametrize("kind", sorted(NUMERIC), ids=str)
def test_an_action_that_takes_a_number_can_be_clamped(kind: ActionKind) -> None:
    assert parse_policy(any_clamp(kind)).clamps[0].kind is kind


@pytest.mark.parametrize("kind", [kind for kind in ActionKind if kind not in NUMERIC], ids=str)
def test_an_action_that_takes_no_number_cannot_be_clamped(kind: ActionKind) -> None:
    # `turn_on`, `mute`, `set_hvac_mode` and the rest: such a clamp could never apply.
    error = refusal_of(any_clamp(kind))

    assert (error.path, error.problem) == (
        "clamps[0].action",
        "is not an action that takes a number",
    )


def test_a_second_clamp_for_the_same_target_is_refused_because_the_first_would_win() -> None:
    # The owner appends a tighter night-time cap and believes it applies. It would not.
    night = {"id": "elm.volume_night", "action": "set_volume", "min": 0, "max": 20}

    error = refusal_of(clamp_file(VOLUME, night))

    assert (error.path, error.problem) == ("clamps[1]", "repeats the target of clamps[0]")


def test_a_second_clamp_pinned_to_the_same_entity_is_refused_too() -> None:
    first = {"id": "elm.bedroom", "action": "set_temperature", "min": 15, "max": 19}
    second = {"id": "elm.bedroom_day", "action": "set_temperature", "min": 15, "max": 21}
    general = {"id": "elm.heating", "action": "set_temperature", "min": 16, "max": 21}

    error = refusal_of(
        clamp_file(general, {**first, "entity": BEDROOM}, {**second, "entity": dict(BEDROOM)})
    )

    assert (error.path, error.problem) == ("clamps[2]", "repeats the target of clamps[1]")


def test_what_is_wrong_with_a_clamp_is_reported_before_the_repeat_it_would_also_be() -> None:
    bogus = {"id": "elm.one", "action": "set_loudness", "min": 0, "max": 20}

    error = refusal_of(clamp_file(bogus, {**bogus, "id": "elm.two"}))

    assert error.path == "clamps[0].action"


def test_a_general_clamp_a_pinned_one_and_another_action_are_three_targets() -> None:
    general = {"id": "elm.heating", "action": "set_temperature", "min": 16, "max": 21}
    bedroom = {"id": "elm.bedroom", "action": "set_temperature", "min": 15, "max": 19}
    study = {**BEDROOM, "unique_id": "elm-study-thermostat"}

    document = parse_policy(
        clamp_file(
            general,
            {**bedroom, "entity": BEDROOM},
            {**bedroom, "id": "elm.study", "entity": study},
            VOLUME,
        )
    )

    assert [clamp.clamp_id for clamp in document.clamps] == [
        "elm.heating",
        "elm.bedroom",
        "elm.study",
        "elm.volume",
    ]


@pytest.mark.parametrize(
    ("clamp", "problem"),
    [
        pytest.param({"action": "set_volume", "min": 0, "max": 5000}, PERCENT, id="volume 5000"),
        pytest.param(
            {"action": "set_volume", "min": 0, "max": 40, "stated_max": 1e9}, PERCENT, id="stated"
        ),
        pytest.param({"action": "set_brightness", "min": -1, "max": 50}, PERCENT, id="below 0"),
        pytest.param({"action": "set_position", "min": 0, "max": 100.5}, PERCENT, id="position"),
        pytest.param({"action": "set_temperature", "min": -31, "max": 21}, DEGREES, id="too cold"),
        pytest.param({"action": "set_temperature", "min": 16, "max": 121}, DEGREES, id="too hot"),
    ],
)
def test_bounds_no_call_could_ever_carry_are_refused(clamp: dict[str, Any], problem: str) -> None:
    # The reach list prints a clamp as THE bounds of a key; `0..5000` would be a lie.
    error = refusal_of(clamp_file({"id": "elm.wide", **clamp}))

    assert (error.path, error.problem) == ("clamps[0]", problem)


@pytest.mark.parametrize(
    ("kind", "service", "data_key", "scale"),
    [
        (ActionKind.SET_BRIGHTNESS, HouseService.LIGHT_TURN_ON, "brightness_pct", 1),
        (ActionKind.SET_TEMPERATURE, HouseService.CLIMATE_SET_TEMPERATURE, "temperature", 1),
        (ActionKind.SET_VOLUME, HouseService.MEDIA_VOLUME_SET, "volume_level", 100),
        (ActionKind.SET_POSITION, HouseService.COVER_SET_POSITION, "position", 1),
    ],
    ids=["brightness", "temperature", "volume", "position"],
)
def test_the_widest_clamp_is_exactly_the_range_of_the_frozen_service_data(
    kind: ActionKind, service: HouseService, data_key: str, scale: int
) -> None:
    # A volume is a percentage for a person and a fraction for Home Assistant, hence the scale.
    field = SERVICE_DATA[service][data_key]
    low, high = field.low * scale, field.high * scale

    def clamp(minimum: float, maximum: float) -> dict[str, object]:
        return clamp_file({"id": "elm.edge", "action": kind.value, "min": minimum, "max": maximum})

    widest = parse_policy(clamp(low, high)).clamps[0]
    assert (widest.minimum, widest.maximum) == (low, high)
    assert refusal_of(clamp(low - 0.5, high)).path == "clamps[0]"
    assert refusal_of(clamp(low, high + 0.5)).path == "clamps[0]"
