"""A routine said to a node, through the REAL server: the sentence is that routine's `run_routine`.

"Good night" no longer waits for the node's language model to call `run_routine`: the fast path
runs it at once. Everything a routine owes it still owes, because it IS that call: the engine
decides it as `run_routine`, the one tool that turns a script on; a witness routine waits for the
button; a session that read untrusted words is refused; the trail and the metrics say so.
"""

from __future__ import annotations

from typing import Any

import pytest

from haso_house.domain import (
    AuditKind,
    ClientKind,
    EntityId,
    EntryPoint,
    EnvelopeStatus,
    HouseService,
    RecogniseSentence,
    Recognition,
    RecognitionSource,
    Tier,
)
from haso_house.ports import FastPathOutcome, LogEvent, MetricName
from haso_house.testing import KITCHEN_NODE_KEY, LAPTOP_KEY, LOUNGE_NODE_KEY, Elm, FakeHouse
from tests.e2e.harness import OPERATOR, Cottage, open_cottage, turn

WELCOME = EntityId("script.welcome_home")
LIGHT_SENTENCE = "turn on the kitchen light"


def said(text: str, key: str = "turn-1", **more: Any) -> dict[str, Any]:
    """The arguments of one `handle_utterance` call."""
    return {"text": text, "idempotency_key": key, **more}


def ran(routine: str, say: str, *, replayed: bool = False) -> dict[str, Any]:
    """The WHOLE envelope of a routine that ran: the routine's own sentence, and its id."""
    detail = {"routine": routine, "replayed": replayed}
    return {"contract": 1, "status": "ok", "say": say, "detail": detail}


def scripts_run(cottage: Cottage) -> list[EntityId]:
    """The scripts the house was asked to turn on, in order."""
    turned_on = HouseService.SCRIPT_TURN_ON
    calls = [call for call in cottage.link.service_calls if call.service is turned_on]
    return [entity_id for call in calls for entity_id in call.entity_ids]


def sentences_asked(cottage: Cottage) -> int:
    """How often Home Assistant's recogniser was asked what a sentence would do."""
    return sum(isinstance(request, RecogniseSentence) for request in cottage.link.asked)


def _teach_the_light(house: FakeHouse) -> None:
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(Elm.kitchen_ceiling,))
    house.script_sentence(LIGHT_SENTENCE, heard)


async def test_good_night_runs_the_routine_at_once_and_the_same_call_again_runs_nothing(
    cottage: Cottage,
) -> None:
    first = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", said("Good night."))
    lost_answer = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", said("Good night."))

    assert first.envelope == ran("goodnight", "Good night.")
    assert lost_answer.envelope == ran("goodnight", "Good night.", replayed=True)
    assert scripts_run(cottage) == [Elm.goodnight]
    assert sentences_asked(cottage) == 0  # no recogniser, and no language model, in between


async def test_the_trail_and_the_metrics_name_run_routine_and_keep_what_was_said(
    cottage: Cottage,
) -> None:
    await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", said("Time for bed!"))

    of_the_call = [record for record in cottage.audit.records if record.request_id is not None]
    assert [record.kind for record in of_the_call] == [
        AuditKind.DECISION,
        AuditKind.EXECUTION,
        AuditKind.TOOL_CALL,
    ]
    assert {record.tool for record in of_the_call} == {EntryPoint.RUN_ROUTINE}
    decided, _, called = of_the_call
    assert (decided.tier, decided.entity_ids) == (Tier.KEY_ALONE, (Elm.goodnight,))
    assert decided.services == ("script.turn_on",)
    assert (called.status, called.text) == (EnvelopeStatus.OK, "Time for bed!")
    voice = ClientKind.VOICE
    counted = {
        tool: cottage.telemetry.total(MetricName.TOOL_CALLS, tool=tool, client_kind=voice)
        for tool in (EntryPoint.RUN_ROUTINE, EntryPoint.HANDLE_UTTERANCE)
    }
    assert counted == {EntryPoint.RUN_ROUTINE: 1, EntryPoint.HANDLE_UTTERANCE: 0}
    (planned,) = cottage.telemetry.events_named(LogEvent.FAST_PATH_PLANNED)
    assert planned.fields["outcome"] is FastPathOutcome.ROUTINE
    assert planned.context["tool"] == "handle_utterance"  # the log keeps what the node called


