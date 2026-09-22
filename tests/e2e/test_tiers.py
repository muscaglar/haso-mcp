"""The three tiers, seen from a client: a key alone, a witness the server observes, and never.

Every scenario checks the HOUSE as well as the answer: what counts is what moved.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from haso_house.domain import AuditKind, EntityId, EventOrigin, Tier
from haso_house.ports import EvidenceVerdict, LogEvent, MetricName
from haso_house.testing import (
    KITCHEN_BUTTON,
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    LOUNGE_BUTTON,
    LOUNGE_NODE_KEY,
    Elm,
    FakeHouse,
    client_entry,
    make_entity,
    voice_client,
)
from tests.e2e.harness import (
    LONG_POLL_S,
    OPERATOR,
    Cottage,
    act,
    edited_clients,
    open_cottage,
    turn,
)

LOUNGE_BUTTON_ID = EntityId("binary_sensor.lounge_confirm_button")
KITCHEN_LIGHTS = ["light.kitchen_ceiling", "light.kitchen_counter", "light.kitchen_table"]
THIRTEEN_KITCHEN_LIGHTS = [*KITCHEN_LIGHTS, *(f"light.kitchen_spot_{n}" for n in range(1, 11))]
OPEN_BLIND = act("open", ids=[Elm.lounge_blind])
NO_WAKE_WORD = turn(wake_word=False)


def rejected_presses(cottage: Cottage) -> list[tuple[object, str | None]]:
    """`(verdict, owner of the pin)` of every press the server saw and turned down."""
    rejected = cottage.telemetry.events_named(LogEvent.WITNESS_EVIDENCE_REJECTED)
    return [(event.fields["verdict"], event.context.get("client_id")) for event in rejected]


async def test_a_key_alone_turns_on_its_own_rooms_lights_and_the_trail_tells_one_story(
    cottage: Cottage,
) -> None:
    answer = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", domain="light"))

    assert answer.outcome == ("ok", None)
    assert sorted(answer.detail["changed"]) == KITCHEN_LIGHTS
    assert [cottage.state_of(EntityId(light)) for light in KITCHEN_LIGHTS] == ["on"] * 3
    of_the_call = [record for record in cottage.audit.records if record.request_id is not None]
    assert [record.kind for record in of_the_call] == [
        AuditKind.DECISION,
        AuditKind.EXECUTION,
        AuditKind.TOOL_CALL,
    ]
    assert len({record.request_id for record in of_the_call}) == 1
    decided, executed, _ = of_the_call
    # The EXECUTION record is what an owner reads after the fact: who, on what grounds, what.
    assert (executed.client_id, executed.tier) == ("kitchen-node", Tier.KEY_ALONE)
    assert executed.decision_id == decided.decision_id
    assert (list(executed.entity_ids), executed.failed_ids) == (KITCHEN_LIGHTS, ())
    assert executed.services == ("light.turn_on",)


async def test_a_witness_round_moves_nothing_until_the_pinned_button_is_pressed(
    cottage: Cottage,
) -> None:
    first = await cottage.call(KITCHEN_NODE_KEY, "act", OPEN_BLIND)

    assert first.outcome == ("needs_confirmation", "witness_required")
    assert "inputRequests" not in first.result  # the client cannot answer this one
    assert cottage.state_of(Elm.lounge_blind) == "closed"
    assert cottage.link.service_calls == ()

    final = await cottage.retry_while_pressing(
        KITCHEN_NODE_KEY, OPEN_BLIND, first.state, Elm.kitchen_button
    )

    assert final.outcome == ("ok", None)
    assert cottage.state_of(Elm.lounge_blind) == "open"
    execution = cottage.records(AuditKind.EXECUTION)[-1]
    assert (execution.tier, execution.evidence_entity) == (Tier.WITNESS, Elm.kitchen_button)


@pytest.mark.parametrize(
    ("when", "button", "origin", "verdict", "owner"),
    [
        ("before", Elm.kitchen_button, EventOrigin.LOCAL, "no_pending_challenge", "kitchen-node"),
        # No later than the mint: the ledger's window opens strictly AFTER the request.
        ("at the mint", Elm.kitchen_button, EventOrigin.LOCAL, "outside_window", "kitchen-node"),
        ("waiting", Elm.kitchen_button, EventOrigin.REMOTE, "not_local", "kitchen-node"),
        # The lounge node's own pin: evidence belongs to the pin's owner, who asked for nothing.
        ("waiting", LOUNGE_BUTTON_ID, EventOrigin.LOCAL, "no_pending_challenge", "lounge-node"),
    ],
    ids=["pressed_before_the_request", "pressed_at_the_mint", "remote_origin", "another_nodes_pin"],
)
async def test_a_press_that_is_not_evidence_opens_nothing(
    cottage: Cottage, when: str, button: EntityId, origin: EventOrigin, verdict: str, owner: str
) -> None:
    lounge_with_a_pin = voice_client("lounge-node", area="lounge", witness_pin=LOUNGE_BUTTON)
    await cottage.edit_clients(
        edited_clients("lounge-node", client_entry(lounge_with_a_pin, LOUNGE_NODE_KEY))
    )
    if when == "before":
        await cottage.press(button, origin=origin)
    first = await cottage.call(KITCHEN_NODE_KEY, "act", OPEN_BLIND)
    if when == "at the mint":
        cottage.house.press(button, origin=origin)  # no virtual time has passed since the mint
    retry = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", OPEN_BLIND, state=first.state))
    await cottage.clock.settle()
    if when == "waiting":
        await cottage.press(button, origin=origin)

    held = await cottage.finish(retry, after_s=LONG_POLL_S)

    assert held.outcome == ("needs_confirmation", "witness_required")
    assert cottage.state_of(Elm.lounge_blind) == "closed"
    assert cottage.link.service_calls == ()
    assert rejected_presses(cottage) == [(EvidenceVerdict(verdict), owner)]  # the rule that fired


async def test_a_retry_its_caller_abandons_says_so_once_and_is_no_answered_call(
    cottage: Cottage,
) -> None:
    first = await cottage.call(KITCHEN_NODE_KEY, "act", OPEN_BLIND)
    answered = cottage.telemetry.total(MetricName.TOOL_CALLS)
    audited = len(cottage.records(AuditKind.TOOL_CALL))
    retry = cottage.begin(cottage.call(KITCHEN_NODE_KEY, "act", OPEN_BLIND, state=first.state))
    await cottage.clock.settle()
    await cottage.clock.advance(3)

    retry.cancel()  # the node's own timeout is shorter than the long-poll
    await asyncio.gather(retry, return_exceptions=True)

    (abandoned,) = cottage.telemetry.events_named(LogEvent.TOOL_CALL_ABANDONED)
    assert abandoned.context["client_id"] == "kitchen-node"
    assert abandoned.context["tool"] == "act" and abandoned.context["request_id"]
    assert cottage.telemetry.total(MetricName.TOOL_CALLS) == answered
    assert len(cottage.records(AuditKind.TOOL_CALL)) == audited, "CONTRACTS section 9"


async def test_a_turn_without_a_wake_word_is_asked_yes_or_no_and_a_yes_runs(
    cottage: Cottage,
) -> None:
    turn_on = act("turn_on", ids=[Elm.kitchen_ceiling])

    asked = await cottage.call(KITCHEN_NODE_KEY, "act", turn_on, claims=NO_WAKE_WORD)

    assert asked.outcome == ("needs_confirmation", "soft_confirmation_required")
    assert cottage.state_of(Elm.kitchen_ceiling) == "off"  # test_wire_shapes pins the form

    done = await cottage.call(
        KITCHEN_NODE_KEY, "act", turn_on, claims=NO_WAKE_WORD, state=asked.state, confirm=True
    )

    assert done.outcome == ("ok", None)
    assert cottage.state_of(Elm.kitchen_ceiling) == "on"


async def test_a_no_to_the_yes_or_no_round_is_declined_and_nothing_runs(cottage: Cottage) -> None:
    turn_on = act("turn_on", ids=[Elm.kitchen_ceiling])
    asked = await cottage.call(KITCHEN_NODE_KEY, "act", turn_on, claims=NO_WAKE_WORD)

    declined = await cottage.call(
        KITCHEN_NODE_KEY, "act", turn_on, claims=NO_WAKE_WORD, state=asked.state, confirm=False
    )

    assert declined.outcome == ("refused", "confirmation_declined")
    assert cottage.link.service_calls == ()


@pytest.mark.parametrize(
    ("action", "entity_id"),
    [
        ("turn_on", "lock.front_door"),
        ("open", "cover.study_hatch"),  # no device class: treated as an entry cover
        ("turn_on", "light.front_door_release"),  # a "light" that policy.yaml pins
    ],
)
async def test_a_never_entity_inside_the_callers_scopes_is_refused_by_name(
    cottage: Cottage, action: str, entity_id: str
) -> None:
    # Elm Cottage's kitchen node does not reach the study; here it does, so that the hatch is
    # refused for being NEVER and not for being out of scope.
    reaches_the_study = voice_client(
        "kitchen-node", witness_areas=("hallway", "lounge", "study"), witness_pin=KITCHEN_BUTTON
    )
    await cottage.edit_clients(
        edited_clients("kitchen-node", client_entry(reaches_the_study, KITCHEN_NODE_KEY))
    )

    refused = await cottage.call(KITCHEN_NODE_KEY, "act", act(action, ids=[entity_id]))

    assert refused.outcome == ("refused", "never_tier")
    assert refused.detail == {"blocked": [entity_id]}
    assert cottage.link.service_calls == ()


async def test_the_operator_mount_has_no_actuating_tool_at_all(cottage: Cottage) -> None:
    listed = await cottage.rpc(LAPTOP_KEY, "tools/list", {}, mount=OPERATOR)
    arguments: dict[str, dict[str, Any]] = {
        "act": act("turn_on", ids=[Elm.kitchen_ceiling]),
        "run_routine": {"routine": "goodnight", "idempotency_key": "turn-1"},
        "handle_utterance": {"text": "turn on the kitchen lights", "idempotency_key": "turn-1"},
    }

    answers = [
        await cottage.call(LAPTOP_KEY, tool, given, mount=OPERATOR)
        for tool, given in arguments.items()
    ]

    assert {tool["name"] for tool in listed.result["tools"]} == {
        "registry_list",
        "entity_get",
        "history",
        "logbook",
        "system_log",
        "audit_tail",
        "policy_explain",
    }
    assert [answer.error_code for answer in answers] == [-32602] * 3
    assert cottage.link.service_calls == ()


WITNESS = ("needs_confirmation", "witness_required")


@pytest.mark.parametrize(
    ("count", "first_answer"),
    [(6, ("ok", None)), (7, WITNESS), (12, WITNESS), (13, ("refused", "too_many_targets"))],
)
async def test_how_many_lights_its_own_room_holds_decides_the_tier_to_the_light(
    count: int, first_answer: tuple[str, str | None]
) -> None:
    # "Turn on the lights", said in the kitchen: every light is in the caller's own room, so
    # only their NUMBER can ask for a witness, or be too many.
    lights = THIRTEEN_KITCHEN_LIGHTS[:count]
    lights_on = act("turn_on", domain="light")

    def more_kitchen_lights(house: FakeHouse) -> None:
        for light in lights[3:]:
            house.add_entity(make_entity(light, area="kitchen", platform="hue"))

    async with open_cottage(more_kitchen_lights) as cottage:
        answer = await cottage.call(KITCHEN_NODE_KEY, "act", lights_on)

        assert answer.outcome == first_answer
        if first_answer == WITNESS:
            assert cottage.link.service_calls == ()  # nothing ran on the key
            answer = await cottage.retry_while_pressing(
                KITCHEN_NODE_KEY, lights_on, answer.state, Elm.kitchen_button
            )
        if count > 12:
            by_id = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", "ids", ids=lights))
            assert answer.detail == {"limit": 12}
            assert by_id.outcome == ("refused", "too_many_targets")  # written out: no better
            assert by_id.detail == {"limit": 12}
            assert cottage.link.service_calls == ()  # refused whole, never trimmed to twelve
        else:
            assert answer.outcome == ("ok", None)
            assert sorted(answer.detail["changed"]) == sorted(lights)  # none was dropped
            assert {cottage.state_of(EntityId(light)) for light in lights} == {"on"}
            assert len(cottage.link.service_calls) == count


async def test_every_light_in_the_house_is_too_many_and_the_refusal_does_not_count_them(
    cottage: Cottage,
) -> None:
    refused = await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", area="*", domain="light"))

    assert refused.outcome == ("refused", "too_many_targets")
    assert refused.detail == {"limit": 12}  # fourteen matched; the answer never says so
    assert cottage.link.service_calls == ()
