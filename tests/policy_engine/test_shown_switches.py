"""A light that SHOWS a switch ("Show as light") cuts that switch's power, and is judged for it.

Voice cannot move a switch. So whatever the owner said of the switch, a label or a pin under
`never`, has to hold for the light, which is the only one of the two that a client can ask for.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    CRITICAL_LABEL,
    WITNESS_LABEL,
    ActionKind,
    ConfirmationKind,
    Decision,
    Entity,
    EntityState,
    NeverRule,
    ReasonCode,
    Tier,
    VerdictRule,
)
from haso_house.testing import (
    ELM_EPOCH,
    KITCHEN_COOKING_SCENE,
    elm_policy,
    kitchen_node,
    make_entity,
)
from tests.policy_engine.bench import Bench, approved, asked, light_group, propose, refused

PLUG = make_entity("switch.freezer_plug", platform="tplink", unique_id="elm-freezer")
LIGHT = replace(
    make_entity("light.freezer_plug", area="kitchen", platform="switch_as_x"), shows=PLUG
)
PIN = NeverRule("elm.freezer", domain="switch", platform="tplink", unique_id="elm-freezer")


def test_a_never_pin_of_the_switch_refuses_the_light() -> None:
    policy = elm_policy()
    pinned = Bench.build(replace(policy, never=(*policy.never, PIN)), extra=[PLUG, LIGHT])
    off = pinned.act(ActionKind.TURN_OFF, LIGHT.entity_id, named=True)

    decision = refused(pinned.evaluate(propose(kitchen_node(), off)))
    unpinned = Bench.build(extra=[PLUG, LIGHT]).evaluate(propose(kitchen_node(), off))

    assert (decision.reason, decision.tier) == (ReasonCode.NEVER_TIER, Tier.NEVER)
    assert decision.blocked == (LIGHT.entity_id,)
    assert approved(unpinned).action.entity_ids == (LIGHT.entity_id,)
    assert not pinned.engine.readable(kitchen_node(), [LIGHT], pinned.snapshot)


# ------------------------------------------------------------------------------------------------
# A light that shows a switch GROUP: Home Assistant passes the call on to every member.
# ------------------------------------------------------------------------------------------------

LAMP_PLUG = make_entity("switch.lamp_plug", platform="tplink")
OUTLETS = make_entity("switch.kitchen_outlets", platform="group")
INNER = make_entity("switch.inner_outlets", platform="group")
ALL_OUTLETS = replace(
    make_entity("light.kitchen_outlets", area="kitchen", platform="switch_as_x"), shows=OUTLETS
)


def listing(group: Entity, *members: Entity | str) -> tuple[Entity, EntityState]:
    """A switch group and the state that lists its members; one that lists none is unavailable."""
    ids = [member if isinstance(member, str) else member.entity_id for member in members]
    listed = {"entity_id": ids} if ids else {}
    return group, EntityState(group.entity_id, "on", ELM_EPOCH, ELM_EPOCH, listed)


def outlets(
    plug: Entity, *never: NeverRule, groups: tuple[tuple[Entity, EntityState], ...] = ()
) -> Bench:
    """The kitchen's outlets, `plug` among them, switched as one light; or as `groups` says."""
    policy = elm_policy()
    return Bench.build(
        replace(policy, never=(*policy.never, *never)),
        extra=[plug, LAMP_PLUG, ALL_OUTLETS],
        groups=groups or [listing(OUTLETS, LAMP_PLUG, plug)],
    )


def off(bench: Bench) -> Decision:
    work = bench.act(ActionKind.TURN_OFF, ALL_OUTLETS.entity_id, named=True)
    return bench.evaluate(propose(kitchen_node(), work))


CRITICAL = replace(PLUG, labels=frozenset({CRITICAL_LABEL}))
WITNESSED = replace(PLUG, labels=frozenset({WITNESS_LABEL}))
NESTED = (listing(OUTLETS, LAMP_PLUG, INNER), listing(INNER, PLUG.entity_id))


@pytest.mark.parametrize(
    "bench",
    [
        outlets(CRITICAL),
        outlets(PLUG, PIN),
        outlets(CRITICAL, groups=NESTED),
        outlets(
            PLUG,
            NeverRule("elm.inner", platform="group", unique_id="elm-inner-outlets"),
            groups=NESTED,
        ),
    ],
    ids=["a label", "a pin", "in a group of the group", "a pin of the group in the group"],
)
def test_a_light_over_a_switch_group_is_refused_for_one_never_member(bench: Bench) -> None:
    decision = refused(off(bench))

    assert (decision.reason, decision.tier) == (ReasonCode.NEVER_TIER, Tier.NEVER)
    assert decision.blocked == (), "the plug behind it was never named by the caller"


def test_a_light_over_a_switch_group_asks_for_the_press_that_one_member_needs() -> None:
    decision = asked(off(outlets(WITNESSED)))

    assert decision.kind is ConfirmationKind.WITNESS
    assert decision.entity_ids == (ALL_OUTLETS.entity_id,)


