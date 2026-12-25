"""The announcement outbox, the heartbeat that leaves no trail, and what the server does when
Home Assistant, or its own audit trail, goes away."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from haso_house.domain import (
    AnnounceSource,
    AuditEvent,
    AuditKind,
    EntityId,
    EntityRef,
    FetchRegistries,
    LabelId,
    OutboxPriority,
    RateBucket,
    Recognition,
    RecognitionSource,
)
from haso_house.ports import AnnounceOutcome, LogEvent, LogLevel, MetricName, UnsyncCause
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LOUNGE_NODE_KEY,
    Elm,
    FakeHouse,
    client_entry,
    kitchen_node,
    make_entity,
)
from tests.e2e.harness import Cottage, act, edited_clients, open_cottage, restarted, turn

WASHING = "The washing machine has finished."
PER_MINUTE = 12
HEARTBEAT_S = 30.0
KEPT_FOR_S = 300
"""How long an announcement waits for its node before it is no longer worth saying."""
SMOKE_ALARM = EntityRef("input_text", "input_text", "elm-smoke-alarm")
SMOKE_ALARM_ID = EntityId("input_text.smoke_alarm")

# ---------------------------------------------------------------------------------- announce


async def test_what_a_helper_says_is_queued_for_every_lister_read_acknowledged_and_taints(
    cottage: Cottage,
) -> None:
    turn_on = act("turn_on", key="before", ids=[Elm.kitchen_ceiling])
    await cottage.call(KITCHEN_NODE_KEY, "act", turn_on)  # the session the server knows

    await cottage.say(WASHING)
    items = await cottage.outbox_items(KITCHEN_NODE_KEY)
    lounge = await cottage.outbox_items(LOUNGE_NODE_KEY)
    assert [(item["text"], item["priority"], item["tainted"]) for item in (*items, *lounge)] == [
        (WASHING, "normal", True)
    ] * 2

    ack = {"id": items[0]["id"], "result": "spoken"}
    assert (await cottage.call(KITCHEN_NODE_KEY, "outbox_ack", ack)).outcome == ("ok", None)
    assert await cottage.outbox_items(KITCHEN_NODE_KEY) == []

    turn_off = act("turn_off", ids=[Elm.kitchen_ceiling])
    same_session = await cottage.call(KITCHEN_NODE_KEY, "act", turn_off)
    new_wake = await cottage.call(KITCHEN_NODE_KEY, "act", turn_off, claims=turn("kitchen-s2"))
    assert same_session.outcome == ("refused", "tainted_session")
    assert new_wake.outcome == ("ok", None)
    told = [(record.event, record.entity_ids) for record in cottage.records(AuditKind.ANNOUNCEMENT)]
    assert told == [(AuditEvent.QUEUED, (Elm.house_notice,))] * 2 + [(AuditEvent.ACKED, ())]
    assert cottage.link.service_calls == tuple(cottage.house.service_calls), "nothing written back"
    assert not [call for call in cottage.house.service_calls if Elm.house_notice in call.entity_ids]


async def test_a_restart_and_a_reconnect_never_replay_what_a_helper_already_said() -> None:
    def left_over(house: FakeHouse) -> None:
        house.set_state(Elm.house_notice, "Said before the server started.")

    async with open_cottage(left_over) as cottage:
        at_start = await cottage.outbox_items(KITCHEN_NODE_KEY)
        cottage.link.disconnect()
        await cottage.clock.settle()
        cottage.house.set_state(Elm.house_notice, "Said while the server could not hear.")
        cottage.link.reconnect()
        await cottage.clock.advance(1.0)  # the mirror has loaded the house again
        after_the_reconnect = await cottage.outbox_items(KITCHEN_NODE_KEY)
        await cottage.say(WASHING)
        heard = await cottage.outbox_items(KITCHEN_NODE_KEY)

    assert (at_start, after_the_reconnect) == ([], [])
    assert [item["text"] for item in heard] == [WASHING]


async def test_the_thirteenth_sentence_of_a_minute_is_dropped_for_the_node_and_counted(
    cottage: Cottage,
) -> None:
    for number in range(PER_MINUTE + 1):
        await cottage.say(f"Note {number}.")

    texts = [item["text"] for item in await cottage.outbox_items(LOUNGE_NODE_KEY)]
    assert texts == [f"Note {number}." for number in range(PER_MINUTE)]
    limited = cottage.telemetry.events_named(LogEvent.RATELIMIT_LIMITED)
    assert [event.fields["bucket"] for event in limited] == [RateBucket.ANNOUNCE] * 2
    dropped = cottage.telemetry.total(
        MetricName.ANNOUNCEMENTS_PULLED, outcome=AnnounceOutcome.RATE_LIMITED
    )
    assert dropped == 2, "once for each of the two nodes that list the helper"


@pytest.mark.parametrize(("after_s", "still_said"), [(KEPT_FOR_S - 1, True), (KEPT_FOR_S, False)])
async def test_what_was_said_while_a_node_was_away_is_not_spoken_once_it_is_stale(
    cottage: Cottage, after_s: int, still_said: bool
) -> None:
    known = act("turn_on", key="before", ids=[Elm.kitchen_counter])
    await cottage.call(KITCHEN_NODE_KEY, "act", known)  # the session the server knows
    await cottage.say("Dinner is ready.")  # ... while the kitchen node was rebooting
    (queued,) = [
        record
        for record in cottage.records(AuditKind.ANNOUNCEMENT)
        if record.target_client_id == "kitchen-node"
    ]

    await cottage.clock.advance(after_s)
    items = await cottage.outbox_items(KITCHEN_NODE_KEY)
    ack = {"id": queued.item_id, "result": "spoken"}
    acked = await cottage.call(KITCHEN_NODE_KEY, "outbox_ack", ack)
    in_that_session = await cottage.call(
        KITCHEN_NODE_KEY, "act", act("turn_on", ids=[Elm.kitchen_ceiling])
    )

    assert [item["text"] for item in items] == (["Dinner is ready."] if still_said else [])
    # Dinner hours late is worse than no dinner call; and words nobody received taint nothing.
    assert acked.outcome == (("ok", None) if still_said else ("refused", "outbox_item_unknown"))
    assert in_that_session.outcome == (
        ("refused", "tainted_session") if still_said else ("ok", None)
    )


async def test_an_urgent_helper_is_read_out_before_what_was_queued_earlier() -> None:
    def a_smoke_alarm_helper(house: FakeHouse) -> None:
        helper = make_entity(
            SMOKE_ALARM_ID, platform=SMOKE_ALARM.platform, unique_id=SMOKE_ALARM.unique_id
        )
        house.add_entity(helper, "")

    async with open_cottage(a_smoke_alarm_helper) as cottage:
        urgent = AnnounceSource(SMOKE_ALARM, priority=OutboxPriority.HIGH)
        listens = replace(kitchen_node(), announce_from=(*kitchen_node().announce_from, urgent))
        await cottage.edit_clients(
            edited_clients("kitchen-node", client_entry(listens, KITCHEN_NODE_KEY))
        )

        await cottage.say(WASHING)
        await cottage.say("The smoke alarm in the hallway is sounding.", SMOKE_ALARM_ID)
        items = await cottage.outbox_items(KITCHEN_NODE_KEY)

    assert [(item["priority"], item["text"]) for item in items] == [
        ("high", "The smoke alarm in the hallway is sounding."),
        ("normal", WASHING),
    ]


async def test_the_announce_hook_is_gone_and_so_is_its_mount(cottage: Cottage) -> None:
    async with cottage.http(KITCHEN_NODE_KEY) as http:
        answer = await http.post("/hooks/announce", json={"target": "kitchen-node", "text": "Hi."})

    assert answer.status_code == 404
    (started,) = cottage.telemetry.events_named(LogEvent.SERVER_STARTED)
    assert started.fields["mounts"] == ["voice", "operator"]
    assert cottage.records(AuditKind.AUTH) == [], "a path outside the mounts is nobody's failure"
    assert cottage.records(AuditKind.ANNOUNCEMENT) == [], "and nothing was queued to be said"


# --------------------------------------------------------------------------------- heartbeat


async def test_heartbeats_and_outbox_polls_write_no_audit_record(cottage: Cottage) -> None:
    def trail() -> tuple[int, int]:
        return len(cottage.audit.records), len(cottage.telemetry.at_or_above(LogLevel.WARNING))

    before = trail()

    for _ in range(3):
        # A hello, then the read. Neither is part of a turn, so neither carries a turn claim,
        # and a call without one must not look like a tainted session to anybody.
        assert await cottage.outbox_items(KITCHEN_NODE_KEY) == []
        await cottage.clock.advance(HEARTBEAT_S)

    assert trail() == before
    assert cottage.telemetry.total(MetricName.TAINT_RAISED) == 0
    assert len(cottage.telemetry.events_named(LogEvent.NODE_HELLO)) == 3  # seen, not audited


# ------------------------------------------------------------------------------------ outage


async def test_with_home_assistant_down_the_server_lives_and_tools_answer_unavailable(
    cottage: Cottage,
) -> None:
    sentence = {"text": "turn on the kitchen lights", "idempotency_key": "turn-2"}
    cottage.link.disconnect()
    await cottage.clock.settle()
    # The mirror stopped serving its snapshot: the answers below are not read from a stale one.
    unsynced = cottage.telemetry.events_named(LogEvent.HOUSE_UNSYNCED)
    assert [event.fields["cause"] for event in unsynced] == [UnsyncCause.LINK_DOWN]

    async with cottage.http(None) as http:
        health = await http.get("/healthz")
    answers = [
        await cottage.call(KITCHEN_NODE_KEY, "act", act("turn_on", ids=[Elm.kitchen_ceiling])),
        await cottage.call(KITCHEN_NODE_KEY, "find", {}),
        await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", sentence),
    ]

    assert (health.status_code, health.json()) == (200, {"status": "ok"})
    assert [answer.outcome for answer in answers] == [("unavailable", "house_not_synced")] * 3
    assert all(answer.envelope["say"] for answer in answers)
    assert cottage.link.service_calls == ()


async def test_with_home_assistant_down_a_private_sentence_leaves_only_its_digest(
    cottage: Cottage,
) -> None:
    # `unavailable` is then the answer to ANY sentence, and a node sends the words on to its model.
    private = {"text": "what did the clinic say", "idempotency_key": "turn-3"}
    cottage.link.disconnect()
    await cottage.clock.settle()

    answer = await cottage.call(KITCHEN_NODE_KEY, "handle_utterance", private)

    assert answer.outcome == ("unavailable", "house_not_synced")
    (record,) = cottage.records(AuditKind.TOOL_CALL)
    assert (record.tool, record.text) == ("handle_utterance", None)
    assert record.text_digest is not None


async def test_after_a_reconnect_the_mirror_resyncs_before_anything_actuates(
    cottage: Cottage,
) -> None:
    ceiling = act("turn_on", ids=[Elm.kitchen_ceiling])
    cottage.link.disconnect()
    await cottage.clock.settle()
    # While the server could not see it, the owner marked the ceiling light as critical power.
    light = next(
        e for e in cottage.house.registries().entities if e.entity_id == Elm.kitchen_ceiling
    )
    cottage.house.update_entity(replace(light, labels=light.labels | {LabelId("critical_power")}))

    cottage.link.hold(FetchRegistries)  # the reload is under way, and slow
    cottage.link.reconnect()
    await cottage.clock.settle()
    too_early = await cottage.call(KITCHEN_NODE_KEY, "act", ceiling)
    assert too_early.outcome == ("unavailable", "house_not_synced")

    cottage.link.release(FetchRegistries)
    await cottage.clock.settle()
    stale_no_more = await cottage.call(KITCHEN_NODE_KEY, "act", ceiling)
    counter = act("turn_on", key="turn-2", ids=["light.kitchen_counter"])
    assert stale_no_more.outcome == ("refused", "never_tier")  # decided on the NEW registries
    assert (await cottage.call(KITCHEN_NODE_KEY, "act", counter)).outcome == ("ok", None)
    assert [call.entity_ids for call in cottage.link.service_calls] == [("light.kitchen_counter",)]


# ------------------------------------------------------------------- the audit trail is down

SENTENCE = "switch the big kitchen light on would you"


def _teach_the_sentence(house: FakeHouse) -> None:
    heard = Recognition(RecognitionSource.BUILTIN, "HassTurnOn", candidates=(Elm.kitchen_ceiling,))
    house.script_sentence(SENTENCE, heard)


async def test_while_the_trail_cannot_be_written_nothing_runs_and_the_retry_runs_once() -> None:
    # A full disk. "Audited before anything runs" means that nothing runs, and that the refusal
    # leaves nothing behind which would make the node's retry a replay of something never done.
    counter_on = act("turn_on", key="before", ids=[Elm.kitchen_counter])
    asked: list[tuple[str, dict[str, Any]]] = [
        ("act", act("turn_on", ids=[Elm.kitchen_ceiling])),
        ("handle_utterance", {"text": SENTENCE, "idempotency_key": "turn-2"}),
        ("undo", {"idempotency_key": "undo-1"}),
    ]
    async with open_cottage(_teach_the_sentence) as cottage:
        assert (await cottage.call(KITCHEN_NODE_KEY, "act", counter_on)).outcome == ("ok", None)

        cottage.audit.failing = True
        refused = [await cottage.call(KITCHEN_NODE_KEY, tool, given) for tool, given in asked]
        not_a_command = await cottage.call(
            KITCHEN_NODE_KEY, "handle_utterance", {"text": "what a day", "idempotency_key": "t-3"}
        )

        assert [answer.outcome for answer in refused] == [("unavailable", "audit_unavailable")] * 3
        assert all(answer.envelope["say"] for answer in refused)  # the person is told
        # What is no house command still falls through to the model, in silence.
        assert not_a_command.outcome == ("miss", "not_recognised")
        assert "say" not in not_a_command.envelope
        assert cottage.state_of(Elm.kitchen_ceiling) == "off"
        assert len(cottage.link.service_calls) == 1  # the counter light, from before

        cottage.audit.failing = False
        again = (asked[2], asked[0], asked[0])  # the undo, the act, and the act once more
        undone, switched, replayed = [
            await cottage.call(KITCHEN_NODE_KEY, tool, given) for tool, given in again
        ]

        # The undo still means the counter light: the refused calls were never remembered.
        assert (undone.outcome, undone.detail["changed"]) == (("ok", None), [Elm.kitchen_counter])
        assert (switched.outcome, switched.detail["replayed"]) == (("ok", None), False)
        assert replayed.detail["replayed"] is True
        assert [call.entity_ids for call in cottage.link.service_calls] == [
            (Elm.kitchen_counter,),
            (Elm.kitchen_counter,),
            (Elm.kitchen_ceiling,),
        ]


# ------------------------------------------------------------------- the server is restarted


async def test_a_restart_keeps_what_waits_to_be_said_and_forgets_every_half_finished_promise() -> (
    None
):
    open_blind = act("open", key="blind", ids=[Elm.lounge_blind])
    ceiling_on = act("turn_on", ids=[Elm.kitchen_ceiling])
    async with open_cottage() as before:
        await before.say(WASHING)  # queued, and the node has not fetched it yet
        asked = await before.call(KITCHEN_NODE_KEY, "act", open_blind)  # somebody is on the way
        assert asked.outcome == ("needs_confirmation", "witness_required")
        assert (await before.call(KITCHEN_NODE_KEY, "act", ceiling_on)).outcome == ("ok", None)
        ran_before = len(before.house.service_calls)

    async with restarted(before) as cottage:  # a deploy, a power cut, `Restart=always`
        # The outbox is a file: the sentence is still said, once, and tainted whatever it was.
        (item,) = await cottage.outbox_items(KITCHEN_NODE_KEY)
        assert (item["text"], item["tainted"]) == (WASHING, True)
        ack = {"id": item["id"], "result": "spoken"}
        assert (await cottage.call(KITCHEN_NODE_KEY, "outbox_ack", ack)).outcome == ("ok", None)
        assert await cottage.outbox_items(KITCHEN_NODE_KEY) == []

        # The challenge died with the process: its state opens nothing, press or no press.
        stale = await cottage.retry_while_pressing(
            KITCHEN_NODE_KEY, open_blind, asked.state, Elm.kitchen_button
        )
        assert stale.outcome[0] not in ("ok", "needs_confirmation")
        assert cottage.state_of(Elm.lounge_blind) == "closed"

        # So did what `undo` remembered: better nothing to undo than a guess.
        undo = await cottage.call(KITCHEN_NODE_KEY, "undo", {"idempotency_key": "undo-1"})
        assert undo.outcome == ("refused", "nothing_to_undo")
        assert cottage.state_of(Elm.kitchen_ceiling) == "on"
        assert len(cottage.house.service_calls) == ran_before  # the new process touched nothing
