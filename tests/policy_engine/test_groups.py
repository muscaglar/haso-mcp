"""A Home Assistant group is judged as its members: counted, scoped, held to NEVER and called.

"Turn off downstairs" names one entity and switches many. What Home Assistant acts on is what the
engine decides on, and a group whose members cannot be read in full is nothing to act on.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    ActionKind,
    ConfirmationKind,
    DecisionOutcome,
    Entity,
    EntityState,
    HouseService,
    NeverRule,
    ReasonCode,
    Tier,
    VerdictRule,
    outcome_of,
)
from haso_house.ports import LogEvent
from haso_house.testing import ELM_EPOCH, Elm, elm_policy, kitchen_node, make_entity
from tests.policy_engine.bench import (
    KITCHEN_LIGHTS,
    Bench,
    approved,
    asked,
    button_press,
    light_group,
    more_kitchen_lights,
    propose,
    refused,
)

K = ActionKind
SPOTS = more_kitchen_lights(10)
SPOT_IDS = tuple(spot.entity_id for spot in SPOTS)
PAIR = light_group("kitchen_pair", "light.kitchen_counter", Elm.kitchen_ceiling)
UNAVAILABLE = make_entity("light.kitchen_unavailable", area="kitchen", platform="group")
"""Home Assistant drops the member list together with the group: its state lists nothing."""

GROUPS: tuple[tuple[Entity, EntityState], ...] = (
    PAIR,
    light_group("kitchen_nested", "light.kitchen_pair", "light.kitchen_table"),
    light_group("kitchen_loop", "light.kitchen_loop", Elm.kitchen_ceiling),
    light_group("kitchen_seven", *KITCHEN_LIGHTS, *SPOT_IDS[:4]),
    light_group("kitchen_thirteen", *KITCHEN_LIGHTS, *SPOT_IDS),
    light_group("kitchen_and_door", Elm.kitchen_ceiling, Elm.door_release),
    light_group("kitchen_and_lounge", Elm.kitchen_ceiling, Elm.lounge_lamp),
    light_group("kitchen_and_gone", Elm.kitchen_ceiling, "light.removed_last_year"),
    (UNAVAILABLE, EntityState(UNAVAILABLE.entity_id, "unavailable", ELM_EPOCH, ELM_EPOCH, {})),
)

_NEVER = ReasonCode.NEVER_TIER
_ALONE = (DecisionOutcome.APPROVED, None)
_WITNESS = (DecisionOutcome.NEEDS_CONFIRMATION, None)
MEMBERS_DECIDE: dict[str, tuple[tuple[DecisionOutcome, ReasonCode | None], tuple[str, ...]]] = {
    # the group the kitchen node acts on -> the answer, and the members it is about
    "light.kitchen_pair": (_ALONE, (Elm.kitchen_ceiling, "light.kitchen_counter")),
    "light.kitchen_nested": (_ALONE, KITCHEN_LIGHTS),  # a group in a group
    "light.kitchen_loop": (_ALONE, (Elm.kitchen_ceiling,)),  # it lists itself: its OTHER members
    "light.kitchen_seven": (_WITNESS, tuple(sorted((*KITCHEN_LIGHTS, *SPOT_IDS[:4])))),
    "light.kitchen_and_lounge": (_WITNESS, (Elm.kitchen_ceiling, Elm.lounge_lamp)),
    "light.kitchen_thirteen": ((DecisionOutcome.REFUSED, ReasonCode.TOO_MANY_TARGETS), ()),
    "light.kitchen_and_door": ((DecisionOutcome.REFUSED, ReasonCode.NEVER_TIER), ()),
    # A member list that cannot be read in full: fail closed, and look exactly like "not yours".
    "light.kitchen_and_gone": ((DecisionOutcome.REFUSED, ReasonCode.OUT_OF_SCOPE), ()),
    "light.kitchen_unavailable": ((DecisionOutcome.REFUSED, ReasonCode.OUT_OF_SCOPE), ()),
}


def furnished() -> Bench:
    return Bench.build(extra=SPOTS, groups=GROUPS)


@pytest.mark.parametrize("group", MEMBERS_DECIDE)
def test_the_members_decide_what_a_group_costs_and_only_members_are_ever_called(
    group: str,
) -> None:
    (outcome, reason), members = MEMBERS_DECIDE[group]
    bench = furnished()

    decision = bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, group, named=True)))

    assert outcome_of(decision) is outcome
    if outcome is DecisionOutcome.REFUSED:
        # `blocked` names only ids the caller wrote out, and it wrote out the GROUP: a NEVER
        # member hidden in it is never named back.
        assert (refused(decision).reason, refused(decision).blocked) == (reason, ())
    elif outcome is DecisionOutcome.NEEDS_CONFIRMATION:
        assert (asked(decision).kind, asked(decision).tier) == (
            ConfirmationKind.WITNESS,
            Tier.WITNESS,
        )
        assert asked(decision).entity_ids == members
    else:
        (call,) = approved(decision).action.calls
        assert (call.service, call.entity_ids) == (HouseService.LIGHT_TURN_ON, members)


def test_the_witness_prompt_counts_the_members_and_their_rooms_not_the_group() -> None:
    bench = furnished()

    def prompt(group: str) -> str:
        return asked(bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, group)))).prompt

    assert prompt("light.kitchen_seven") == (
        "Press the confirm button to turn on 7 things in the Kitchen."
    )
    assert prompt("light.kitchen_and_lounge") == (
        "Press the confirm button to turn on 2 things in 2 rooms."
    )


def test_a_never_member_is_logged_by_its_rule_and_explained_member_by_member() -> None:
    bench = furnished()
    proposal = propose(kitchen_node(), bench.act(K.TURN_ON, "light.kitchen_and_door"))

    bench.evaluate(proposal)
    explanation = bench.engine.explain(proposal, bench.snapshot)

    (blocked,) = bench.telemetry.events_named(LogEvent.POLICY_NEVER_BLOCKED)
    assert blocked.fields == {"rule_id": "elm.door_release", "entity_count": 1}
    assert [(verdict.entity_id, verdict.tier) for verdict in explanation.verdicts] == [
        (Elm.door_release, Tier.NEVER),
        (Elm.kitchen_ceiling, Tier.KEY_ALONE),
    ]


def test_a_group_that_gains_a_member_under_a_pending_confirmation_is_another_decision() -> None:
    # The question was about two lights. Somebody edits the group before the button is pressed:
    # the use case compares `entity_ids` and `policy_hash`, and must see that it is no longer so.
    group = "kitchen_and_lounge"
    before = Bench.build(groups=[light_group(group, Elm.kitchen_ceiling, Elm.lounge_lamp)])
    wider = light_group(group, Elm.kitchen_ceiling, Elm.lounge_lamp, "light.lounge_shelf")
    after = Bench.build(groups=[wider])
    proposal = propose(kitchen_node(), before.act(K.TURN_ON, f"light.{group}"))

    first = asked(before.evaluate(proposal))
    unchanged = approved(before.evaluate(proposal, button_press()))
    edited = approved(after.evaluate(proposal, button_press()))

    assert (unchanged.action.entity_ids, unchanged.action.policy_hash) == (
        first.entity_ids,
        first.policy_hash,
    )
    assert edited.action.entity_ids == (*first.entity_ids, "light.lounge_shelf")
    assert edited.action.policy_hash != first.policy_hash


# ------------------------------------------------------------------------------------------------
# What the owner says of the GROUP itself: a label on it, or a NEVER pin of it.
# ------------------------------------------------------------------------------------------------

STRIP = "light.server_strip"


def strip(*labels: str) -> tuple[Entity, EntityState]:
    """A group of two kitchen lights that carry no label, and the labels the GROUP carries."""
    entity, state = light_group("server_strip", Elm.kitchen_ceiling, "light.kitchen_counter")
    return replace(entity, labels=frozenset(labels)), state


def test_a_group_the_owner_labelled_critical_power_is_never_acted_on_through_its_members() -> None:
    around = light_group("around_the_rack", STRIP, "light.kitchen_table")
    bench = Bench.build(groups=[strip("critical_power"), around])

    named = refused(
        bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_OFF, STRIP, named=True)))
    )
    nested = refused(
        bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_OFF, "light.around_the_rack")))
    )

    assert (named.reason, named.tier, named.blocked) == (_NEVER, Tier.NEVER, (STRIP,))
    assert (nested.reason, nested.blocked) == (_NEVER, ()), "a group in a group is still the group"
    logged = bench.telemetry.events_named(LogEvent.POLICY_NEVER_BLOCKED)
    assert [event.fields for event in logged] == [
        {"rule_id": "builtin.critical_power", "entity_count": 1}
    ] * 2


def test_a_group_pinned_under_never_is_refused_and_each_of_its_members_still_answers_alone() -> (
    None
):
    pin = NeverRule("elm.strip", domain="light", platform="group", unique_id="elm-server-strip")
    policy = elm_policy()
    group = strip()
    assert pin.matches(group[0])
    bench = Bench.build(replace(policy, never=(*policy.never, pin)), groups=[group])

    whole = refused(bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_OFF, STRIP))))
    one = bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_OFF, Elm.kitchen_ceiling)))

    assert whole.reason is _NEVER
    assert approved(one).action.tier is Tier.KEY_ALONE  # the pin is about the group


def test_a_group_labelled_haso_witness_needs_the_press_however_few_its_members() -> None:
    bench = Bench.build(groups=[strip("haso_witness")])
    proposal = propose(kitchen_node(), bench.act(K.TURN_OFF, STRIP))

    question = asked(bench.evaluate(proposal))
    explained = bench.engine.explain(proposal, bench.snapshot)

    assert (question.kind, question.tier) == (ConfirmationKind.WITNESS, Tier.WITNESS)
    assert question.entity_ids == (Elm.kitchen_ceiling, "light.kitchen_counter")
    assert (STRIP, VerdictRule.WITNESS_LABEL) in [
        (verdict.entity_id, verdict.rule) for verdict in explained.verdicts
    ]
    assert approved(bench.evaluate(proposal, button_press())).action.tier is Tier.WITNESS


def test_what_lies_beyond_the_scope_is_not_told_by_the_label_of_a_group_around_it() -> None:
    entity, state = light_group("bedroom_and_kitchen", Elm.kitchen_ceiling, "light.bedroom_lamp")
    group = replace(entity, labels=frozenset({"critical_power"}))
    bench = Bench.build(groups=[(group, state)])

    decision = refused(
        bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_OFF, entity.entity_id)))
    )

    assert decision.reason is ReasonCode.OUT_OF_SCOPE


def test_a_group_of_blinds_with_no_device_class_is_no_door_its_blinds_are_judged_by_theirs() -> (
    None
):
    # Home Assistant gives a cover group no device class. Only a COVER without one may be a door.
    group = make_entity("cover.lounge_blinds", area="lounge", platform="group")
    listed = EntityState(
        group.entity_id, "open", ELM_EPOCH, ELM_EPOCH, {"entity_id": [Elm.lounge_blind]}
    )
    bench = Bench.build(groups=[(group, listed)])

    decision = bench.evaluate(propose(kitchen_node(), bench.act(K.CLOSE, group.entity_id)))

    assert asked(decision).kind is ConfirmationKind.WITNESS