def test_a_light_over_plugs_of_which_nothing_was_said_is_one_light_on_the_key_alone() -> None:
    # "Never a switch" is about asking for a switch. The owner made this one a light on purpose.
    bench = outlets(PLUG, NeverRule("elm.switches", domain="switch"))

    assert approved(off(bench)).action.entity_ids == (ALL_OUTLETS.entity_id,)


@pytest.mark.parametrize(
    "listed", [(), (LAMP_PLUG, "switch.removed_last_year")], ids=["unavailable", "a gone member"]
)
def test_a_switch_group_whose_members_cannot_be_read_is_never_taken_for_harmless(
    listed: tuple[Entity | str, ...],
) -> None:
    decision = refused(off(outlets(PLUG, groups=(listing(OUTLETS, *listed),))))

    assert decision.reason is ReasonCode.OUT_OF_SCOPE


@pytest.mark.parametrize(
    ("bench", "offered"),
    [
        (outlets(PLUG), True),
        (outlets(WITNESSED), True),
        (outlets(CRITICAL), False),
        (outlets(PLUG, PIN), False),
        (outlets(CRITICAL, groups=NESTED), False),
        (outlets(PLUG, groups=(listing(OUTLETS),)), False),
        (outlets(PLUG, groups=(listing(OUTLETS, "switch.removed_last_year"),)), False),
    ],
    ids=["harmless", "a press", "a label", "a pin", "nested", "unavailable", "a gone member"],
)
def test_a_light_that_no_request_can_move_is_not_offered_as_a_thing_of_the_room(
    bench: Bench, offered: bool
) -> None:
    # Offered, it was kept in a scene ("Saved.") that was then refused at every run.
    readable = bench.engine.readable(kitchen_node(), [ALL_OUTLETS], bench.snapshot)

    assert readable == ((ALL_OUTLETS,) if offered else ())


# ------------------------------------------------------------------------------------------------
# An audited scene that sets such a light: Home Assistant moves the plugs behind it all the same.
# ------------------------------------------------------------------------------------------------

COOKING = make_entity(
    "scene.kitchen_cooking",
    area="kitchen",
    platform="homeassistant",
    unique_id=KITCHEN_COOKING_SCENE.unique_id,
)


def cooking(member: str, plug: Entity, *never: NeverRule) -> tuple[Bench, Decision]:
    """What becomes of the kitchen's audited scene while it sets `member`, with `plug` behind it."""
    policy = replace(
        elm_policy(), never=(*elm_policy().never, *never), audited_scenes=frozenset({COOKING.ref})
    )
    bench = Bench.build(
        policy,
        without=[COOKING.entity_id],
        extra=[plug, LAMP_PLUG, ALL_OUTLETS],
        groups=[
            listing(COOKING, member),
            light_group("all", ALL_OUTLETS.entity_id),
            listing(OUTLETS, LAMP_PLUG, INNER),
            listing(INNER, OUTLETS, plug),  # and round again: a loop must end
        ],
    )
    work = bench.act(ActionKind.TURN_ON, COOKING.entity_id)
    return bench, bench.evaluate(propose(kitchen_node(), work))


@pytest.mark.parametrize("member", [ALL_OUTLETS.entity_id, "light.all"])
@pytest.mark.parametrize(("plug", "never"), [(CRITICAL, ()), (PLUG, (PIN,))], ids=["label", "pin"])
def test_an_audited_scene_that_sets_a_light_over_a_never_plug_is_not_run(
    member: str, plug: Entity, never: tuple[NeverRule, ...]
) -> None:
    bench, decision = cooking(member, plug, *never)
    proposal = propose(kitchen_node(), bench.act(ActionKind.TURN_ON, COOKING.entity_id))

    (verdict,) = bench.engine.explain(proposal, bench.snapshot).verdicts

    assert refused(decision).reason is ReasonCode.OUT_OF_SCOPE
    assert verdict.rule is VerdictRule.SCENE_CHANGED


def test_an_audited_scene_that_sets_a_light_over_harmless_plugs_runs_as_reviewed() -> None:
    # Nor does "never a switch" speak of plugs that the owner made one light on purpose.
    _, decision = cooking(ALL_OUTLETS.entity_id, PLUG, NeverRule("elm.plugs", domain="switch"))

    assert approved(decision).action.entity_ids == (COOKING.entity_id,)


@pytest.mark.parametrize("member", [ALL_OUTLETS.entity_id, "light.all"])
def test_an_audited_scene_that_sets_a_light_over_a_plug_kept_for_the_button_asks_for_the_press(
    member: str,
) -> None:
    _, decision = cooking(member, WITNESSED)

    assert asked(decision).kind is ConfirmationKind.WITNESS
    assert asked(decision).entity_ids == (COOKING.entity_id,)
