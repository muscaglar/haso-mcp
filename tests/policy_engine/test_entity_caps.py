"""The two entity caps are the owner's: what is counted, and where each cap bites.

A room of a real house holds bulbs AND the groups made of those bulbs. What is counted is what
Home Assistant would switch, each light once; everything else is decided on every light as ever.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    ActionKind,
    Client,
    ConfirmationKind,
    Decision,
    DecisionOutcome,
    EntityLimits,
    HouseService,
    ManyWithoutWitness,
    PolicyDocument,
    ReasonCode,
    Tier,
    outcome_of,
)
from haso_house.testing import Elm, elm_policy, kitchen_node, make_entity
from tests.policy_engine.bench import (
    KITCHEN_LIGHTS,
    Bench,
    approved,
    asked,
    light_group,
    more_kitchen_lights,
    propose,
    refused,
)

K = ActionKind
SOFT, REFUSE = ConfirmationKind.SOFT, ManyWithoutWitness.REFUSE
SPOTS = more_kitchen_lights(62)
SPOT_IDS = tuple(spot.entity_id for spot in SPOTS)
NINE = (*KITCHEN_LIGHTS, *SPOT_IDS[:6])
"""Nine bulbs, which two groups hold between them; two more lights stand beside them."""
ROOM = ("light.kitchen_left", "light.kitchen_right", *NINE, *SPOT_IDS[6:8])
"""Thirteen entities, as a description of the room resolves them: eleven lights to switch."""
ELEVEN = tuple(sorted((*NINE, *SPOT_IDS[6:8])))
RACK_LIGHT = make_entity(
    "light.kitchen_rack", area="kitchen", platform="hue", labels=("critical_power",)
)
ALARM_LIGHT = make_entity(
    "light.kitchen_alarm", area="kitchen", platform="hue", labels=("haso_witness",)
)
GROUPS = (
    light_group("kitchen_left", *NINE[:5]),
    light_group("kitchen_right", *NINE[4:]),  # the two groups share a bulb
    light_group("kitchen_and_study", Elm.kitchen_ceiling, "light.study_desk"),
    light_group("kitchen_and_rack", Elm.kitchen_ceiling, RACK_LIGHT.entity_id),
    light_group("kitchen_and_alarm", Elm.kitchen_ceiling, ALARM_LIGHT.entity_id),
)
NO_BUTTON = replace(kitchen_node(), witness_pin=None)
"""A room speaker with no confirm button: whatever asks for a witness is refused."""


def policy(alone: int = 6, witnessed: int = 12) -> PolicyDocument:
    return replace(elm_policy(), limits=EntityLimits(alone, witnessed))


def furnished(document: PolicyDocument | None = None) -> Bench:
    return Bench.build(document, extra=(*SPOTS, RACK_LIGHT, ALARM_LIGHT), groups=GROUPS)


def lights_off(bench: Bench, client: Client, *entity_ids: str) -> Decision:
    return bench.evaluate(propose(client, bench.act(K.TURN_OFF, *entity_ids)))


def test_a_group_named_beside_its_own_members_adds_nothing_to_the_count() -> None:
    bench = furnished()
    six = NINE[:5] + NINE[5:6]

    decision = lights_off(bench, kitchen_node(), "light.kitchen_left", *six, "light.kitchen_left")

    (call,) = approved(decision).action.calls  # seven entities were named, six lights are counted
    assert (call.service, call.entity_ids) == (HouseService.LIGHT_TURN_OFF, tuple(sorted(six)))


def test_the_room_of_thirteen_entities_is_eleven_lights_and_over_the_default_cap() -> None:
    refusing = replace(elm_policy(), limits=EntityLimits(many_without_witness=REFUSE))

    with_button = lights_off(furnished(), kitchen_node(), *ROOM)
    asked_about = lights_off(
        furnished(), NO_BUTTON, *ROOM
    )  # tests/policy_engine/test_many_at_once.py
    without = lights_off(furnished(refusing), NO_BUTTON, *ROOM)

    assert (asked(with_button).tier, asked(with_button).entity_ids) == (Tier.WITNESS, ELEVEN)
    assert (asked(asked_about).kind, asked(asked_about).entity_ids) == (SOFT, ELEVEN)
    assert (refused(without).reason, refused(without).tier, refused(without).counted) == (
        ReasonCode.WITNESS_UNAVAILABLE,
        Tier.WITNESS,
        11,
    )


def test_the_same_room_runs_on_the_key_alone_once_the_owner_raised_the_cap() -> None:
    bench = furnished(policy(16, 16))

    action = approved(lights_off(bench, NO_BUTTON, *ROOM)).action

    assert action.tier is Tier.KEY_ALONE
    assert [call.entity_ids for call in action.calls] == [ELEVEN]  # every light once, no group


@pytest.mark.parametrize(
    ("alone", "witnessed", "count", "answer"),
    [
        (16, 20, 15, Tier.KEY_ALONE),
        (16, 20, 16, Tier.KEY_ALONE),
        (16, 20, 17, Tier.WITNESS),
        (16, 20, 20, Tier.WITNESS),
        (16, 20, 21, ReasonCode.TOO_MANY_TARGETS),
        (2, 12, 2, Tier.KEY_ALONE),
        (2, 12, 3, Tier.WITNESS),
        (32, 64, 32, Tier.KEY_ALONE),
        (32, 32, 33, ReasonCode.TOO_MANY_TARGETS),
        (32, 64, 33, Tier.WITNESS),
        (32, 64, 64, Tier.WITNESS),
        (32, 64, 65, ReasonCode.TOO_MANY_TARGETS),
    ],
)
def test_each_cap_bites_exactly_above_its_bound(
    alone: int, witnessed: int, count: int, answer: Tier | ReasonCode
) -> None:
    bench = furnished(policy(alone, witnessed))
    lights = (*KITCHEN_LIGHTS, *SPOT_IDS)[:count]

    decision = lights_off(bench, kitchen_node(), *lights)

    if answer is Tier.KEY_ALONE:
        assert len(approved(decision).action.entity_ids) == count  # none was dropped
    elif answer is Tier.WITNESS:
        assert (asked(decision).tier, len(asked(decision).entity_ids)) == (Tier.WITNESS, count)
    else:
        assert (refused(decision).reason, refused(decision).counted) == (answer, count)


@pytest.mark.parametrize(
    ("own", "count", "tier"),
    [
        (2, 2, Tier.KEY_ALONE),
        (2, 3, Tier.WITNESS),
        (None, 6, Tier.KEY_ALONE),
        (None, 7, Tier.WITNESS),
    ],
)
def test_a_client_meets_its_own_lower_cap(own: int | None, count: int, tier: Tier) -> None:
    bench = furnished()
    node = kitchen_node()
    client = replace(node, key_alone=replace(node.key_alone, max_entities=own))

    decision = lights_off(bench, client, *(*KITCHEN_LIGHTS, *SPOT_IDS)[:count])

    met = approved(decision).action.tier if tier is Tier.KEY_ALONE else asked(decision).tier
    assert met is tier


def test_a_clients_own_cap_above_the_policys_raises_nothing_even_if_it_got_past_the_load() -> None:
    bench = furnished()
    node = kitchen_node()
    generous = replace(node, key_alone=replace(node.key_alone, max_entities=32))

    decision = lights_off(bench, generous, *(*KITCHEN_LIGHTS, *SPOT_IDS)[:7])

    assert asked(decision).tier is Tier.WITNESS


@pytest.mark.parametrize(
    ("group", "reason"),
    [
        ("light.kitchen_and_study", ReasonCode.OUT_OF_SCOPE),  # one member in nobody's scope
        ("light.kitchen_and_rack", ReasonCode.NEVER_TIER),  # one member labelled critical_power
    ],
)
def test_a_wide_cap_changes_nothing_about_what_a_member_may_be(
    group: str, reason: ReasonCode
) -> None:
    bench = furnished(policy(32, 64))

    decision = lights_off(bench, kitchen_node(), group, Elm.kitchen_ceiling)

    assert outcome_of(decision) is DecisionOutcome.REFUSED
    assert refused(decision).reason is reason


def test_a_member_labelled_for_a_witness_still_asks_for_one_under_a_wide_cap() -> None:
    bench = furnished(policy(32, 64))

    decision = lights_off(bench, kitchen_node(), "light.kitchen_and_alarm")

    assert asked(decision).tier is Tier.WITNESS
    assert refused(lights_off(bench, NO_BUTTON, "light.kitchen_and_alarm")).reason is (
        ReasonCode.WITNESS_UNAVAILABLE
    )


def test_a_changed_cap_is_another_policy_hash_so_an_open_challenge_no_longer_fits() -> None:
    seven = (*KITCHEN_LIGHTS, *SPOT_IDS)[:7]

    def hashed(document: PolicyDocument) -> str:
        return asked(lights_off(furnished(document), kitchen_node(), *seven)).policy_hash

    assert hashed(policy(6, 12)) == hashed(elm_policy())
    assert len({hashed(policy(6, 12)), hashed(policy(5, 12)), hashed(policy(6, 13))}) == 3
