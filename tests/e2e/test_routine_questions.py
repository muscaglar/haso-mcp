"""A routine that asks first, through the REAL server: its own question, before EVERY run.

policy.yaml's `ask` (docs/CONTRACTS.md section 8) is a question the server asks before a routine
runs, after a wake word and with nothing playing too, through `run_routine` and through a
sentence that names the routine. On a key-alone routine it is the soft round of section 5 in the
owner's words: a yes runs it once, a no or silence runs nothing. On Elm Cottage's own restart
routine, which needs the button, the question is said before the press prompt, and only the
press runs it.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import AuditKind, DecisionOutcome, EntryPoint, PolicyDocument, Tier
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    RESTART_QUESTION,
    Elm,
    elm_policy,
)
from tests.e2e.harness import (
    LONG_POLL_S,
    OPERATOR,
    Answer,
    Cottage,
    open_cottage,
    restarted,
    turn,
)
from tests.e2e.test_spoken_routines import ran, said, scripts_run

RESTART = "restart_home_assistant"
RESTARTING = "Restarting Home Assistant."
PRESS = "Press the confirm button to run restart home assistant."
ASKED = ("needs_confirmation", "soft_confirmation_required")
LOUNGE_TURN = turn("lounge-s1")
"""After a wake word, with nothing playing: a turn no other rule asks about."""


def on_the_key_alone(question: str = RESTART_QUESTION) -> PolicyDocument:
    """Elm Cottage's policy.yaml with its restart routine marked `key_alone: true`, asking this."""
    policy = elm_policy()
    routines = tuple(
        replace(each, key_alone=True, ask=question) if each.routine_id == RESTART else each
        for each in policy.routines
    )
    return replace(policy, routines=routines)


def run(key: str = "turn-1", **more: Any) -> dict[str, Any]:
    """The arguments of one `run_routine` call for the restart routine."""
    return {"routine": RESTART, "idempotency_key": key, **more}


async def answer(
    cottage: Cottage, tool: str, arguments: dict[str, Any], asked: Answer, *, yes: bool = True
) -> Answer:
    """Retry the call that `asked`, from the lounge node, with a yes or a no."""
    return await cottage.call(
        LOUNGE_NODE_KEY, tool, arguments, claims=LOUNGE_TURN, state=asked.state, confirm=yes
    )


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [("run_routine", run()), ("handle_utterance", said("Restart Home Assistant."))],
    ids=["run_routine", "a sentence that names it"],
)
async def test_after_a_wake_word_it_asks_its_own_question_and_a_yes_runs_it_once(
    tool: str, arguments: dict[str, Any]
) -> None:
    async with open_cottage(policy=on_the_key_alone()) as cottage:
        asked = await cottage.call(LOUNGE_NODE_KEY, tool, arguments, claims=LOUNGE_TURN)
        nothing_yet = cottage.link.service_calls
        yes = await answer(cottage, tool, arguments, asked)
        spent = await answer(cottage, tool, arguments, asked)

        assert asked.outcome == ASKED
        assert asked.envelope["say"] == RESTART_QUESTION, "its own words, not 'Shall I go ahead?'"
        assert asked.envelope["detail"] == {"kind": "soft", "expires_in_s": 45}
        form = asked.result["inputRequests"]["confirm"]["params"]
        assert form["message"] == RESTART_QUESTION
        assert nothing_yet == ()
        assert yes.envelope == ran(RESTART, RESTARTING)
        assert spent.outcome == ("refused", "challenge_unknown"), "a yes is spent once"
        assert scripts_run(cottage) == [Elm.restart_home_assistant], "once"
        (executed,) = cottage.records(AuditKind.EXECUTION)
        assert (executed.tool, executed.tier) == (EntryPoint.RUN_ROUTINE, Tier.KEY_ALONE)
        assert executed.challenge_id is not None, "it ran on the yes"


async def test_a_no_or_no_answer_in_time_runs_nothing() -> None:
    async with open_cottage(policy=on_the_key_alone()) as cottage:
        asked = await cottage.call(LOUNGE_NODE_KEY, "run_routine", run(), claims=LOUNGE_TURN)
        no = await answer(cottage, "run_routine", run(), asked, yes=False)
        later = run("turn-2")
        asked_again = await cottage.call(LOUNGE_NODE_KEY, "run_routine", later, claims=LOUNGE_TURN)
        await cottage.clock.advance(46.0)  # a person has 45 seconds
        too_late = await answer(cottage, "run_routine", later, asked_again)

        assert asked.outcome == asked_again.outcome == ASKED
        assert no.outcome == ("refused", "confirmation_declined")
        assert too_late.outcome == ("refused", "challenge_expired")
        assert scripts_run(cottage) == []


