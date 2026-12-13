"""A routine with its own question (`ask`) asks it before EVERY run, and lowers no tier.

docs/CONTRACTS.md section 8 (`routines[].ask`) and section 5 (the soft round of a routine that
asks): a key-alone routine owes a SOFT confirmation in the owner's words, after a wake word and
with nothing playing too; one that needs the button still needs the press, and its round says
the question before the press prompt.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    ConfirmationKind,
    DecisionOutcome,
    HouseService,
    PolicyDocument,
    ReasonCode,
    Tier,
    TurnClaims,
)
from haso_house.testing import RESTART_QUESTION, Elm, elm_policy, kitchen_node, lounge_node
from tests.policy_engine.bench import (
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

RESTART = "restart_home_assistant"
PRESS = "Press the confirm button to run restart home assistant."


def asking(question: str = RESTART_QUESTION, *, key_alone: bool = True) -> PolicyDocument:
    """Elm Cottage's policy, its restart routine on the key alone (or not) and asking `question`."""
    policy = elm_policy()
    routines = tuple(
        replace(each, key_alone=key_alone, ask=question) if each.routine_id == RESTART else each
        for each in policy.routines
    )
    return replace(policy, routines=routines)


def test_a_key_alone_routine_that_asks_asks_after_a_wake_word_with_nothing_playing() -> None:
    bench = Bench.build(asking())

    decision = asked(bench.evaluate(propose(lounge_node(), routine(RESTART))))

    assert (decision.kind, decision.tier) == (ConfirmationKind.SOFT, Tier.KEY_ALONE)
    assert decision.prompt == RESTART_QUESTION, "its own words, in place of 'Shall I go ahead?'"
    assert decision.entity_ids == (Elm.restart_home_assistant,)
    assert decision.services == (HouseService.SCRIPT_TURN_ON,)


def test_a_yes_to_its_question_runs_it_on_the_key_alone() -> None:
    bench = Bench.build(asking())

    decision = approved(bench.evaluate(propose(lounge_node(), routine(RESTART)), soft_yes()))

    (call,) = decision.action.calls
    restart = (HouseService.SCRIPT_TURN_ON, (Elm.restart_home_assistant,))
    assert (call.service, call.entity_ids) == restart
    assert decision.action.tier is Tier.KEY_ALONE, "a question lowers nothing, and raises nothing"


@pytest.mark.parametrize(
    "claims",
    [
        unattended(),
        unattended(wake_word=True, media_playing=True),
        unattended(media_playing=True),
    ],
    ids=["no wake word", "over media", "no wake word, over media"],
)
def test_when_the_turn_would_be_asked_about_anyway_it_is_one_question_the_routines_own(
    claims: TurnClaims,
) -> None:
    bench = Bench.build(asking())

    decision = asked(bench.evaluate(propose(lounge_node(), routine(RESTART), claims=claims)))

    assert (decision.kind, decision.prompt) == (ConfirmationKind.SOFT, RESTART_QUESTION)


def test_a_routine_that_needs_the_button_still_needs_the_press_and_says_its_question_first() -> (
    None
):
    bench = Bench.build()  # Elm Cottage as it is: restart_home_assistant needs a witness
    proposal = propose(kitchen_node(), routine(RESTART))

    first = asked(bench.evaluate(proposal))
    unattended_turn = asked(bench.evaluate(replace(proposal, claims=unattended())))
    yes = refused(bench.evaluate(proposal, soft_yes()))
    pressed = approved(bench.evaluate(proposal, button_press()))
    no_pin = refused(bench.evaluate(propose(lounge_node(), routine(RESTART))))

    assert (first.kind, first.tier) == (ConfirmationKind.WITNESS, Tier.WITNESS)
    assert first.prompt == f"{RESTART_QUESTION} {PRESS}"
    assert unattended_turn == first, "one round, whatever else would have asked"
    assert yes.reason is ReasonCode.CHALLENGE_MISMATCH, "a yes never stands in for the press"
    assert pressed.action.tier is Tier.WITNESS
    assert no_pin.reason is ReasonCode.WITNESS_UNAVAILABLE


@pytest.mark.parametrize(
    ("question", "said_first"),
    [
        ("Restart it now", "Restart it now."),
        ("Restart in 5", "Restart in 5."),
        ("Restart it now? ", "Restart it now?"),
        ("Restart it now\u2026", "Restart it now\u2026"),
        ("\u518d\u8d77\u52d5\uff1f", "\u518d\u8d77\u52d5\uff1f"),
    ],
    ids=["no punctuation", "a digit last", "a space last", "an ellipsis", "a full-width mark"],
)
def test_before_the_press_prompt_the_question_ends_as_a_sentence_and_a_soft_one_is_as_written(
    question: str, said_first: str
) -> None:
    proposal = propose(kitchen_node(), routine(RESTART))

    witness = asked(Bench.build(asking(question, key_alone=False)).evaluate(proposal))
    soft = asked(Bench.build(asking(question)).evaluate(proposal))

    assert witness.prompt == f"{said_first} {PRESS}", "the press prompt is a sentence of its own"
    assert soft.prompt == question, "the soft question is the owner's line, exactly as written"


def test_a_tainted_session_is_refused_before_any_question_is_asked() -> None:
    bench = Bench.build(asking())
    proposal = propose(lounge_node(), routine(RESTART), session_tainted=True)

    assert refused(bench.evaluate(proposal)).reason is ReasonCode.TAINTED_SESSION


def test_only_the_routine_that_asks_asks() -> None:
    bench = Bench.build(asking())

    goodnight = approved(bench.evaluate(propose(lounge_node(), routine("goodnight"))))

    assert goodnight.action.tier is Tier.KEY_ALONE


def test_an_explanation_says_a_key_alone_routine_that_asks_needs_a_yes_after_a_wake_word() -> None:
    bench = Bench.build(asking())

    told = bench.engine.explain(propose(lounge_node(), routine(RESTART)), bench.snapshot)

    assert (told.outcome, told.tier) == (DecisionOutcome.NEEDS_CONFIRMATION, Tier.KEY_ALONE)
    assert (told.confirmation, told.reason) == (
        ConfirmationKind.SOFT,
        ReasonCode.SOFT_CONFIRMATION_REQUIRED,
    )


def test_the_question_is_no_part_of_the_policy_hash_and_the_new_words_are_asked() -> None:
    # policy.yaml is read at start-up: the restart a new question needs drops every challenge
    # that asked the old one (tests/e2e/test_routine_questions.py), so the hash need not hold it.
    proposal = propose(lounge_node(), routine(RESTART))

    before = asked(Bench.build(asking()).evaluate(proposal))
    after = asked(Bench.build(asking("Really restart the house?")).evaluate(proposal))

    assert before.policy_hash == after.policy_hash
    assert (before.prompt, after.prompt) == (RESTART_QUESTION, "Really restart the house?")
