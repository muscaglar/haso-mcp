"""A spoken sentence through `handle_utterance`, from the first answer to what the node keeps.

A sentence that worked is answered in SILENCE: the node learns that it was done, and what was
done, from `detail` alone, and writes that into its conversation. So the whole answer is pinned
here, through each confirmation round and for a repeated call, and the house is asked afterwards.
The second half is the sentence a person speaks after the node has read out an announcement.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import EntityId, EntityLimits, KeyAloneScope, Recognition, RecognitionSource
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    Elm,
    FakeHouse,
    client_entry,
    clients_document,
    elm_policy,
    kitchen_node,
    make_entity,
)
from tests.e2e.harness import Answer, Cottage, act, open_cottage, turn

LIGHT_SENTENCE = "switch the big kitchen light on would you"
BLIND_SENTENCE = "open the lounge blind"
WASHING = "The washing machine has finished."


def _teach_the_sentences(house: FakeHouse) -> None:
    def heard(intent: str, entity_id: EntityId) -> Recognition:
        return Recognition(RecognitionSource.BUILTIN, intent, candidates=(entity_id,))

    house.script_sentence(LIGHT_SENTENCE, heard("HassTurnOn", Elm.kitchen_ceiling))
    house.script_sentence(BLIND_SENTENCE, heard("HassOpenCover", Elm.lounge_blind))


def said(text: str, key: str = "turn-1") -> dict[str, Any]:
    return {"text": text, "idempotency_key": key}


def done_in_silence(intent: str, entity_id: EntityId, *, replayed: bool = False) -> dict[str, Any]:
    """The WHOLE envelope of a sentence that worked: no `say`, so `detail` is all a node has."""
    detail = {"intent": intent, "changed": [entity_id], "failed": [], "replayed": replayed}
    return {"contract": 1, "status": "ok", "detail": detail}


async def _state_the_node_is_told(cottage: Cottage, entity_id: EntityId) -> str:
    asked = {"kind": "state", "entity_ids": [entity_id]}
    answer = await cottage.call(KITCHEN_NODE_KEY, "query", asked, claims=turn("kitchen-s9"))
    (row,) = answer.detail["rows"]
    return row["state"]


async def test_a_sentence_is_done_in_silence_and_the_same_call_again_is_a_replay() -> None:
    async with open_cottage(_teach_the_sentences) as cottage:
        first = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", said(LIGHT_SENTENCE))
        lost_answer = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", said(LIGHT_SENTENCE))

        assert first.envelope == done_in_silence("HassTurnOn", Elm.kitchen_ceiling)
        assert lost_answer.envelope == done_in_silence(
            "HassTurnOn", Elm.kitchen_ceiling, replayed=True
        )
        assert len(cottage.link.service_calls) == 1  # the node's retry switched nothing twice
        assert await _state_the_node_is_told(cottage, Elm.kitchen_ceiling) == "on"


EVERY_ROOM = KeyAloneScope(all_areas=True)
IN_NO_ROOM = EntityId("light.garden_string")
NOBODY_HANDLED_IT = (("miss", "not_recognised"), None)


@pytest.mark.parametrize(
    ("key_alone", "most", "besides", "answered"),
    [
        (
            EVERY_ROOM,
            16,
            None,
            (
                ("needs_confirmation", "soft_confirmation_required"),
                "That's 13 things at once. Shall I go ahead?",
            ),
        ),
        (
            EVERY_ROOM,
            12,
            None,
            (
                ("refused", "too_many_targets"),
                "That would change too many things at once. Try one room.",
            ),
        ),
        (
            EVERY_ROOM,
            16,
            Elm.door_release,
            (("refused", "never_tier"), "That's something I never control by voice."),
        ),
        (EVERY_ROOM, 16, IN_NO_ROOM, NOBODY_HANDLED_IT),
        (kitchen_node().key_alone, 16, None, NOBODY_HANDLED_IT),
    ],
    ids=[
        "a key for every room",
        "more than one call may ever touch",
        "one is on the NEVER list",
        "one light stands in no room",
        "a key for the kitchen",
    ],
)
async def test_all_the_lights_is_the_whole_house_and_never_quietly_the_callers_room(
    key_alone: KeyAloneScope,
    most: int,
    besides: EntityId | None,
    answered: tuple[tuple[str, str], str | None],
) -> None:
    # They are more than the first cap, so a key for every room is asked. Where the whole house is
    # out of reach, or one light is on the NEVER list, the person hears so, or the node hands the
    # words to its language model. None of them darkens the kitchen, or all but one light, and
    # says "done".
    everywhere = "turn the lights off everywhere"
    node = replace(kitchen_node(), key_alone=key_alone, witness_pin=None)

    def teach(house: FakeHouse) -> None:
        if besides == IN_NO_ROOM:
            house.add_entity(make_entity(IN_NO_ROOM), "on")
        every = (state.entity_id for state in house.states())
        # The front door's release poses as a light, and is on the NEVER list: a case of its own.
        left_out = {Elm.door_release} - {besides}
        lights = tuple(e for e in every if e.startswith("light.") and e not in left_out)
        heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOff", {"domain": "light"}, lights)
        house.script_sentence(everywhere, heard)

    clients = clients_document(client_entry(node, KITCHEN_NODE_KEY))
    policy = replace(elm_policy(), limits=EntityLimits(witness_max_entities=most))
    async with open_cottage(teach, clients, policy=policy) as cottage:
        answer = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", said(everywhere))

        assert (answer.outcome, answer.envelope.get("say")) == answered
        assert not cottage.link.service_calls


async def _confirm_at_the_button(cottage: Cottage, asked: Answer) -> Answer:
    return await cottage.retry_while_pressing(
        KITCHEN_NODE_KEY,
        said(BLIND_SENTENCE),
        asked.state,
        Elm.kitchen_button,
        tool="handle_utterance",
    )


async def _confirm_with_a_yes(cottage: Cottage, asked: Answer) -> Answer:
    return await cottage.call(
        KITCHEN_NODE_KEY,
        "handle_utterance",
        said(LIGHT_SENTENCE),
        claims=turn(wake_word=False),
        state=asked.state,
        confirm=True,
    )


@pytest.mark.parametrize(
    ("text", "claims", "reason", "intent", "entity_id", "before", "after"),
    [
        # Another room's cover: the person walks to the button while the node holds the call.
        (
            BLIND_SENTENCE,
            turn(),
            "witness_required",
            "HassOpenCover",
            Elm.lounge_blind,
            "closed",
            "open",
        ),
        # A follow-up sentence with no wake word: the node asks yes or no, and sends the yes.
        (
            LIGHT_SENTENCE,
            turn(wake_word=False),
            "soft_confirmation_required",
            "HassTurnOn",
            Elm.kitchen_ceiling,
            "off",
            "on",
        ),
    ],
    ids=["witness", "yes-or-no"],
)
async def test_a_sentence_that_needs_a_confirmation_asks_in_words_and_ends_in_a_silent_ok(
    text: str,
    claims: dict[str, Any],
    reason: str,
    intent: str,
    entity_id: EntityId,
    before: str,
    after: str,
) -> None:
    async with open_cottage(_teach_the_sentences) as cottage:
        asked = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", said(text), claims=claims)

        assert asked.outcome == ("needs_confirmation", reason)
        assert asked.envelope["say"]  # the only round in which the node has words to speak
        assert cottage.state_of(entity_id) == before
        assert cottage.link.service_calls == ()

        confirm = _confirm_at_the_button if reason == "witness_required" else _confirm_with_a_yes
        final = await confirm(cottage, asked)

        # The retry planned the sentence AGAIN, on a new snapshot, and came to the same targets.
        assert final.envelope == done_in_silence(intent, entity_id)
        assert cottage.state_of(entity_id) == after
        assert len(cottage.link.service_calls) == 1
        assert await _state_the_node_is_told(cottage, entity_id) == after


# ------------------------------------------------------------------- after an announcement


async def test_after_an_announcement_a_wake_word_sentence_still_runs_and_nothing_else_does() -> (
    None
):
    async with open_cottage(_teach_the_sentences) as cottage:
        # The session the server knows, then "the washing machine has finished" is read out in it.
        before = act("turn_on", key="before", ids=[Elm.kitchen_counter])
        assert (await cottage.call(KITCHEN_NODE_KEY, "act", before)).outcome == ("ok", None)
        await cottage.say(WASHING)
        assert [item["tainted"] for item in await cottage.outbox_items(KITCHEN_NODE_KEY)] == [True]
        ran = len(cottage.link.service_calls)

        # A model that has read those words may be doing THEIR bidding: its follow-up sentence
        # (no wake word) and its tool call are refused, and nothing reaches the house.
        follow_up = await cottage.call(
            KITCHEN_NODE_KEY,
            "handle_utterance",
            said(LIGHT_SENTENCE, "follow-up"),
            claims=turn(wake_word=False, tainted=True),
        )
        tool_call = await cottage.call(
            KITCHEN_NODE_KEY,
            "act",
            act("turn_on", key="model", ids=[Elm.kitchen_ceiling]),
            claims=turn(tainted=True),
        )

        assert follow_up.outcome == tool_call.outcome == ("refused", "tainted_session")
        assert cottage.state_of(Elm.kitchen_ceiling) == "off"
        assert len(cottage.link.service_calls) == ran

        # A PERSON who says the wake word and a sentence the house itself understands is obeyed,
        # in that same session: else the house goes deaf after every announcement.
        spoken = await cottage.call(
            KITCHEN_NODE_KEY,
            "handle_utterance",
            said(LIGHT_SENTENCE, "spoken"),
            claims=turn(tainted=True),
        )

        assert spoken.envelope == done_in_silence("HassTurnOn", Elm.kitchen_ceiling)
        assert cottage.state_of(Elm.kitchen_ceiling) == "on"
        # ... and the session is no cleaner for it: the model's next tool call is still refused.
        still = await cottage.call(
            KITCHEN_NODE_KEY,
            "act",
            act("turn_off", key="model-2", ids=[Elm.kitchen_ceiling]),
            claims=turn(tainted=True),
        )
        assert still.outcome == ("refused", "tainted_session")
        assert cottage.state_of(Elm.kitchen_ceiling) == "on"
