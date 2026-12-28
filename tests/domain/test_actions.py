from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    ActionKind,
    ActRequest,
    EntityId,
    IdempotencyKey,
    InvalidValueError,
    RoutineId,
    RoutineRequest,
    TargetSelector,
    UtteranceRequest,
    args_digest,
)

KEY = IdempotencyKey("turn-1-call-1")
BLIND = EntityId("cover.lounge_blind")


def test_the_argument_digest_ignores_key_order_but_not_values() -> None:
    assert args_digest({"a": 1, "b": [1, 2]}) == args_digest({"b": [1, 2], "a": 1})
    assert args_digest({"a": 1}) != args_digest({"a": 2})
    assert len(args_digest({})) == 64


def test_more_explicit_ids_than_any_policy_allows_cannot_even_be_asked_for() -> None:
    # The cap in force is policy's (12 unless the owner chose another); 64 is the highest there is.
    too_many = tuple(EntityId(f"light.lamp_{number}") for number in range(65))

    with pytest.raises(InvalidValueError):
        TargetSelector(entity_ids=too_many)
    assert len(TargetSelector(entity_ids=too_many[:64]).entity_ids) == 64


def test_a_selector_as_arguments_omits_absent_fields() -> None:
    selector = TargetSelector(entity_ids=(EntityId("light.kitchen_ceiling"),), domain="light")

    assert selector.as_arguments() == {"entity_ids": ["light.kitchen_ceiling"], "domain": "light"}
    assert TargetSelector(area="lounge", name="lamp").as_arguments() == {
        "area": "lounge",
        "name": "lamp",
    }


# ------------------------------------------------------------------------------------------------
# The digest is ALL that ties a confirmation, or a replayed answer, to the verb and the number:
# the entity ids of "blind to 10 %" and "blind to 100 %" are the same. One row per field.
# ------------------------------------------------------------------------------------------------

ACT = ActRequest(
    ActionKind.SET_POSITION,
    TargetSelector(entity_ids=(BLIND,), area="lounge", domain="cover", name="blind"),
    KEY,
    value=10,
    unit="%",
)
SAID = UtteranceRequest("turn on the kitchen lights", KEY)
ROUTINE = RoutineRequest(RoutineId("goodnight"), KEY)

type _Request = ActRequest | UtteranceRequest | RoutineRequest

ASKS_FOR_SOMETHING_ELSE: dict[str, tuple[_Request, _Request]] = {
    "act: the verb": (ACT, replace(ACT, kind=ActionKind.OPEN)),
    "act: the number": (ACT, replace(ACT, value=100)),
    "act: a mode word for a number": (ACT, replace(ACT, value="heat")),
    "act: no number at all": (ACT, replace(ACT, value=None)),
    "act: the unit": (ACT, replace(ACT, unit="°C")),
    "act: the ids": (ACT, replace(ACT, targets=replace(ACT.targets, entity_ids=()))),
    "act: the area": (ACT, replace(ACT, targets=replace(ACT.targets, area="study"))),
    "act: the domain": (ACT, replace(ACT, targets=replace(ACT.targets, domain="light"))),
    "act: the name": (ACT, replace(ACT, targets=replace(ACT.targets, name="curtain"))),
    "utterance: the words": (SAID, replace(SAID, text="turn off the kitchen lights")),
    "utterance: the language": (SAID, replace(SAID, language="de-DE")),
    "routine: how long": (replace(ROUTINE, for_minutes=360), replace(ROUTINE, for_minutes=720)),
    "routine: any length at all": (ROUTINE, replace(ROUTINE, for_minutes=360)),
    "routine: which one": (ROUTINE, replace(ROUTINE, routine=RoutineId("welcome_home"))),
}


@pytest.mark.parametrize("case", ASKS_FOR_SOMETHING_ELSE)
def test_a_request_that_asks_for_something_else_has_another_digest(case: str) -> None:
    first, other = ASKS_FOR_SOMETHING_ELSE[case]

    assert first.digest != other.digest


def test_a_run_with_no_length_has_the_digest_it_had_before_a_routine_could_take_one() -> None:
    # A client that never sends a length keeps its answers and its rounds across the upgrade.
    assert ROUTINE.digest == args_digest({"routine": "goodnight"})


@pytest.mark.parametrize("minutes", [0, -1, 10081])
def test_a_routines_length_is_one_minute_to_seven_days(minutes: int) -> None:
    for allowed in (None, 1, 10080):
        assert RoutineRequest(RoutineId("goodnight"), KEY, for_minutes=allowed)
    with pytest.raises(InvalidValueError):
        RoutineRequest(RoutineId("goodnight"), KEY, for_minutes=minutes)


@pytest.mark.parametrize("key", ["", "k" * 129])
def test_an_idempotency_key_is_one_to_128_characters(key: str) -> None:
    with pytest.raises(InvalidValueError):
        ActRequest(ActionKind.TURN_OFF, TargetSelector(area="kitchen"), IdempotencyKey(key))
    with pytest.raises(InvalidValueError):
        RoutineRequest(RoutineId("goodnight"), IdempotencyKey(key))
    with pytest.raises(InvalidValueError):
        UtteranceRequest("turn off the lights", IdempotencyKey(key))


@pytest.mark.parametrize("text", ["", "   ", "x" * 501])
def test_an_utterance_is_one_to_500_characters_of_real_text(text: str) -> None:
    with pytest.raises(InvalidValueError):
        UtteranceRequest(text, KEY)
