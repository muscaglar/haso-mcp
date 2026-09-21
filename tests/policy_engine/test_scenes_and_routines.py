"""Scenes and scripts can do anything, so only the ones the owner reviewed can ever be turned on.

A scene must be audited; a script is reachable ONLY as the script of a declared routine, through
`run_routine`, and is WITNESS unless the owner marked the routine key-alone.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.decisions import Approved, VerdictRule
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.ids import RoutineId
from haso_house.domain.never import NeverRule
from haso_house.domain.policy_rules import AuditedTargets, PolicyDocument, Routine
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.services import HouseService
from haso_house.domain.tiers import Tier
from haso_house.testing.builders import make_entity
from haso_house.testing.elm_cottage import (
    GOODNIGHT_SCRIPT,
    HALLWAY_CEILING,
    Elm,
    elm_policy,
    kitchen_node,
    lounge_node,
)
from tests.policy_engine.bench import (
    Bench,
    approved,
    asked,
    button_press,
    propose,
    refused,
    routine,
)

K = ActionKind
KITCHEN_PARTY = make_entity("scene.kitchen_party", area="kitchen", platform="homeassistant")
KITCHEN_SCRIPT = make_entity(
    "script.kitchen_goodnight", area="kitchen", platform="script", unique_id="elm-goodnight"
)
"""The goodnight routine's own script, moved into the kitchen: declared, audited and in scope."""


def test_an_audited_scene_in_the_clients_room_runs_on_the_key_alone() -> None:
    bench = Bench.build()

    decision = approved(
        bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, "scene.kitchen_cooking")))
    )

    (call,) = decision.action.calls
    assert (call.service, decision.action.tier) == (HouseService.SCENE_TURN_ON, Tier.KEY_ALONE)


def test_a_scene_the_owner_has_not_audited_is_out_of_scope() -> None:
    bench = Bench.build(extra=[KITCHEN_PARTY])
    proposal = propose(kitchen_node(), bench.act(K.TURN_ON, KITCHEN_PARTY.entity_id, named=True))

    decision = refused(bench.evaluate(proposal))
    (verdict,) = bench.engine.explain(proposal, bench.snapshot).verdicts

    assert (decision.reason, decision.blocked) == (ReasonCode.OUT_OF_SCOPE, ())
    assert (verdict.tier, verdict.rule) == (None, VerdictRule.UNAUDITED_SCENE)


def test_lights_and_an_audited_scene_become_one_call_per_service() -> None:
    bench = Bench.build()
    work = bench.act(K.TURN_ON, "scene.kitchen_cooking", Elm.kitchen_ceiling, "light.kitchen_table")

    decision = approved(bench.evaluate(propose(kitchen_node(), work)))

    sent = {call.service: call.entity_ids for call in decision.action.calls}
    assert sent == {
        HouseService.LIGHT_TURN_ON: (Elm.kitchen_ceiling, "light.kitchen_table"),
        HouseService.SCENE_TURN_ON: ("scene.kitchen_cooking",),
    }


@pytest.mark.parametrize("kind", list(ActionKind))
@pytest.mark.parametrize("tool", [EntryPoint.ACT, EntryPoint.HANDLE_UTTERANCE])
def test_act_can_never_produce_a_script_call(kind: ActionKind, tool: EntryPoint) -> None:
    # Even a declared, audited script in the caller's own room: `act` has no row for a script.
    bench = Bench.build(without=[Elm.goodnight], extra=[KITCHEN_SCRIPT])
    work = bench.act(kind, KITCHEN_SCRIPT.entity_id, value=50.0)

    decision = refused(bench.evaluate(propose(kitchen_node(), work, tool=tool)))

    assert decision.reason is ReasonCode.UNSUPPORTED_ACTION


def test_a_routine_put_through_another_tool_is_refused() -> None:
    # `ApprovedAction` would raise for it; the engine has to refuse first.
    bench = Bench.build()

    for tool in (EntryPoint.ACT, EntryPoint.HANDLE_UTTERANCE):
        decision = refused(bench.evaluate(propose(kitchen_node(), routine("goodnight"), tool=tool)))
        assert decision.reason is ReasonCode.UNSUPPORTED_ACTION


def test_a_routine_marked_key_alone_runs_its_script_on_the_key_alone() -> None:
    bench = Bench.build()

    decision = approved(bench.evaluate(propose(lounge_node(), routine("goodnight"))))

    (call,) = decision.action.calls
    assert (call.service, call.entity_ids) == (HouseService.SCRIPT_TURN_ON, (Elm.goodnight,))
    assert dict(call.data) == {}
    assert (decision.action.tier, decision.action.tool) == (Tier.KEY_ALONE, EntryPoint.RUN_ROUTINE)


