"""A routine that is asked to run for a length of time: refused in words, or bound to its minutes.

docs/CONTRACTS.md section 3.1 (`for_minutes`) and section 8 (`routines[].length`). The order is
the promise: what may not run at all is answered as ever, whatever length came with it; then the
length, before any question is asked; then the taint and the confirmation, as for every run.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    AuditedTargets,
    Client,
    ClientConfirm,
    ConfirmationKind,
    DecisionOutcome,
    PolicyDocument,
    ReasonCode,
    RoutineId,
    RoutineLength,
    RoutineRun,
    Tier,
)
from haso_house.testing import (
    RESTART_QUESTION,
    Elm,
    elm_policy,
    kitchen_node,
    lounge_node,
    make_entity,
)
from tests.policy_engine.bench import (
    Bench,
    approved,
    asked,
    button_press,
    propose,
    refused,
    soft_yes,
    unattended,
)

FOUNTAIN = RoutineId("fountain_off")
RESTART = RoutineId("restart_home_assistant")
_R = ReasonCode
LIMITS = "I can do that for between fifteen minutes and a day."
NONE = "I can't do that for a length of time."


def off_for(minutes: int | None, routine: RoutineId = FOUNTAIN) -> RoutineRun:
    return RoutineRun(routine, minutes)


def changed(**fields: object) -> PolicyDocument:
    """Elm Cottage's policy with `fields` of its fountain routine replaced."""
    policy = elm_policy()
    routines = tuple(
        replace(each, **fields) if each.routine_id == FOUNTAIN else each  # type: ignore[arg-type]
        for each in policy.routines
    )
    return replace(policy, routines=routines)


@pytest.mark.parametrize("minutes", [15, 360, 1440])
def test_within_its_limits_the_script_is_handed_the_minutes_and_nothing_else(minutes: int) -> None:
    decision = approved(Bench.build().evaluate(propose(lounge_node(), off_for(minutes))))

    (call,) = decision.action.calls
    assert (call.entity_ids, dict(call.data)) == ((Elm.fountain_off,), {"minutes": minutes})
    assert decision.action.tier is Tier.KEY_ALONE


def test_with_no_length_the_script_is_handed_nothing_and_the_hash_is_what_it_was() -> None:
    bench = Bench.build()
    plain = Bench.build(changed(length=None))

    decision = approved(bench.evaluate(propose(lounge_node(), off_for(None))))
    before = approved(plain.evaluate(propose(lounge_node(), off_for(None))))

    assert dict(decision.action.calls[0].data) == {}
    assert decision.action.policy_hash == before.action.policy_hash


@pytest.mark.parametrize("minutes", [1, 14, 1441, 20160])
def test_outside_its_limits_it_is_refused_with_the_limits_said(minutes: int) -> None:
    decision = refused(Bench.build().evaluate(propose(lounge_node(), off_for(minutes))))

    assert (decision.reason, decision.say) == (_R.LENGTH_NOT_ALLOWED, LIMITS)


def test_with_one_length_only_the_words_say_which() -> None:
    bench = Bench.build(changed(length=RoutineLength(60, 60, "Off.")))

    assert refused(bench.evaluate(propose(lounge_node(), off_for(61)))).say == (
        "I can do that for an hour only."
    )
    approved(bench.evaluate(propose(lounge_node(), off_for(60))))


def test_a_routine_that_takes_no_length_is_not_run_without_the_one_that_was_asked_for() -> None:
    decision = refused(
        Bench.build().evaluate(propose(lounge_node(), off_for(60, RoutineId("goodnight"))))
    )

    assert (decision.reason, decision.say) == (_R.LENGTH_NOT_ALLOWED, NONE)


@pytest.mark.parametrize("minutes", [None, 5, 360], ids=["no length", "too short", "allowed"])
@pytest.mark.parametrize(
    ("client", "reason"),
    [
        (lounge_node(), _R.UNKNOWN_ROUTINE),
        (replace(lounge_node(), routines=frozenset({RoutineId("goodnight")})), _R.OUT_OF_SCOPE),
    ],
    ids=["a routine nobody declared", "one its own list leaves out"],
)
def test_a_length_never_tells_that_a_routine_exists(
    client: Client, reason: ReasonCode, minutes: int | None
) -> None:
    named = RoutineId("pump_off") if reason is _R.UNKNOWN_ROUTINE else FOUNTAIN

    decision = refused(Bench.build().evaluate(propose(client, off_for(minutes, named))))

    assert (decision.reason, decision.say) == (reason, None)


def test_a_script_nobody_may_run_is_refused_as_ever_before_its_length_is_looked_at() -> None:
    gone = Bench.build(without=[Elm.fountain_off])

    decision = refused(gone.evaluate(propose(lounge_node(), off_for(5))))

    assert decision.reason is _R.UNKNOWN_ROUTINE


