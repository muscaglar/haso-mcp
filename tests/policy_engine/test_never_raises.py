"""Properties over arbitrary proposals drawn from Elm Cottage (see `proposals.py`).

`evaluate` and `explain` never raise for a well-typed proposal. A wrong mint would raise
`ForgedApprovalError`, so this also shows that the engine never asks for an approval the domain
would refuse. The two always agree, and whatever is approved stays inside every limit of its tier.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain.challenges import MAX_CHALLENGE_TTL_S
from haso_house.domain.decisions import (
    Approved,
    EntityAction,
    NeedsConfirmation,
    ProposedAction,
    Refused,
    RoutineRun,
    outcome_of,
)
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.evidence import ConfirmationProof, EventOrigin, Evidence
from haso_house.domain.ids import EntityId, RoutineId
from haso_house.domain.never import NeverRules
from haso_house.domain.policy_rules import KEY_ALONE_SERVICES, PolicyDocument, Routine
from haso_house.domain.services import HouseService
from haso_house.domain.tiers import KEY_ALONE_MAX_ENTITIES, WITNESS_MAX_ENTITIES, Tier
from haso_house.testing.elm_cottage import HALLWAY_CEILING, elm_policy
from tests.policy_engine.bench import REF, Bench
from tests.policy_engine.proposals import Case, cases

PROPERTY = settings(derandomize=True, database=None, deadline=None, max_examples=600)
PARTY = Routine(RoutineId("party"), HALLWAY_CEILING, "Done.", key_alone=True)
"""A routine whose reference is a LIGHT: the type allows what the file parser refuses."""

MISFILED = replace(elm_policy(), routines=(*elm_policy().routines, PARTY))
DOCUMENTS = st.sampled_from([elm_policy(), PolicyDocument(serial=1), MISFILED])
KEY_ALONE_REACH = KEY_ALONE_SERVICES | {HouseService.SCRIPT_TURN_ON}


@PROPERTY
@given(case=cases, document=DOCUMENTS)
def test_evaluate_never_raises_and_whatever_it_allows_stays_inside_every_limit(
    case: Case, document: PolicyDocument
) -> None:
    proposal, proof = case
    bench = Bench.build(document)

    decision = bench.engine.evaluate(proposal, REF, bench.snapshot, proof)

    if not proposal.claims.well_formed:  # an unusable claim: tainted, and no wake word
        assert isinstance(decision, Refused)
    if isinstance(decision, Refused):
        work = proposal.work
        named = work.named_ids if isinstance(work, EntityAction) else frozenset[EntityId]()
        assert set(decision.blocked) <= named
        return
    ids = decision.action.entity_ids if isinstance(decision, Approved) else decision.entity_ids
    tier = decision.action.tier if isinstance(decision, Approved) else decision.tier
    targets = [bench.snapshot.entities[entity_id] for entity_id in ids]
    assert 0 < len(ids) <= WITNESS_MAX_ENTITIES
    assert tier in (Tier.KEY_ALONE, Tier.WITNESS)
    never = NeverRules.with_additions(document.never)
    assert all(never.match(target) is None for target in targets)
    if isinstance(proposal.work, EntityAction):
        assert len(bench.engine.readable(proposal.client, targets)) == len(targets)
    if isinstance(decision, Approved):
        check_approval(decision, proposal, proof, bench)


def check_approval(
    decision: Approved, proposal: ProposedAction, proof: ConfirmationProof | None, bench: Bench
) -> None:
    action = decision.action
    services = {call.service for call in action.calls}
    assert bench.seal.covers(action)
    assert (action.client_id, action.tool) == (proposal.client.client_id, proposal.tool)
    assert (action.proof, action.ref) == (proof, REF)
    if proof is not None:
        stamped = proof.observed_at if isinstance(proof, Evidence) else proof.accepted_at
        age = bench.clock.now() - stamped
        assert timedelta(0) <= age <= timedelta(seconds=MAX_CHALLENGE_TTL_S)
    if HouseService.SCRIPT_TURN_ON in services:
        assert isinstance(proposal.work, RoutineRun)
        assert proposal.tool is EntryPoint.RUN_ROUTINE
    if action.tier is Tier.KEY_ALONE:
        assert len(action.entity_ids) <= KEY_ALONE_MAX_ENTITIES
        assert services <= KEY_ALONE_REACH
    else:
        assert isinstance(proof, Evidence)
        assert proof.client_id == proposal.client.client_id
        assert proof.witness == proposal.client.witness_pin
        assert proof.origin is EventOrigin.LOCAL


@PROPERTY
@given(case=cases, document=DOCUMENTS)
def test_explain_never_raises_and_always_agrees_with_evaluate(
    case: Case, document: PolicyDocument
) -> None:
    proposal, _ = case
    bench = Bench.build(document)

    explanation = bench.engine.explain(proposal, bench.snapshot)
    decision = bench.engine.evaluate(proposal, REF, bench.snapshot)

    assert explanation.outcome is outcome_of(decision)
    assert explanation.policy_serial == document.serial
    if isinstance(decision, Refused):
        assert (explanation.reason, explanation.tier) == (decision.reason, decision.tier)
        assert (explanation.services, explanation.adjustment) == ((), None)
    elif isinstance(decision, NeedsConfirmation):
        assert (explanation.confirmation, explanation.tier) == (decision.kind, decision.tier)
        assert {verdict.entity_id for verdict in explanation.verdicts} == set(decision.entity_ids)
    else:
        action = decision.action
        assert (explanation.confirmation, explanation.tier) == (None, action.tier)
        assert set(explanation.services) == {call.service for call in action.calls}
        assert explanation.adjustment == decision.adjustment
