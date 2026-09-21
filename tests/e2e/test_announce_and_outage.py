"""The announcement outbox, the heartbeat that leaves no trail, and Home Assistant going away."""

from __future__ import annotations

from dataclasses import replace

import httpx2

from haso_house.domain import AuditEvent, AuditKind, FetchRegistries, LabelId
from haso_house.ports import LogEvent, LogLevel, MetricName, UnsyncCause
from haso_house.testing import AUTOMATIONS_KEY, KITCHEN_NODE_KEY, Elm
from tests.e2e.harness import Cottage, act, turn

OUTBOX_DEPTH = 32
HEARTBEAT_S = 30.0

# ---------------------------------------------------------------------------------- announce


async def test_an_announcement_is_queued_read_acknowledged_and_taints_only_that_session(
    cottage: Cottage,
) -> None:
    turn_on = act("turn_on", key="before", ids=[Elm.kitchen_ceiling])
    await cottage.call(KITCHEN_NODE_KEY, "act", turn_on)  # the session the server knows

    queued = await cottage.announce(
        AUTOMATIONS_KEY, target="kitchen-node", text="The washing machine has finished."
    )
    assert queued.status_code == 202
    items = await cottage.outbox_items(KITCHEN_NODE_KEY)
    assert [item["text"] for item in items] == ["The washing machine has finished."]
    assert queued.json()["detail"] == {"id": items[0]["id"]}

    ack = {"id": items[0]["id"], "result": "spoken"}
    assert (await cottage.call(KITCHEN_NODE_KEY, "outbox_ack", ack)).outcome == ("ok", None)
    assert await cottage.outbox_items(KITCHEN_NODE_KEY) == []

    turn_off = act("turn_off", ids=[Elm.kitchen_ceiling])
    same_session = await cottage.call(KITCHEN_NODE_KEY, "act", turn_off)
    new_wake = await cottage.call(KITCHEN_NODE_KEY, "act", turn_off, claims=turn("kitchen-s2"))
    assert same_session.outcome == ("refused", "tainted_session")
    assert new_wake.outcome == ("ok", None)
    told = [record.event for record in cottage.records(AuditKind.ANNOUNCEMENT)]
    assert told == [AuditEvent.QUEUED, AuditEvent.ACKED]


async def test_the_thirty_third_waiting_announcement_is_answered_outbox_full(
    cottage: Cottage,
) -> None:
    answers = list[httpx2.Response]()
    for number in range(OUTBOX_DEPTH + 1):
        answers.append(
            await cottage.announce(AUTOMATIONS_KEY, target="lounge-node", text=f"Note {number}.")
        )
        await cottage.clock.advance(6.0)  # an automation may post twelve a minute

    assert [answer.status_code for answer in answers] == [202] * OUTBOX_DEPTH + [429]
    assert answers[-1].json()["reason"] == "outbox_full"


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