@pytest.mark.parametrize(
    "claims",
    [
        turn("lounge-s1", wake_word=False),
        turn("lounge-s1", media_playing=True),
        turn("lounge-s1", wake_word=False, media_playing=True),
    ],
    ids=["no wake word", "over media", "no wake word, over media"],
)
async def test_when_the_turn_is_asked_about_anyway_it_is_one_question_the_routines_own(
    claims: dict[str, Any],
) -> None:
    async with open_cottage(policy=on_the_key_alone()) as cottage:
        asked = await cottage.call(LOUNGE_NODE_KEY, "run_routine", run(), claims=claims)
        yes = await cottage.call(
            LOUNGE_NODE_KEY, "run_routine", run(), claims=claims, state=asked.state, confirm=True
        )

        assert (asked.outcome, asked.envelope["say"]) == (ASKED, RESTART_QUESTION)
        assert yes.envelope == ran(RESTART, RESTARTING), "one yes was enough"
        decided = [record.outcome for record in cottage.records(AuditKind.DECISION)]
        assert decided == [DecisionOutcome.NEEDS_CONFIRMATION, DecisionOutcome.APPROVED]
        assert scripts_run(cottage) == [Elm.restart_home_assistant]


async def test_a_dry_run_says_a_yes_would_be_needed_and_neither_asks_nor_runs() -> None:
    async with open_cottage(policy=on_the_key_alone()) as cottage:
        would = await cottage.call(
            LOUNGE_NODE_KEY, "run_routine", run(dry_run=True), claims=LOUNGE_TURN
        )

        assert would.envelope == {
            "contract": 1,
            "status": "ok",
            "detail": {
                "dry_run": True,
                "routine": RESTART,
                "services": ["script.turn_on"],
                "would_need": "soft",
            },
        }
        assert would.state is None
        assert cottage.records(AuditKind.CHALLENGE) == []
        assert scripts_run(cottage) == []


async def test_an_operator_is_told_a_sentence_that_names_it_needs_a_yes_after_a_wake_word() -> None:
    async with open_cottage(policy=on_the_key_alone()) as cottage:
        explained = await cottage.call(
            LAPTOP_KEY,
            "policy_explain",
            {"client": "lounge-node", "utterance": "restart home assistant"},
            mount=OPERATOR,
        )

    assert explained.outcome == ("ok", None)
    assert explained.detail["routine"] == RESTART
    assert (explained.detail["outcome"], explained.detail["confirmation"]) == (
        "needs_confirmation",
        "soft",
    )
    assert explained.detail["reason"] == "soft_confirmation_required"


async def test_elm_cottages_restart_says_its_question_then_waits_for_the_button(
    cottage: Cottage,
) -> None:
    restart = said("restart home assistant")

    asked = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", restart)
    yes = cottage.call(
        KITCHEN_NODE_KEY, "handle_utterance", restart, state=asked.state, confirm=True
    )
    yes_alone = await cottage.finish(cottage.begin(yes), after_s=LONG_POLL_S)  # held for the press
    nothing_yet = scripts_run(cottage)
    pressed = await cottage.retry_while_pressing(
        KITCHEN_NODE_KEY, restart, yes_alone.state, Elm.kitchen_button, tool="handle_utterance"
    )
    no_button = await cottage.call(LOUNGE_NODE_KEY, "handle_utterance", restart, claims=LOUNGE_TURN)

    assert asked.outcome == ("needs_confirmation", "witness_required")
    assert asked.envelope["say"] == f"{RESTART_QUESTION} {PRESS}"
    assert "inputRequests" not in asked.result, "nothing a yes could answer"
    assert yes_alone.outcome == asked.outcome, "a yes never stands in for the press"
    assert yes_alone.envelope["say"] == asked.envelope["say"]
    assert nothing_yet == []
    assert pressed.envelope == ran(RESTART, RESTARTING)
    assert scripts_run(cottage) == [Elm.restart_home_assistant]
    (executed,) = cottage.records(AuditKind.EXECUTION)
    assert (executed.tier, executed.evidence_entity) == (Tier.WITNESS, Elm.kitchen_button)
    assert no_button.outcome == ("refused", "witness_unavailable")


async def test_a_question_reworded_and_restarted_leaves_the_old_round_opening_nothing() -> None:
    # Why `ask` is no part of the policy hash: policy.yaml is read at start-up, and the restart
    # that a new question needs takes every pending round with it (docs/MAINTAINING.md).
    reworded = "Restart it now? Everything goes quiet for a minute."
    async with open_cottage(policy=on_the_key_alone()) as before:
        asked = await before.call(LOUNGE_NODE_KEY, "run_routine", run(), claims=LOUNGE_TURN)

    async with restarted(before, policy=on_the_key_alone(reworded)) as cottage:
        stale = await answer(cottage, "run_routine", run(), asked)
        fresh = await cottage.call(
            LOUNGE_NODE_KEY, "run_routine", run("turn-2"), claims=LOUNGE_TURN
        )

        assert asked.envelope["say"] == RESTART_QUESTION
        assert stale.error_code == -32602, "a state sealed before the restart opens nothing"
        assert scripts_run(cottage) == []
        assert (fresh.outcome, fresh.envelope["say"]) == (ASKED, reworded)