async def test_a_witness_routine_said_aloud_still_waits_for_the_button(cottage: Cottage) -> None:
    welcome = said("Welcome home!")

    asked = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", welcome)

    assert asked.outcome == ("needs_confirmation", "witness_required")
    assert asked.envelope["say"] == "Press the confirm button to run welcome home."
    assert cottage.link.service_calls == ()

    done = await cottage.retry_while_pressing(
        KITCHEN_NODE_KEY, welcome, asked.state, Elm.kitchen_button, tool="handle_utterance"
    )

    assert done.envelope == ran("welcome_home", "Welcome home.")
    assert scripts_run(cottage) == [WELCOME]
    (executed,) = cottage.records(AuditKind.EXECUTION)
    assert (executed.tool, executed.tier) == (EntryPoint.RUN_ROUTINE, Tier.WITNESS)
    assert executed.evidence_entity == Elm.kitchen_button


async def test_from_a_speaker_with_no_button_a_witness_routine_is_refused_in_words(
    cottage: Cottage,
) -> None:
    refused = await cottage.call(
        LOUNGE_NODE_KEY, "handle_utterance", said("welcome home"), claims=turn("lounge-s1")
    )

    assert refused.outcome == ("refused", "witness_unavailable")
    assert refused.envelope["say"] == (
        "That one always needs a confirm button, and none is set up for this speaker."
    )
    assert cottage.link.service_calls == ()


async def test_without_a_wake_word_a_key_alone_routine_asks_for_a_yes_first(
    cottage: Cottage,
) -> None:
    no_wake_word, bedtime = turn(wake_word=False), said("We\u2019re off to bed.")

    asked = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", bedtime, claims=no_wake_word)

    assert asked.outcome == ("needs_confirmation", "soft_confirmation_required")
    assert cottage.link.service_calls == ()
    yes = await cottage.call(
        KITCHEN_NODE_KEY,
        "handle_utterance",
        bedtime,
        claims=no_wake_word,
        state=asked.state,
        confirm=True,
    )
    assert yes.envelope == ran("goodnight", "Good night.")
    assert scripts_run(cottage) == [Elm.goodnight]


@pytest.mark.parametrize("wake_word", [False, True], ids=["no wake word", "after a wake word"])
async def test_a_tainted_session_is_refused_a_routine_as_run_routine_refuses_it(
    wake_word: bool,
) -> None:
    async with open_cottage(_teach_the_light) as cottage:
        tainted = turn(wake_word=wake_word, tainted=True)
        routine = {"routine": "goodnight", "idempotency_key": "turn-2"}

        spoken = await cottage.call(
            KITCHEN_NODE_KEY, "handle_utterance", said("Good night."), claims=tainted
        )
        called = await cottage.call(KITCHEN_NODE_KEY, "run_routine", routine, claims=tainted)

        assert spoken.outcome == called.outcome == ("refused", "tainted_session")
        assert cottage.link.service_calls == ()
        # A sentence the house PLANS is exempt after a wake word: no model came in between.
        # A script is not: it is only ever turned on as `run_routine`, and is refused so.
        light = await cottage.call(
            KITCHEN_NODE_KEY, "handle_utterance", said(LIGHT_SENTENCE, "turn-3"), claims=tainted
        )
        assert light.outcome == (("ok", None) if wake_word else ("refused", "tainted_session"))
        assert scripts_run(cottage) == []


async def test_a_dry_run_is_answered_as_run_routine_answers_one_and_runs_nothing(
    cottage: Cottage,
) -> None:
    sentence = await cottage.call(
        KITCHEN_NODE_KEY, "handle_utterance", said("good night", dry_run=True)
    )

    # A routine's script is not the caller's to know, in a dry run either; nor is an intent.
    assert sentence.envelope == {
        "contract": 1,
        "status": "ok",
        "detail": {"dry_run": True, "routine": "goodnight", "services": ["script.turn_on"]},
    }
    assert cottage.link.service_calls == ()


async def test_a_sentence_that_holds_more_than_a_name_is_asked_of_home_assistant_as_ever(
    cottage: Cottage,
) -> None:
    missed = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", said("good night to you all"))

    assert missed.envelope == {"contract": 1, "status": "miss", "reason": "not_recognised"}
    assert sentences_asked(cottage) == 1
    assert cottage.link.service_calls == ()


async def test_policy_explain_explains_a_routine_sentence_as_the_run_it_is(
    cottage: Cottage,
) -> None:
    question = {"client": "kitchen-node", "utterance": "time for bed"}

    explained = await cottage.call(LAPTOP_KEY, "policy_explain", question, mount=OPERATOR)

    assert explained.detail == {
        "outcome": "approved",
        "tier": "key_alone",
        "reason": None,
        "confirmation": None,
        "admission": None,
        "services": ["script.turn_on"],
        "verdicts": [
            {"entity_id": "script.goodnight", "tier": "key_alone", "rule": "key_alone_routine"}
        ],
        "policy_serial": 7,
        "routine": "goodnight",
    }
    assert sentences_asked(cottage) == 0
    assert cottage.link.service_calls == ()
