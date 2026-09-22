"""Taint, the soft yes and the proof of a witness: a claim only raises, and a proof is bound."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from haso_house.domain import (
    EVIDENCE_CLOCK_TOLERANCE_S,
    MAX_CHALLENGE_TTL_S,
    WITNESS_LABEL,
    ActionKind,
    Approved,
    ConfirmationKind,
    ConfirmationProof,
    EntryPoint,
    EventOrigin,
    Evidence,
    LabelId,
    NeedsConfirmation,
    ProposedAction,
    ProposedWork,
    ReasonCode,
    SoftConfirmation,
    SoftConfirmPolicy,
    Tier,
    TurnClaims,
)
from haso_house.testing import (
    ELM_EPOCH,
    LOUNGE_BUTTON,
    Elm,
    clean_claims,
    elm_policy,
    kitchen_node,
    make_entity,
)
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

# ------------------------------------------------------------------------------------------------
# What a client says about its turn can only RAISE: taint refuses, no wake word asks a soft yes.
# ------------------------------------------------------------------------------------------------

K = ActionKind
TAINTED_CLAIM = replace(clean_claims(), tainted=True)


def kitchen_light(bench: Bench) -> ProposedWork:
    return bench.act(K.TURN_ON, Elm.kitchen_ceiling)


@pytest.mark.parametrize("tool", [EntryPoint.ACT, EntryPoint.RUN_ROUTINE])
def test_a_session_the_server_holds_as_tainted_is_refused_whatever_its_clean_claim_says(
    tool: EntryPoint,
) -> None:
    # `propose` sends the claims of a CLEAN turn: a claim can raise what the server holds, never
    # lower it.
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


def test_the_fast_path_is_refused_for_taint_only_when_the_turn_had_no_wake_word() -> None:
    bench = Bench.build()
    fast = EntryPoint.HANDLE_UTTERANCE
    work = kitchen_light(bench)
    after_wake_word = propose(kitchen_node(), work, tool=fast, session_tainted=True)
    follow_up = propose(kitchen_node(), work, tool=fast, claims=unattended(), session_tainted=True)

    assert approved(bench.evaluate(after_wake_word)).action.tool is fast
    assert refused(bench.evaluate(follow_up)).reason is ReasonCode.TAINTED_SESSION


CONTRADICTORY = replace(clean_claims(), well_formed=False)
"""It says "clean, after a wake word", and the server could not use it: neither flag counts."""


@pytest.mark.parametrize(
    "tool", [EntryPoint.ACT, EntryPoint.RUN_ROUTINE, EntryPoint.HANDLE_UTTERANCE]
)
@pytest.mark.parametrize("claims", [TurnClaims.untrusted(), CONTRADICTORY], ids=["missing", "own"])
def test_a_missing_or_unusable_claim_is_tainted_with_no_wake_word_whatever_its_flags_say(
    claims: TurnClaims, tool: EntryPoint
) -> None:
    # Not even the fast path, which a wake word would otherwise let through, goes ahead.
    bench = Bench.build()
    work = routine("goodnight") if tool is EntryPoint.RUN_ROUTINE else kitchen_light(bench)
    proposal = propose(kitchen_node(), work, tool=tool, claims=claims)

    assert (CONTRADICTORY.wake_word, CONTRADICTORY.tainted) == (True, False)
    assert refused(bench.evaluate(proposal)).reason is ReasonCode.TAINTED_SESSION


def test_taint_is_checked_after_scope_and_the_never_list() -> None:
    # A tainted session learns nothing new either: the earlier refusals keep their reasons.
    bench = Bench.build()
    client = kitchen_node()
    lock = propose(client, bench.act(K.TURN_ON, Elm.front_door), session_tainted=True)
    stranger = propose(client, bench.act(K.TURN_ON, "light.bedroom_lamp"), session_tainted=True)

    assert refused(bench.evaluate(lock)).reason is ReasonCode.NEVER_TIER
    assert refused(bench.evaluate(stranger)).reason is ReasonCode.OUT_OF_SCOPE


FAST = EntryPoint.HANDLE_UTTERANCE
OVER_MEDIA = unattended(media_playing=True, wake_word=True)


@pytest.mark.parametrize(
    ("tool", "claims", "asks"),
    [
        pytest.param(EntryPoint.ACT, unattended(), True, id="no wake word"),
        pytest.param(EntryPoint.ACT, OVER_MEDIA, True, id="over media"),
        pytest.param(FAST, OVER_MEDIA, True, id="the fast path, over media"),
        pytest.param(EntryPoint.ACT, clean_claims(), False, id="attended, in a quiet room"),
    ],
)
def test_a_key_alone_action_asks_a_soft_yes_without_a_wake_word_or_over_media(
    tool: EntryPoint, claims: TurnClaims, asks: bool
) -> None:
    bench = Bench.build()
    proposal = propose(kitchen_node(), kitchen_light(bench), tool=tool, claims=claims)

    decision = bench.evaluate(proposal)

    if not asks:
        assert approved(decision).action.proof is None
        return
    question = asked(decision)
    assert (question.kind, question.tier) == (ConfirmationKind.SOFT, Tier.KEY_ALONE)
    assert question.entity_ids == (Elm.kitchen_ceiling,)
    assert question.prompt == "Shall I go ahead?"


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


# ------------------------------------------------------------------------------------------------
# PROOF IS BOUND: what unlocks a confirmed action, and what is refused as `challenge_mismatch`.
#
# The engine is the second of three layers that check evidence (after the challenge ledger, before
# `ApprovedAction`), and the only one that checks the PIN. Each test goes red when its condition is
# removed from the engine: a wrong approval either comes back, or the approval itself raises.
# ------------------------------------------------------------------------------------------------

LIFETIME = timedelta(seconds=MAX_CHALLENGE_TTL_S)
TICK = timedelta(microseconds=1)
AHEAD = timedelta(seconds=EVIDENCE_CLOCK_TOLERANCE_S)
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
        # The bound is the ledger's and `ApprovedAction`'s, to the microsecond: were the engine
        # any more lenient, the approval would refuse to be minted and `evaluate` would raise.
        pytest.param(
            button_press(observed_at=ELM_EPOCH + AHEAD + TICK), id="too far ahead of the clock"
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


def test_a_house_clock_that_runs_a_second_ahead_still_confirms() -> None:
    # The ledger accepts a press dated up to a second ahead. If the engine did not, the ledger
    # would consume the challenge and the person's press would do nothing.
    bench = Bench.build()
    proposal = propose(kitchen_node(), bench.act(K.TURN_ON, Elm.lounge_lamp))
    press = button_press(observed_at=ELM_EPOCH + AHEAD)

    assert approved(bench.evaluate(proposal, press)).action.proof == press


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


# ------------------------------------------------------------------------------------------------
# TWO ROUNDS, as a node really plays them: the question, the press or the yes, then the retry.
#
# The engine remembers nothing between the rounds: it judges the retry on the claims the RETRY
# carries. docs/CONTRACTS.md has the client send "its turn claims again". These pin what a person
# gets when it does, and that a retry which says anything else never runs what nobody confirmed:
# before it runs anything the use case compares `entity_ids` and `policy_hash` of the two rounds,
# and answers `policy_changed` when they differ.
# ------------------------------------------------------------------------------------------------

SAID_23 = "set the lounge to twenty three"
SAID_55 = "volume to fifty five"


def warmer(bench: Bench, transcript: str) -> ProposedAction:
    """The kitchen node asks for 23 degrees in the lounge: another room, so a WITNESS."""
    work = bench.act(K.SET_TEMPERATURE, Elm.lounge_thermostat, value=23.0)
    return propose(kitchen_node(), work, claims=clean_claims(transcript=transcript))


def louder(bench: Bench, transcript: str) -> ProposedAction:
    """A follow-up turn with no wake word asks for volume 55 in the kitchen: a SOFT yes."""
    work = bench.act(K.SET_VOLUME, Elm.kitchen_speaker, value=55.0)
    return propose(kitchen_node(), work, claims=replace(unattended(), transcript=transcript))


@pytest.mark.parametrize(
    ("ask", "said", "proof", "retry_says", "sent"),
    [
        pytest.param(warmer, SAID_23, button_press(), SAID_23, {"temperature": 23.0}, id="press"),
        pytest.param(warmer, SAID_23, button_press(), "", {"temperature": 21.0}, id="press-empty"),
        pytest.param(warmer, SAID_23, button_press(), "yes", {"temperature": 21.0}, id="press-yes"),
        pytest.param(louder, SAID_55, soft_yes(), SAID_55, {"volume_level": 0.55}, id="yes"),
        pytest.param(louder, SAID_55, soft_yes(), "yes", {"volume_level": 0.4}, id="yes-yes"),
    ],
)
def test_a_stated_number_is_confirmed_as_asked_only_by_a_retry_that_repeats_the_turn(
    ask: Callable[[Bench, str], ProposedAction],
    said: str,
    proof: ConfirmationProof,
    retry_says: str,
    sent: dict[str, float],
) -> None:
    bench = Bench.build()

    first = asked(bench.evaluate(ask(bench, said)))
    second = approved(bench.evaluate(ask(bench, retry_says), proof))

    repeated = retry_says == said
    assert dict(second.action.calls[0].data) == sent
    assert (second.adjustment is None) is repeated
    # A press or a yes never approves another number than the one the question was about.
    bound = (first.entity_ids, first.policy_hash)
    assert ((second.action.entity_ids, second.action.policy_hash) == bound) is repeated


@pytest.mark.parametrize(
    ("retry_claims", "answer"),
    [
        pytest.param(clean_claims(), None, id="the turn's claims again"),
        pytest.param(clean_claims(media_playing=True), None, id="media started meanwhile"),
        pytest.param(unattended(), ReasonCode.TAINTED_SESSION, id="no wake word on the retry"),
        pytest.param(TAINTED_CLAIM, None, id="the retry says tainted, as the server knew"),
        pytest.param(TurnClaims.untrusted(), ReasonCode.TAINTED_SESSION, id="no claims at all"),
    ],
)
def test_a_witnessed_fast_path_request_in_a_tainted_session_depends_on_the_retrys_wake_word(
    retry_claims: TurnClaims, answer: ReasonCode | None
) -> None:
    # "Open the lounge blind", after a wake word, in a session that has read untrusted text. The
    # wake word that exempts the fast path from taint is read from EACH round's claims.
    bench = Bench.build()
    work = bench.act(K.OPEN, Elm.lounge_blind)

    def round_with(claims: TurnClaims) -> ProposedAction:
        return propose(kitchen_node(), work, tool=FAST, claims=claims, session_tainted=True)

    first = asked(bench.evaluate(round_with(clean_claims())))
    second = bench.evaluate(round_with(retry_claims), button_press())

    assert (first.kind, first.prompt) == (
        ConfirmationKind.WITNESS,
        "Press the confirm button to open 1 thing in the Lounge.",
    )
    if answer is None:
        action = approved(second).action
        assert (action.tool, action.tier, action.proof) == (FAST, Tier.WITNESS, button_press())
        assert (action.entity_ids, action.policy_hash) == (first.entity_ids, first.policy_hash)
    else:
        assert (refused(second).reason, refused(second).tier) == (answer, Tier.WITNESS)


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
