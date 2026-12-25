"""The wire shapes a voice node is written against, stated literally and checked on the wire.

A node speaks `say`, switches on `status`, reads the prompt of a witness round from the result's
`_meta` and polls a round the server holds for ten seconds. Drop any of these and a node goes
silent or stops waiting, so each is pinned here as JSON, not through the server's own types.
The last two scenarios make the same rounds with the SDK's client, so that the hand-written
requests of this suite cannot drift away from what a real client sends and reads.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from mcp import Client, types
from mcp.client.streamable_http import streamable_http_client

from haso_house.domain import ENVELOPE_META_KEY, TURN_META_KEY
from haso_house.testing import KITCHEN_NODE_KEY, Elm
from tests.e2e.harness import BASE_URL, HELLO, VOICE, WAIT_S, Answer, Cottage, act, turn

NOT_FOUND = {
    "contract": 1,
    "status": "miss",
    "say": "I couldn't find anything like that.",
    "reason": "no_match",
}
NOTHING_FOUND: dict[str, Any] = {
    "contract": 1,
    "status": "ok",  # and no `say`: the model, which may search again, words the answer
    "detail": {"entities": [], "total": 0, "truncated": False},
}
YES_OR_NO_FORM = {
    "type": "object",
    "properties": {"confirm": {"type": "boolean"}},
    "required": ["confirm"],
}
OPEN_BLIND = act("open", ids=[Elm.lounge_blind])
NO_WAKE_WORD = turn(wake_word=False)


def envelope_on_the_wire(answer: Answer) -> dict[str, Any]:
    """The envelope of a tool result, checked to travel as the wire agreement says it does."""
    result = answer.result
    assert result["isError"] is False  # for EVERY status: a refusal is an answer, not an error
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


async def test_a_hello_with_the_agreed_manifest_is_answered_with_the_five_fields(
    cottage: Cottage,
) -> None:
    hello = envelope_on_the_wire(await cottage.call(KITCHEN_NODE_KEY, "node_hello", HELLO))

    outbox_uri = hello["detail"].pop("outbox_uri")
    assert hello == {
        "contract": 1,
        "status": "ok",  # and no `say`: a hello is never spoken
        "detail": {
            "contract_min": 1,
            "contract_max": 1,
            "policy_serial": 7,
            "client_id": "kitchen-node",
        },
    }
    assert outbox_uri.startswith("house://outbox/")


async def test_a_hello_says_whose_key_it_was_and_not_who_the_node_says_it_is(
    cottage: Cottage,
) -> None:
    # Two keys pasted the wrong way round: each node says its own software's name, and learns that
    # it holds the other's key before it does anything in the other's name.
    says_lounge = {"manifest": HELLO["manifest"] | {"name": "lounge-node"}}

    answer = await cottage.call(KITCHEN_NODE_KEY, "node_hello", says_lounge)

    assert answer.detail["client_id"] == "kitchen-node"


async def test_an_act_on_nothing_is_spoken_and_a_find_of_nothing_is_an_empty_answer(
    cottage: Cottage,
) -> None:
    nothing_to_act_on = await cottage.call(
        KITCHEN_NODE_KEY, "act", act("turn_on", ids=["light.no_such_lamp"])
    )
    hidden = await cottage.call(KITCHEN_NODE_KEY, "find", {"query": "garage"})
    absent = await cottage.call(KITCHEN_NODE_KEY, "find", {"query": "no such garage"})

    assert envelope_on_the_wire(nothing_to_act_on) == NOT_FOUND
    # The garage door exists, but this key may not read it: no words, and nothing to tell it by.
    assert envelope_on_the_wire(hidden) == envelope_on_the_wire(absent) == NOTHING_FOUND


async def test_a_witness_round_carries_its_prompt_in_the_results_meta(cottage: Cottage) -> None:
    waiting = (await cottage.call(KITCHEN_NODE_KEY, "act", OPEN_BLIND)).result

    envelope = waiting["_meta"][ENVELOPE_META_KEY]
    assert waiting["resultType"] == "input_required"
    assert "inputRequests" not in waiting  # nothing a client could answer
    assert "structuredContent" not in waiting  # and no tool result: nothing has run
    assert envelope.pop("say")  # the only place the words "press the button" travel
    assert envelope == {
        "contract": 1,
        "status": "needs_confirmation",
        "detail": {"kind": "witness", "expires_in_s": 45},
        "reason": "witness_required",
    }


async def test_a_yes_or_no_round_is_one_boolean_form_that_asks_what_the_envelope_says(
    cottage: Cottage,
) -> None:
    turn_on = act("turn_on", ids=[Elm.kitchen_ceiling])

    asked = await cottage.call(KITCHEN_NODE_KEY, "act", turn_on, claims=NO_WAKE_WORD)

    assert asked.envelope["detail"] == {"kind": "soft", "expires_in_s": 45}
    assert asked.result["inputRequests"] == {
        "confirm": {
            "method": "elicitation/create",
            "params": {
                "mode": "form",
                "message": asked.envelope["say"],
                "requestedSchema": YES_OR_NO_FORM,
            },
        }
    }


async def test_a_witness_poll_is_held_for_ten_seconds_and_answered_with_a_fresh_state(
    cottage: Cottage,
) -> None:
    first = await cottage.call(KITCHEN_NODE_KEY, "act", OPEN_BLIND)

    poll = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", OPEN_BLIND, state=first.state))
    await cottage.clock.advance(9.0)
    still_held = not poll.done()
    again = await cottage.finish(poll, after_s=1.0)

    assert still_held
    assert again.outcome == ("needs_confirmation", "witness_required")
    assert again.detail == {"kind": "witness", "expires_in_s": 35}  # the deadline did not move
    assert again.state not in (None, first.state)


# ---------------------------------------------------------------------------- the SDK's client


def sdk_client(http: Any, **options: Any) -> Client:
    """The SDK's own client of the voice mount, over the in-process transport."""
    return Client(streamable_http_client(f"{BASE_URL}{VOICE}", http_client=http), **options)


