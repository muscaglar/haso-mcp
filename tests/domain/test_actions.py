from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    ALL_AREAS,
    ActionKind,
    ActRequest,
    EntityId,
    IdempotencyKey,
    InvalidValueError,
    RoutineId,
    RoutineRequest,
    TargetSelector,
    Tier,
    UtteranceRequest,
    args_digest,
    strictest,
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


def test_an_empty_selector_knows_it_names_nothing() -> None:
    assert TargetSelector().is_empty
    assert not TargetSelector(area="kitchen").is_empty
    assert not TargetSelector(entity_ids=(EntityId("light.kitchen_ceiling"),)).is_empty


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
_OTHER_KEY = IdempotencyKey("turn-2-call-1")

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
    "routine: which one": (ROUTINE, replace(ROUTINE, routine=RoutineId("welcome_home"))),
}
ASKS_FOR_THE_SAME: dict[str, tuple[_Request, _Request]] = {
    "act: another key": (ACT, replace(ACT, idempotency_key=_OTHER_KEY)),
    "act: a dry run": (ACT, replace(ACT, dry_run=True)),
    "utterance: another key": (SAID, replace(SAID, idempotency_key=_OTHER_KEY)),
    "utterance: a dry run": (SAID, replace(SAID, dry_run=True)),
    "utterance: the default language, spelled out": (SAID, replace(SAID, language="en-GB")),
    "routine: another key": (ROUTINE, replace(ROUTINE, idempotency_key=_OTHER_KEY)),
    "routine: a dry run": (ROUTINE, replace(ROUTINE, dry_run=True)),
}


@pytest.mark.parametrize("case", ASKS_FOR_SOMETHING_ELSE)
def test_a_request_that_asks_for_something_else_has_another_digest(case: str) -> None:
    first, other = ASKS_FOR_SOMETHING_ELSE[case]

    assert first.digest != other.digest


@pytest.mark.parametrize("case", ASKS_FOR_THE_SAME)
def test_the_key_and_a_dry_run_are_no_part_of_what_is_asked_for(case: str) -> None:
    first, same = ASKS_FOR_THE_SAME[case]

    assert first.digest == same.digest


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


def test_the_whole_house_is_asked_for_with_a_star_and_never_by_accident() -> None:
    assert ALL_AREAS == "*"
    assert TargetSelector(area=ALL_AREAS, domain="light").is_whole_house
    assert not TargetSelector(area="kitchen").is_whole_house
    assert not TargetSelector(domain="light").is_whole_house, "no area means the caller's room"


def test_the_tier_of_a_set_is_its_strictest_member() -> None:
    # The order KEY_ALONE < WITNESS < NEVER is what "strictest" means.
    assert strictest(Tier.KEY_ALONE) is Tier.KEY_ALONE
    assert strictest(Tier.KEY_ALONE, Tier.WITNESS, Tier.KEY_ALONE) is Tier.WITNESS
    assert strictest(Tier.WITNESS, Tier.NEVER) is Tier.NEVER
    assert strictest(Tier.NEVER, Tier.KEY_ALONE) is Tier.NEVER
