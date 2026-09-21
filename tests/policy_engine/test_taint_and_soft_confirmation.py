"""What a client says about its turn can only RAISE: taint refuses, no wake word asks a soft yes."""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain.actions import ActionKind
from haso_house.domain.challenges import ConfirmationKind
from haso_house.domain.decisions import Approved, NeedsConfirmation, ProposedWork
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.policy_rules import SoftConfirmPolicy
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.tiers import Tier
from haso_house.domain.turn import TurnClaims
from haso_house.testing.builders import clean_claims
from haso_house.testing.elm_cottage import Elm, elm_policy, kitchen_node
from tests.policy_engine.bench import (
    Bench,
    approved,
    asked,
    propose,
    refused,
    routine,
    unattended,
)

K = ActionKind
TAINTED_CLAIM = replace(clean_claims(), tainted=True)


def kitchen_light(bench: Bench) -> ProposedWork:
    return bench.act(K.TURN_ON, Elm.kitchen_ceiling)


@pytest.mark.parametrize("tool", [EntryPoint.ACT, EntryPoint.RUN_ROUTINE])
def test_a_session_the_server_holds_as_tainted_is_refused(tool: EntryPoint) -> None:
    bench = Bench.build()
    work = routine("goodnight") if tool is EntryPoint.RUN_ROUTINE else kitchen_light(bench)

    decision = refused(bench.evaluate(propose(kitchen_node(), work, session_tainted=True)))
    clean = approved(bench.evaluate(propose(kitchen_node(), work)))

    assert (decision.reason, decision.tier) == (ReasonCode.TAINTED_SESSION, Tier.KEY_ALONE)
    assert clean.action.tier is Tier.KEY_ALONE


def test_a_tainted_claim_raises_even_when_the_server_holds_the_session_as_clean() -> None:
    bench = Bench.build()
    proposal = propose(kitchen_node(), kitchen_light(bench), claims=TAINTED_CLAIM)

    assert refused(bench.evaluate(proposal)).reason is ReasonCode.TAINTED_SESSION


def test_a_clean_claim_never_cleans_a_session_the_server_holds_as_tainted() -> None:
    bench = Bench.build()
    proposal = propose(
        kitchen_node(), kitchen_light(bench), claims=clean_claims(), session_tainted=True
    )

    assert refused(bench.evaluate(proposal)).reason is ReasonCode.TAINTED_SESSION


def test_the_fast_path_is_refused_for_taint_only_when_the_turn_had_no_wake_word() -> None:
    bench = Bench.build()
    fast = EntryPoint.HANDLE_UTTERANCE
    work = kitchen_light(bench)
    after_wake_word = propose(kitchen_node(), work, tool=fast, session_tainted=True)
    follow_up = propose(kitchen_node(), work, tool=fast, claims=unattended(), session_tainted=True)

    assert approved(bench.evaluate(after_wake_word)).action.tool is fast
    assert refused(bench.evaluate(follow_up)).reason is ReasonCode.TAINTED_SESSION


@pytest.mark.parametrize(
    "tool", [EntryPoint.ACT, EntryPoint.RUN_ROUTINE, EntryPoint.HANDLE_UTTERANCE]
)
def test_a_missing_or_malformed_claim_counts_as_tainted_with_no_wake_word(
    tool: EntryPoint,
) -> None:
    bench = Bench.build()
    work = routine("goodnight") if tool is EntryPoint.RUN_ROUTINE else kitchen_light(bench)
    proposal = propose(kitchen_node(), work, tool=tool, claims=TurnClaims.untrusted())

    assert refused(bench.evaluate(proposal)).reason is ReasonCode.TAINTED_SESSION


@pytest.mark.parametrize(
    "tool", [EntryPoint.ACT, EntryPoint.RUN_ROUTINE, EntryPoint.HANDLE_UTTERANCE]
)
def test_an_unusable_claim_is_tainted_with_no_wake_word_whatever_its_own_flags_say(
    tool: EntryPoint,
) -> None:
    # "Clean, after a wake word" from a claim the server could not use: neither flag counts, so
    # not even the fast path, which a wake word would otherwise let through, goes ahead.
    bench = Bench.build()
    contradictory = replace(clean_claims(), well_formed=False)
    work = routine("goodnight") if tool is EntryPoint.RUN_ROUTINE else kitchen_light(bench)
    proposal = propose(kitchen_node(), work, tool=tool, claims=contradictory)

    assert contradictory.wake_word
    assert not contradictory.tainted
    assert refused(bench.evaluate(proposal)).reason is ReasonCode.TAINTED_SESSION


def test_taint_is_checked_after_scope_and_the_never_list() -> None:
    # A tainted session learns nothing new either: the earlier refusals keep their reasons.
    bench = Bench.build()
    client = kitchen_node()
    lock = propose(client, bench.act(K.TURN_ON, Elm.front_door), session_tainted=True)
    stranger = propose(client, bench.act(K.TURN_ON, "light.bedroom_lamp"), session_tainted=True)

    assert refused(bench.evaluate(lock)).reason is ReasonCode.NEVER_TIER
    assert refused(bench.evaluate(stranger)).reason is ReasonCode.OUT_OF_SCOPE


@pytest.mark.parametrize("claims", [unattended(), unattended(media_playing=True, wake_word=True)])
def test_a_key_alone_action_asks_a_soft_yes_without_a_wake_word_or_over_media(
    claims: TurnClaims,
) -> None:
    bench = Bench.build()
    proposal = propose(kitchen_node(), kitchen_light(bench), claims=claims)

    decision = asked(bench.evaluate(proposal))

    assert (decision.kind, decision.tier) == (ConfirmationKind.SOFT, Tier.KEY_ALONE)
    assert decision.entity_ids == (Elm.kitchen_ceiling,)
    assert decision.prompt == "Shall I go ahead?"


def test_an_attended_turn_in_a_quiet_room_is_asked_nothing() -> None:
    bench = Bench.build()

    decision = approved(bench.evaluate(propose(kitchen_node(), kitchen_light(bench))))

    assert decision.action.proof is None


def test_the_owner_can_switch_each_soft_trigger_off() -> None:
    quiet = replace(elm_policy(), soft_confirm=SoftConfirmPolicy(False, False))
    only_media = replace(elm_policy(), soft_confirm=SoftConfirmPolicy(False, True))
    only_wake_word = replace(elm_policy(), soft_confirm=SoftConfirmPolicy(True, False))
    noisy = unattended(media_playing=True)
    attended_over_media = unattended(media_playing=True, wake_word=True)

    for document, claims, asks in (
        (quiet, noisy, False),
        (only_media, unattended(), False),
        (only_media, noisy, True),
        (only_wake_word, unattended(), True),
        (only_wake_word, attended_over_media, False),
    ):
        bench = Bench.build(document)
        decision = bench.evaluate(propose(kitchen_node(), kitchen_light(bench), claims=claims))
        assert isinstance(decision, NeedsConfirmation) is asks
        assert isinstance(decision, Approved) is not asks


def test_a_witness_action_is_never_asked_a_soft_yes() -> None:
    bench = Bench.build()
    proposal = propose(
        kitchen_node(), bench.act(K.TURN_ON, Elm.lounge_lamp), claims=unattended(media_playing=True)
    )

    assert asked(bench.evaluate(proposal)).kind is ConfirmationKind.WITNESS


def test_a_refusal_is_never_softened_into_a_question() -> None:
    bench = Bench.build()
    proposal = propose(kitchen_node(), bench.act(K.TURN_ON, Elm.front_door), claims=unattended())

    assert refused(bench.evaluate(proposal)).reason is ReasonCode.NEVER_TIER