async def test_the_sdks_automatic_loop_completes_the_yes_or_no_round(cottage: Cottage) -> None:
    # A node drives its rounds itself (below). The automatic loop is the shortest proof that the
    # form this server sends is one the SDK accepts, answers and retries by itself.
    asked = list[str]()

    async def say_yes(context: object, params: types.ElicitRequestParams) -> types.ElicitResult:
        asked.append(params.message)
        return types.ElicitResult(action="accept", content={"confirm": True})

    async with (
        cottage.http(KITCHEN_NODE_KEY) as http,
        sdk_client(http, elicitation_callback=say_yes) as node,
    ):
        done = await node.call_tool(
            "act", act("turn_on", ids=[Elm.kitchen_ceiling]), meta={TURN_META_KEY: NO_WAKE_WORD}
        )

    assert asked == ["Shall I go ahead?"]
    assert done.structured_content is not None
    assert done.structured_content["status"] == "ok"
    assert cottage.state_of(Elm.kitchen_ceiling) == "on"


async def test_the_sdks_client_drives_a_witness_round_as_a_node_does(cottage: Cottage) -> None:
    # As a node does it: no automatic loop, the prompt read off the result's `_meta`, then the
    # SAME call again with the state, held by the server until its button is pressed.
    meta: types.RequestParamsMeta = {TURN_META_KEY: turn()}
    async with cottage.http(KITCHEN_NODE_KEY) as http, sdk_client(http) as node:
        first = await node.session.call_tool(
            "act", OPEN_BLIND, meta=meta, allow_input_required=True
        )
        assert isinstance(first, types.InputRequiredResult)
        assert first.input_requests is None
        assert first.meta is not None
        assert first.meta[ENVELOPE_META_KEY]["say"]  # what the node says while it waits

        poll = asyncio.ensure_future(
            node.session.call_tool(
                "act",
                OPEN_BLIND,
                meta=meta,
                request_state=first.request_state,
                allow_input_required=True,
            )
        )
        await cottage.clock.settle()
        await cottage.press(Elm.kitchen_button)
        await cottage.clock.advance(10.0)
        final = await asyncio.wait_for(poll, WAIT_S)

    assert isinstance(final, types.CallToolResult)
    assert final.structured_content is not None
    assert final.structured_content["status"] == "ok"
    assert cottage.state_of(Elm.lounge_blind) == "open"
