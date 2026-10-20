"""`handle_utterance` of a sentence that names a routine, whole: from the first step, `run_routine`.

No planner is asked. Admission, policy, the confirmation round and the trail are those of
`run_routine`, the one tool that turns a script on, with the sentence's idempotency key and
digest. A client whose key does not open `run_routine` goes on as with any other sentence.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    AuditKind,
    Client,
    ConfirmationKind,
    EntityId,
    EntryPoint,
    EnvelopeStatus,
    FastPathMiss,
    HouseService,
    ReasonCode,
    RecognitionSource,
    RoutineId,
    RoutineRun,
    Scope,
    Tier,
    ToolEnvelope,
)
from haso_house.ports import FastPathOutcome, FastPathRetry, LogEvent, MetricName, SpanName
from haso_house.testing import Elm, kitchen_node
from tests.usecases_actuation.rig import (
    FIRST,
    Rig,
    ctx,
    final,
    pending,
    retry_of,
    tainted_claims,
    utterance,
)

HEARD = ctx(EntryPoint.HANDLE_UTTERANCE)
GOOD_NIGHT = utterance("Good night.")
WELCOME = EntityId("script.welcome_home")


def _approves_the_goodnight_script(rig: Rig) -> None:
    rig.approves(Elm.goodnight, service=HouseService.SCRIPT_TURN_ON, tool=EntryPoint.RUN_ROUTINE)


@pytest.mark.parametrize(
    "said",
    ["Good night.", "goodnight", "Time for bed!", "WE\u2019RE OFF TO BED"],
    ids=["its id, spaced", "its id as written", "a phrase", "another phrase, shouted"],
)
async def test_a_sentence_that_names_a_routine_is_that_routines_run_and_no_plan(said: str) -> None:
    rig = Rig()
    _approves_the_goodnight_script(rig)

    envelope = final(await rig.fast_path.handle_utterance(HEARD, utterance(said), FIRST))

    assert rig.journal == [
        "admit",
        "observe",
        "snapshot",
        "evaluate",
        "audit:decision",
        "execute",
        "conclude",
    ]
    assert rig.planner.asked == []
    asked = rig.policy.evaluations[0]
    assert asked.proposal.tool is EntryPoint.RUN_ROUTINE  # the one tool that turns a script on
    assert asked.proposal.work == RoutineRun(RoutineId("goodnight"))
    # The sentence's own key and digest: a key used for other words is still a conflict.
    assert asked.ref.idempotency_key == utterance(said).idempotency_key
    assert asked.ref.args_digest == utterance(said).digest
    assert (envelope.status, envelope.say) == (EnvelopeStatus.OK, "Good night.")
    assert envelope.detail == {"routine": "goodnight", "replayed": False}
    assert [action.tool for action in rig.runner.executed] == [EntryPoint.RUN_ROUTINE]


async def test_it_is_admitted_and_audited_as_run_routine_with_the_words_on_its_record() -> None:
    rig = Rig()
    _approves_the_goodnight_script(rig)

    await rig.fast_path.handle_utterance(HEARD, GOOD_NIGHT, FIRST)

    ((admitted, charged),) = rig.guard.admitted
    assert (admitted.tool, charged) == (EntryPoint.RUN_ROUTINE, True)
    (concluded,) = rig.guard.concluded
    assert (concluded.ctx.tool, concluded.text) == (EntryPoint.RUN_ROUTINE, "Good night.")
    (decided,) = rig.records(AuditKind.DECISION)
    assert decided.tool is EntryPoint.RUN_ROUTINE
    assert (decided.entity_ids, decided.services) == ((Elm.goodnight,), ("script.turn_on",))


async def test_the_same_call_sent_again_is_answered_from_memory_and_runs_nothing() -> None:
    rig = Rig()
    _approves_the_goodnight_script(rig)

    first = final(await rig.fast_path.handle_utterance(HEARD, GOOD_NIGHT, FIRST))
    rig.journal.clear()
    again = final(await rig.fast_path.handle_utterance(HEARD, GOOD_NIGHT, FIRST))

    assert rig.journal == ["admit", "observe", "conclude"]
    assert again.detail == {**(first.detail or {}), "replayed": True}
    assert len(rig.runner.executed) == 1


@pytest.mark.parametrize(
    "client",
    [
        replace(kitchen_node(), scopes=frozenset({Scope.HOUSE_READ, Scope.NODE_SELF})),
        replace(kitchen_node(), suspended=True),
    ],
    ids=["its key does not open run_routine", "suspended"],
)
async def test_a_client_that_may_not_call_run_routine_meets_the_planner_and_a_silent_miss(
    client: Client,
) -> None:
    # The guard of this rig admits everything, which shows the routing alone: the real one turns
    # such a client away at the door of `handle_utterance` as well, for any sentence alike.
    rig = Rig()
    rig.planner.outcomes.append(FastPathMiss(ReasonCode.NOT_RECOGNISED))
    heard = ctx(EntryPoint.HANDLE_UTTERANCE, client=client)

    envelope = final(await rig.fast_path.handle_utterance(heard, GOOD_NIGHT, FIRST))

    assert envelope == ToolEnvelope.silent(ReasonCode.NOT_RECOGNISED)
    assert rig.planner.asked == [("Good night.", "en-GB", "kitchen-node")]
    assert [admitted.tool for admitted, _ in rig.guard.admitted] == [EntryPoint.HANDLE_UTTERANCE]
    assert rig.policy.evaluations == []
    assert rig.telemetry.events_named(LogEvent.FAST_PATH_PLANNED) == []


async def test_a_sentence_that_holds_more_than_the_name_is_planned_as_ever() -> None:
    rig = Rig()
    rig.planner.outcomes.append(FastPathMiss(ReasonCode.NOT_RECOGNISED))

    envelope = final(
        await rig.fast_path.handle_utterance(HEARD, utterance("good night everyone"), FIRST)
    )

    assert envelope == ToolEnvelope.silent(ReasonCode.NOT_RECOGNISED)
    assert rig.planner.asked == [("good night everyone", "en-GB", "kitchen-node")]


async def test_a_witness_routine_waits_for_a_press_bound_to_run_routine_and_the_sentence() -> None:
    rig = Rig()
    rig.asks(ConfirmationKind.WITNESS, WELCOME)
    said = utterance("Welcome home!")

    challenge = pending(await rig.fast_path.handle_utterance(HEARD, said, FIRST)).challenge

    assert rig.runner.executed == []
    assert challenge.binding.tool is EntryPoint.RUN_ROUTINE
    assert challenge.binding.args_digest == said.digest
    # The retry is the same sentence again: it is named again, and fits the challenge.
    await rig.clock.advance(1)  # evidence only counts when it is observed AFTER the mint
    evidence = rig.press_the_button()
    rig.approves(
        WELCOME,
        service=HouseService.SCRIPT_TURN_ON,
        tool=EntryPoint.RUN_ROUTINE,
        tier=Tier.WITNESS,
        proof=evidence,
    )
    done = final(await rig.fast_path.handle_utterance(HEARD, said, retry_of(challenge)))

    assert (done.status, done.say) == (EnvelopeStatus.OK, "Welcome home.")
    assert rig.planner.asked == []
    assert rig.policy.evaluations[-1].proof == evidence


async def test_taint_is_policys_rule_for_run_routine_and_is_passed_on_as_it_is() -> None:
    # Policy refuses `run_routine` in a tainted session whatever the turn began with: the real
    # engine's own test of that rule is in tests/e2e/test_spoken_routines.py.
    rig = Rig()
    rig.refuses(ReasonCode.TAINTED_SESSION)
    unattended = ctx(EntryPoint.HANDLE_UTTERANCE, claims=tainted_claims(wake_word=False))

    envelope = final(await rig.fast_path.handle_utterance(unattended, GOOD_NIGHT, FIRST))

    proposal = rig.policy.evaluations[0].proposal
    assert (proposal.tool, proposal.session_tainted) == (EntryPoint.RUN_ROUTINE, True)
    assert proposal.claims.wake_word is False
    assert envelope.reason is ReasonCode.TAINTED_SESSION
    assert envelope.say == "Ask me again after the wake word and I'll do it."
    assert rig.runner.executed == []


async def test_a_dry_run_is_answered_as_run_routines_and_runs_nothing() -> None:
    rig = Rig()
    _approves_the_goodnight_script(rig)

    envelope = final(
        await rig.fast_path.handle_utterance(HEARD, replace(GOOD_NIGHT, dry_run=True), FIRST)
    )

    assert rig.runner.executed == []
    assert (envelope.status, envelope.say) == (EnvelopeStatus.OK, None)
    assert envelope.detail == {
        "dry_run": True,
        "routine": "goodnight",
        "services": ["script.turn_on"],
    }
    assert "peek" in rig.journal
    assert "observe" not in rig.journal


async def test_the_fast_path_reports_a_routine_and_never_which_one_nor_the_words() -> None:
    rig = Rig()
    _approves_the_goodnight_script(rig)

    await rig.fast_path.handle_utterance(HEARD, utterance("Time for bed!"), FIRST)

    (line,) = rig.telemetry.events_named(LogEvent.FAST_PATH_PLANNED)
    assert line.fields == {
        "outcome": FastPathOutcome.ROUTINE,
        "source": RecognitionSource.NONE,
        "intent": None,
        "candidates": 0,
        "kept": 0,
        "retry": FastPathRetry.NOT_ASKED,
    }
    assert rig.telemetry.total(MetricName.FAST_PATH, outcome=FastPathOutcome.ROUTINE) == 1
    assert rig.telemetry.spans_named(SpanName.FAST_PATH_PLAN) == []  # nothing was recognised
    said = [str(value) for event in rig.telemetry.events for value in event.fields.values()]
    assert not [value for value in said if "bed" in value or "goodnight" in value]
