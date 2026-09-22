"""The announcement outbox, the heartbeat that leaves no trail, and Home Assistant going away."""

from __future__ import annotations

from dataclasses import replace

from haso_house.domain import AuditEvent, AuditKind, FetchRegistries, LabelId, RateBucket
from haso_house.ports import AnnounceOutcome, LogEvent, LogLevel, MetricName, UnsyncCause
from haso_house.testing import KITCHEN_NODE_KEY, LOUNGE_NODE_KEY, Elm, FakeHouse
from tests.e2e.harness import Cottage, act, open_cottage, turn

WASHING = "The washing machine has finished."
PER_MINUTE = 12
HEARTBEAT_S = 30.0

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


async def test_the_announce_hook_is_gone_and_so_is_its_mount(cottage: Cottage) -> None:
    async with cottage.http(KITCHEN_NODE_KEY) as http:
        answer = await http.post("/hooks/announce", json={"target": "kitchen-node", "text": "Hi."})

    assert answer.status_code == 404
    (started,) = cottage.telemetry.events_named(LogEvent.SERVER_STARTED)
    assert started.fields["mounts"] == ["voice", "operator"]
    assert cottage.records(AuditKind.AUTH) == [], "a path outside the mounts is nobody's failure"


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