@pytest.mark.parametrize("minutes", [None, 5, 360], ids=["no length", "too short", "allowed"])
def test_what_never_runs_says_so_whatever_the_length(minutes: int | None) -> None:
    script = "script.fountain_off"
    pinned = make_entity(
        script, platform="script", unique_id="elm-fountain-off", labels=["critical_power"]
    )
    never = Bench.build(extra=[pinned])
    unaudited = Bench.build(audited=AuditedTargets(frozenset(), frozenset()))
    proposal = propose(lounge_node(), off_for(minutes))

    assert refused(never.evaluate(proposal)).reason is _R.NEVER_TIER
    assert refused(unaudited.evaluate(proposal)).reason is _R.UNKNOWN_ROUTINE


def test_a_length_that_is_not_allowed_is_refused_before_the_taint_and_before_any_question() -> None:
    asks = Bench.build(changed(key_alone=False, ask="Really?"))
    no_button, tainted = lounge_node(), propose(lounge_node(), off_for(5), session_tainted=True)

    first = refused(asks.evaluate(propose(kitchen_node(), off_for(5))))
    unwitnessed = refused(asks.evaluate(propose(no_button, off_for(5))))
    read_a_page = refused(Bench.build().evaluate(tainted))

    assert {first.reason, unwitnessed.reason, read_a_page.reason} == {_R.LENGTH_NOT_ALLOWED}


def test_an_allowed_length_opens_nothing_for_a_tainted_session() -> None:
    proposal = propose(lounge_node(), off_for(360), session_tainted=True)

    assert refused(Bench.build().evaluate(proposal)).reason is _R.TAINTED_SESSION


def test_a_yes_is_bound_to_the_minutes_it_was_asked_about() -> None:
    bench = Bench.build()

    def asked_for(minutes: int | None) -> str:
        proposal = propose(lounge_node(), off_for(minutes), claims=unattended())
        question = asked(bench.evaluate(proposal))
        assert approved(bench.evaluate(proposal, soft_yes())).action.policy_hash == (
            question.policy_hash
        )
        return question.policy_hash

    assert len({asked_for(360), asked_for(720), asked_for(None)}) == 3


@pytest.mark.parametrize(
    ("client", "document", "question"),
    [
        (lounge_node(), changed(), "That's for six hours. Shall I go ahead?"),
        (
            replace(lounge_node(), confirm=ClientConfirm.ROUTINES),
            changed(),
            "Shall I run fountain off for six hours?",
        ),
        (
            lounge_node(),
            changed(ask="Turn off the water"),
            "Turn off the water. It would be for six hours.",
        ),
        (
            replace(lounge_node(), confirm=ClientConfirm.ROUTINES),
            changed(ask="Turn off the water?"),
            "Turn off the water? It would be for six hours.",
        ),
    ],
    ids=["any speaker", "one asked first", "its own question", "its own question, asked first"],
)
def test_every_question_says_the_length_the_yes_is_for(
    client: Client, document: PolicyDocument, question: str
) -> None:
    bench = Bench.build(document)
    proposal = propose(client, off_for(360), claims=unattended())

    decision = asked(bench.evaluate(proposal))

    assert (decision.kind, decision.prompt) == (ConfirmationKind.SOFT, question)


def test_the_press_prompt_says_the_length_too() -> None:
    press = "Press the confirm button to run fountain off for an hour and a half."
    proposal = propose(kitchen_node(), off_for(90))
    silent = Bench.build(changed(key_alone=False))
    asking = Bench.build(changed(key_alone=False, ask="Turn off the water?"))

    assert asked(silent.evaluate(proposal)).prompt == press
    assert asked(asking.evaluate(proposal)).prompt == f"Turn off the water? {press}"
    approved(silent.evaluate(proposal, button_press()))


def test_a_question_with_no_length_is_word_for_word_what_it_was() -> None:
    bench = Bench.build()
    unattended_run = propose(lounge_node(), off_for(None), claims=unattended())

    assert asked(bench.evaluate(unattended_run)).prompt == "Shall I go ahead?"
    assert asked(bench.evaluate(propose(kitchen_node(), off_for(None, RESTART)))).prompt == (
        f"{RESTART_QUESTION} Press the confirm button to run restart home assistant."
    )


def test_an_explanation_says_the_true_reason_of_a_length_that_is_not_allowed() -> None:
    bench = Bench.build()

    explained = bench.engine.explain(propose(lounge_node(), off_for(5)), bench.snapshot)

    assert (explained.outcome, explained.reason) == (
        DecisionOutcome.REFUSED,
        _R.LENGTH_NOT_ALLOWED,
    )
