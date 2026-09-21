"""PROOF IS BOUND: what unlocks a confirmed action, and what is refused as `challenge_mismatch`.

The engine is the second of three layers that check evidence (after the challenge ledger, before
`ApprovedAction`), and the only one that checks the PIN. Each test goes red when its condition is
removed from the engine: a wrong approval either comes back, or the approval itself raises.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.domain.challenges import MAX_CHALLENGE_TTL_S
from haso_house.domain.evidence import EventOrigin, Evidence, SoftConfirmation
from haso_house.domain.ids import LabelId
from haso_house.domain.policy_rules import WITNESS_LABEL
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.tiers import Tier
from haso_house.testing.builders import make_entity
from haso_house.testing.elm_cottage import LOUNGE_BUTTON, Elm, kitchen_node
from haso_house.testing.fake_clock import ELM_EPOCH
from tests.policy_engine.bench import (
    REF,
    Bench,
    approved,
    asked,
    button_press,
    propose,
    refused,
    routine,
    soft_yes,
    unattended,
)

K = ActionKind
LIFETIME = timedelta(seconds=MAX_CHALLENGE_TTL_S)
TICK = timedelta(microseconds=1)
NAIVE = datetime(2026, 3, 2, 8, 0)  # noqa: DTZ001  a time with no zone is the thing under test


def test_evidence_on_this_clients_own_pin_approves_a_witness_action() -> None:
    bench = Bench.build()
    proposal = propose(kitchen_node(), bench.act(K.TURN_ON, Elm.lounge_lamp))
    press = button_press()

    decision = approved(bench.evaluate(proposal, press))

    action = decision.action
    assert (action.tier, action.proof) == (Tier.WITNESS, press)
    assert (action.ref, action.approved_at) == (REF, bench.clock.now())
    assert action.entity_ids == (Elm.lounge_lamp,)
    assert bench.seal.covers(action)


@pytest.mark.parametrize(
    "forged",
    [
        pytest.param(button_press("lounge-node"), id="another client's"),
        pytest.param(button_press(witness=LOUNGE_BUTTON), id="another pin's"),
        pytest.param(button_press(origin=EventOrigin.REMOTE), id="of REMOTE origin"),
        pytest.param(button_press(observed_at=ELM_EPOCH - LIFETIME * 2), id="stale"),
        # The lower bound is `ApprovedAction`'s, to the microsecond: were the engine any more
        # lenient, the approval would refuse to be minted and `evaluate` would raise. Half a
        # second is inside what the challenge ledger tolerates of a house clock that runs ahead.
        pytest.param(button_press(observed_at=ELM_EPOCH + TICK), id="a moment ahead of the clock"),
        pytest.param(
            button_press(observed_at=ELM_EPOCH + timedelta(seconds=0.5)),
            id="half a second ahead of the clock",
        ),
        pytest.param(button_press(observed_at=NAIVE), id="of no time zone"),
    ],
)
def test_evidence_that_is_not_bound_to_this_client_and_request_is_a_mismatch(
    forged: Evidence,
) -> None:
    bench = Bench.build()
    proposal = propose(kitchen_node(), bench.act(K.TURN_ON, Elm.lounge_lamp))

    decision = refused(bench.evaluate(proposal, forged))

    assert (decision.reason, decision.tier) == (ReasonCode.CHALLENGE_MISMATCH, Tier.WITNESS)


def test_evidence_is_good_for_exactly_one_challenge_lifetime() -> None:
    bench = Bench.build()
    proposal = propose(kitchen_node(), bench.act(K.TURN_ON, Elm.lounge_lamp))
    at_the_limit = button_press(observed_at=ELM_EPOCH - LIFETIME)
    just_past_it = button_press(observed_at=ELM_EPOCH - LIFETIME - TICK)

    assert approved(bench.evaluate(proposal, at_the_limit)).action.proof == at_the_limit
    assert refused(bench.evaluate(proposal, just_past_it)).reason is ReasonCode.CHALLENGE_MISMATCH


def test_forged_evidence_is_refused_for_a_key_alone_action_too() -> None:
    bench = Bench.build()
    proposal = propose(kitchen_node(), bench.act(K.TURN_ON, Elm.kitchen_ceiling))

    decision = refused(bench.evaluate(proposal, button_press(witness=LOUNGE_BUTTON)))
    honest = approved(bench.evaluate(proposal, button_press()))

    assert (decision.reason, decision.tier) == (ReasonCode.CHALLENGE_MISMATCH, Tier.KEY_ALONE)
    assert honest.action.tier is Tier.KEY_ALONE


def test_a_soft_confirmation_is_accepted_only_for_the_key_alone_tier() -> None:
    bench = Bench.build()
    client, yes = kitchen_node(), soft_yes()
    own_room = propose(client, bench.act(K.TURN_ON, Elm.kitchen_ceiling), claims=unattended())
    next_room = propose(client, bench.act(K.TURN_ON, Elm.lounge_lamp), claims=unattended())
    whole_house = propose(client, routine("welcome_home"), claims=unattended())

    assert approved(bench.evaluate(own_room, yes)).action.proof == yes
    for wider in (next_room, whole_house):
        decision = refused(bench.evaluate(wider, yes))
        assert (decision.reason, decision.tier) == (ReasonCode.CHALLENGE_MISMATCH, Tier.WITNESS)


@pytest.mark.parametrize(
    "reused",
    [
        pytest.param(soft_yes(ELM_EPOCH - LIFETIME - TICK), id="stale"),
        pytest.param(soft_yes(ELM_EPOCH + TICK), id="ahead of the clock"),
        pytest.param(soft_yes(NAIVE), id="of no time zone"),
    ],
)
def test_a_soft_confirmation_that_was_not_given_just_now_is_a_mismatch(
    reused: SoftConfirmation,
) -> None:
    bench = Bench.build()
    proposal = propose(
        kitchen_node(), bench.act(K.TURN_ON, Elm.kitchen_ceiling), claims=unattended()
    )
    at_the_limit = soft_yes(ELM_EPOCH - LIFETIME)

    decision = refused(bench.evaluate(proposal, reused))

    assert (decision.reason, decision.tier) == (ReasonCode.CHALLENGE_MISMATCH, Tier.KEY_ALONE)
    assert approved(bench.evaluate(proposal, at_the_limit)).action.proof == at_the_limit


def test_a_proof_does_not_lift_any_earlier_refusal() -> None:
    bench = Bench.build()
    client = kitchen_node()
    lock = propose(client, bench.act(K.TURN_ON, Elm.front_door))
    tainted = propose(client, bench.act(K.TURN_ON, Elm.lounge_lamp), session_tainted=True)

    assert refused(bench.evaluate(lock, button_press())).reason is ReasonCode.NEVER_TIER
    assert refused(bench.evaluate(tainted, button_press())).reason is ReasonCode.TAINTED_SESSION


def test_the_policy_hash_is_the_same_with_and_without_the_proof() -> None:
    bench = Bench.build()
    client = kitchen_node()
    witnessed = propose(client, bench.act(K.SET_TEMPERATURE, Elm.lounge_thermostat, value=28.0))
    soft = propose(client, bench.act(K.TURN_ON, Elm.kitchen_ceiling), claims=unattended())

    for proposal, proof in ((witnessed, button_press()), (soft, soft_yes())):
        first = asked(bench.evaluate(proposal))
        second = approved(bench.evaluate(proposal, proof))
        assert first.policy_hash == second.action.policy_hash
        assert first.entity_ids == second.action.entity_ids


def test_the_policy_hash_changes_when_the_registry_changes_under_a_pending_confirmation() -> None:
    before = Bench.build()
    lamp = before.snapshot.entities[Elm.lounge_lamp]
    relabelled = replace(lamp, labels=frozenset({*lamp.labels, LabelId("elm_fragile")}))
    after = Bench.build(without=[Elm.lounge_lamp], extra=[relabelled])
    # The use case proposes what it resolved; the engine reads the SNAPSHOT's entity either way.
    proposal = propose(kitchen_node(), before.act(K.TURN_ON, Elm.lounge_lamp))

    first = asked(before.evaluate(proposal))
    second = approved(after.evaluate(proposal, button_press()))

    assert first.policy_hash != second.action.policy_hash


def test_the_snapshot_not_the_proposal_says_what_a_target_is() -> None:
    # A stale copy of an entity (resolved before the owner labelled it) must not lower its tier.
    stale = make_entity("light.kitchen_ceiling", area="kitchen", platform="hue")
    labelled = replace(stale, labels=frozenset({WITNESS_LABEL}))
    bench = Bench.build(without=[Elm.kitchen_ceiling], extra=[labelled])
    work = replace(bench.act(K.TURN_ON, Elm.kitchen_ceiling), entities=(stale,))

    assert asked(bench.evaluate(propose(kitchen_node(), work))).tier is Tier.WITNESS
