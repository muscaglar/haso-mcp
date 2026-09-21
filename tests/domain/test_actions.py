from __future__ import annotations

import inspect

import pytest

from haso_house.domain import (
    ALL_AREAS,
    KEY_ALONE_MAX_ENTITIES,
    WITNESS_MAX_ENTITIES,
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


def test_the_argument_digest_ignores_key_order_but_not_values() -> None:
    assert args_digest({"a": 1, "b": [1, 2]}) == args_digest({"b": [1, 2], "a": 1})
    assert args_digest({"a": 1}) != args_digest({"a": 2})
    assert len(args_digest({})) == 64


def test_more_than_twelve_explicit_ids_cannot_even_be_asked_for() -> None:
    thirteen = tuple(EntityId(f"light.lamp_{number}") for number in range(13))

    with pytest.raises(InvalidValueError):
        TargetSelector(entity_ids=thirteen)
    assert len(TargetSelector(entity_ids=thirteen[:12]).entity_ids) == 12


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


def test_the_digest_of_an_act_request_excludes_the_idempotency_key() -> None:
    first = ActRequest(ActionKind.TURN_ON, TargetSelector(area="kitchen"), KEY, value=40, unit="%")
    retry = ActRequest(
        ActionKind.TURN_ON, TargetSelector(area="kitchen"), IdempotencyKey("other"), 40, "%"
    )
    swapped = ActRequest(ActionKind.TURN_ON, TargetSelector(area="lounge"), KEY, value=40, unit="%")

    assert first.digest == retry.digest
    assert first.digest != swapped.digest


@pytest.mark.parametrize("key", ["", "k" * 129])
def test_an_idempotency_key_is_one_to_128_characters(key: str) -> None:
    with pytest.raises(InvalidValueError):
        ActRequest(ActionKind.TURN_OFF, TargetSelector(area="kitchen"), IdempotencyKey(key))
    with pytest.raises(InvalidValueError):
        RoutineRequest(RoutineId("goodnight"), IdempotencyKey(key))
    with pytest.raises(InvalidValueError):
        UtteranceRequest("turn off the lights", IdempotencyKey(key))


def test_routine_digests_differ_by_routine() -> None:
    goodnight = RoutineRequest(RoutineId("goodnight"), KEY)

    assert goodnight.digest != RoutineRequest(RoutineId("welcome_home"), KEY).digest


@pytest.mark.parametrize("text", ["", "   ", "x" * 501])
def test_an_utterance_is_one_to_500_characters_of_real_text(text: str) -> None:
    with pytest.raises(InvalidValueError):
        UtteranceRequest(text, KEY)


def test_an_utterance_defaults_to_british_english_and_digests_text_and_language() -> None:
    request = UtteranceRequest("turn on the kitchen lights", KEY)

    assert request.language == "en-GB"
    assert request.digest != UtteranceRequest("turn on the kitchen lights", KEY, "de-DE").digest


def test_action_kinds_are_a_closed_set_of_wire_values() -> None:
    assert ActionKind("set_brightness") is ActionKind.SET_BRIGHTNESS
    with pytest.raises(ValueError, match="unlock"):
        ActionKind("unlock")


def test_every_action_kind_says_what_it_means() -> None:
    # `stop` and `media_stop` look alike; each member's docstring says which device it is for.
    source = inspect.getsource(ActionKind)

    for kind in ActionKind:
        after = source.split(f'{kind.name} = "{kind.value}"', 1)[1].lstrip()
        assert after.startswith('"""'), kind


def test_the_whole_house_is_asked_for_with_a_star_and_never_by_accident() -> None:
    assert ALL_AREAS == "*"
    assert TargetSelector(area=ALL_AREAS, domain="light").is_whole_house
    assert not TargetSelector(area="kitchen").is_whole_house
    assert not TargetSelector(domain="light").is_whole_house, "no area means the caller's room"


def test_tiers_are_ordered_key_alone_then_witness_then_never() -> None:
    assert Tier.KEY_ALONE.rank < Tier.WITNESS.rank < Tier.NEVER.rank


def test_the_tier_of_a_set_is_its_strictest_member() -> None:
    assert strictest(Tier.KEY_ALONE) is Tier.KEY_ALONE
    assert strictest(Tier.KEY_ALONE, Tier.WITNESS, Tier.KEY_ALONE) is Tier.WITNESS
    assert strictest(Tier.WITNESS, Tier.NEVER) is Tier.NEVER


def test_the_entity_limits_are_six_and_twelve() -> None:
    assert (KEY_ALONE_MAX_ENTITIES, WITNESS_MAX_ENTITIES) == (6, 12)