def test_a_routine_is_witness_unless_the_owner_marked_it_key_alone() -> None:
    bench = Bench.build()
    proposal = propose(kitchen_node(), routine("welcome_home"))

    first = asked(bench.evaluate(proposal))
    second = approved(bench.evaluate(proposal, button_press()))
    no_pin = refused(bench.evaluate(propose(lounge_node(), routine("welcome_home"))))

    assert (first.kind, first.tier) == (ConfirmationKind.WITNESS, Tier.WITNESS)
    assert first.entity_ids == second.action.entity_ids == ("script.welcome_home",)
    assert second.action.tier is Tier.WITNESS
    assert no_pin.reason is ReasonCode.WITNESS_UNAVAILABLE


def test_a_routine_the_policy_does_not_declare_is_unknown() -> None:
    bench = Bench.build()

    decision = refused(bench.evaluate(propose(kitchen_node(), routine("open_the_garage"))))

    assert (decision.reason, decision.tier, decision.blocked) == (
        ReasonCode.UNKNOWN_ROUTINE,
        None,
        (),
    )


def test_a_routine_whose_script_does_not_resolve_is_unknown() -> None:
    bench = Bench.build(without=[Elm.goodnight])

    decision = refused(bench.evaluate(propose(kitchen_node(), routine("goodnight"))))

    assert decision.reason is ReasonCode.UNKNOWN_ROUTINE


def test_a_routine_whose_reference_is_not_a_script_is_unknown_and_nothing_raises() -> None:
    # The file parser refuses such a routine, but the document type does not: the engine must
    # not try to turn a light on as a script (the call itself would refuse to be built).
    lamp = Routine(RoutineId("lamp"), HALLWAY_CEILING, "Done.", key_alone=True)
    bench = Bench.build(replace(elm_policy(), routines=(*elm_policy().routines, lamp)))
    proposal = propose(kitchen_node(), routine("lamp"))

    decision = refused(bench.evaluate(proposal))
    explanation = bench.engine.explain(proposal, bench.snapshot)

    assert decision.reason is explanation.reason is ReasonCode.UNKNOWN_ROUTINE
    assert [verdict.rule for verdict in explanation.verdicts] == [VerdictRule.UNDECLARED_SCRIPT]


def test_a_routine_whose_script_is_not_on_the_audited_list_is_unknown() -> None:
    # The document and the audited list are built from one file; if they ever disagree, the
    # stricter one wins, exactly as it does in the lowest actuation layer.
    nothing_audited = AuditedTargets(scripts=frozenset(), scenes=frozenset())
    bench = Bench.build(audited=nothing_audited)
    proposal = propose(kitchen_node(), routine("goodnight"))

    decision = refused(bench.evaluate(proposal))
    (verdict,) = bench.engine.explain(proposal, bench.snapshot).verdicts

    assert decision.reason is ReasonCode.UNKNOWN_ROUTINE
    assert verdict.rule is VerdictRule.UNDECLARED_SCRIPT


def test_a_routine_whose_script_matches_a_never_rule_is_never_tier() -> None:
    pin = NeverRule(
        "elm.no_goodnight",
        domain=GOODNIGHT_SCRIPT.domain,
        platform=GOODNIGHT_SCRIPT.platform,
        unique_id=GOODNIGHT_SCRIPT.unique_id,
    )
    bench = Bench.build(replace(elm_policy(), never=(*elm_policy().never, pin)))

    decision = refused(bench.evaluate(propose(kitchen_node(), routine("goodnight"))))

    assert (decision.reason, decision.tier) == (ReasonCode.NEVER_TIER, Tier.NEVER)
    assert decision.blocked == ()  # a routine's script is not the caller's to know


def test_a_key_alone_routine_whose_script_is_labelled_for_a_witness_needs_one() -> None:
    labelled = make_entity(
        "script.goodnight",
        platform="script",
        unique_id=GOODNIGHT_SCRIPT.unique_id,
        labels=["haso_witness"],
    )
    bench = Bench.build(without=[Elm.goodnight], extra=[labelled])

    decision = asked(bench.evaluate(propose(kitchen_node(), routine("goodnight"))))

    assert (decision.kind, decision.tier) == (ConfirmationKind.WITNESS, Tier.WITNESS)


def test_an_empty_policy_offers_no_routine_and_no_scene() -> None:
    bench = Bench.build(PolicyDocument(serial=1))
    client = kitchen_node()
    scene = propose(client, bench.act(K.TURN_ON, "scene.kitchen_cooking"))

    assert refused(bench.evaluate(propose(client, routine("goodnight")))).reason is (
        ReasonCode.UNKNOWN_ROUTINE
    )
    assert refused(bench.evaluate(scene)).reason is ReasonCode.OUT_OF_SCOPE
    assert not isinstance(bench.evaluate(scene), Approved)
