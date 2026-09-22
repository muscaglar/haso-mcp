"""The announcement pull: which change of a text helper is spoken, to whom, and what it leaves."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import replace

import pytest

from haso_house.domain import (
    MAX_ANNOUNCEMENT_LENGTH,
    MAX_OUTBOX_DEPTH,
    AnnouncementDraft,
    AnnounceSource,
    ClientId,
    EntityRef,
    OutboxItem,
    OutboxPriority,
    RateBucket,
)
from haso_house.ports import AnnounceOutcome, LogEvent, LogLevel, MetricName, StoreOperation
from haso_house.testing import (
    HOUSE_NOTICE,
    Elm,
    FakeClock,
    InMemoryAnnouncementQueue,
    SequentialIdSource,
    client_entry,
    clients_document,
    elm_clients,
    make_entity,
    voice_client,
)
from haso_house.usecases.announcements import HELPER_BACKLOG_LIMIT
from tests.usecases_reads_node.rig import (
    KITCHEN,
    LOUNGE,
    HeldCue,
    HeldQueue,
    NodeRig,
    build_node_rig,
    everything_emitted,
    pulling,
    snapshot_of,
)

WASHING = "The washing machine has finished."
Outcome = AnnounceOutcome


class QueuesThenHangs(InMemoryAnnouncementQueue):
    """A queue that makes the item durable and visible and only THEN hangs: a slow tidy-up."""

    async def enqueue(self, draft: AnnouncementDraft) -> OutboxItem:
        item = await super().enqueue(draft)
        await asyncio.Event().wait()
        return item


def _dropped(rig: NodeRig) -> list[tuple[object, str | None]]:
    """Every `announce.dropped`, as (reason, the client it was bound to)."""
    events = rig.telemetry.events_named(LogEvent.ANNOUNCE_DROPPED)
    return [(event.fields["reason"], event.context.get("client_id")) for event in events]


def _counted(rig: NodeRig, outcome: AnnounceOutcome) -> float:
    return rig.telemetry.total(MetricName.ANNOUNCEMENTS_PULLED, outcome=outcome)


async def _texts(rig: NodeRig, client_id: ClientId = KITCHEN) -> list[str]:
    return [item.text for item in await rig.waiting(client_id)]


def _only_the_kitchen_lists(rig: NodeRig, source: AnnounceSource) -> None:
    kitchen = voice_client("kitchen-node", announce_from=[source])
    rig.clients.replace(clients_document(client_entry(kitchen, "a-test-key")))


async def test_a_new_sentence_is_queued_cued_and_put_on_record_for_every_lister() -> None:
    rig = build_node_rig()

    async with pulling(rig):
        await rig.say(WASHING)

    assert await _texts(rig, KITCHEN) == await _texts(rig, LOUNGE) == [WASHING]
    assert rig.cue.cues == [rig.queue.uri_for(KITCHEN), rig.queue.uri_for(LOUNGE)]
    assert [record.to_wire() for record in rig.audit.records] == [
        {
            "at": rig.clock.now().isoformat(),
            "kind": "announcement",
            "event": "queued",
            "target_client_id": node,
            "entity_ids": ["input_text.house_notice"],
            "item_id": item_id,
            "priority": "normal",
            "tainted": True,
        }
        for node, item_id in (("kitchen-node", "item-1"), ("lounge-node", "item-2"))
    ]
    (pulled,) = rig.telemetry.events_named(LogEvent.ANNOUNCE_PULLED)
    assert (pulled.level, dict(pulled.fields)) == (LogLevel.INFO, {"clients": 2, "length": 33})
    assert (_counted(rig, Outcome.QUEUED), _dropped(rig)) == (2, [])
    assert rig.limiter.acquired == [(KITCHEN, RateBucket.ANNOUNCE), (LOUNGE, RateBucket.ANNOUNCE)]


async def test_the_words_and_the_helpers_id_reach_no_log_line_metric_or_audit_text() -> None:
    rig = build_node_rig()

    async with pulling(rig):
        await rig.say(WASHING)
        await rig.say("")

    emitted = everything_emitted(rig.telemetry)
    assert WASHING not in emitted
    assert Elm.house_notice not in emitted, "an entity id lives in the audit record alone"
    assert WASHING not in json.dumps([record.to_wire() for record in rig.audit.records])


@pytest.mark.parametrize(
    ("before", "after", "outcome"),
    [
        (WASHING, "", Outcome.EMPTY),
        (WASHING, " \n\t ", Outcome.EMPTY),
        (WASHING, "unknown", Outcome.EMPTY),
        (WASHING, "unavailable", Outcome.EMPTY),
        (WASHING, WASHING, Outcome.DUPLICATE),  # an attribute changed, the text did not
        (WASHING, f"{WASHING}\n", Outcome.DUPLICATE),
    ],
)
async def test_only_a_new_non_empty_text_is_an_edge(
    before: str, after: str, outcome: AnnounceOutcome
) -> None:
    rig = build_node_rig()
    rig.house.set_state(Elm.house_notice, before)  # before anybody watches

    async with pulling(rig):
        await rig.say(after)

    assert await _texts(rig) == []
    assert _dropped(rig) == [(outcome, None)]
    assert (_counted(rig, outcome), rig.audit.records, rig.cue.cues) == (1, [], [])
    assert rig.telemetry.events_named(LogEvent.ANNOUNCE_PULLED) == []
    assert rig.limiter.acquired == [], "what is not spoken costs no token"


async def test_the_same_sentence_is_said_again_only_after_the_helper_was_cleared() -> None:
    rig = build_node_rig()

    async with pulling(rig):
        await rig.say(WASHING)
        await rig.say(WASHING)
        await rig.say("")
        await rig.say(WASHING)
        await rig.say("unknown")
        await rig.say(WASHING)  # a helper with no value yet is as good as a cleared one

    assert await _texts(rig) == [WASHING] * 3
    assert [reason for reason, _ in _dropped(rig)] == [
        Outcome.DUPLICATE,
        Outcome.EMPTY,
        Outcome.EMPTY,
    ]


async def test_a_helper_back_from_unavailable_brings_its_old_sentence_which_is_not_said_again() -> (
    None
):
    # Home Assistant reloading its helpers takes one through `unavailable` and then RESTORES its
    # value. That is the old sentence coming back, not somebody saying it again.
    rig = build_node_rig()

    async with pulling(rig):
        await rig.say(WASHING)
        await rig.say("unavailable")
        await rig.say(WASHING)

    assert await _texts(rig) == [WASHING]
    assert [reason for reason, _ in _dropped(rig)] == [Outcome.EMPTY, Outcome.BASELINE]


async def test_a_helper_that_has_only_just_appeared_sets_its_baseline_and_says_nothing() -> None:
    rig = build_node_rig()
    second = EntityRef("input_text", "input_text", "elm-second-notice")
    _only_the_kitchen_lists(rig, AnnounceSource(second))
    restored = make_entity(
        "input_text.second_notice", platform="input_text", unique_id="elm-second-notice"
    )

    async with pulling(rig):
        rig.view.replace(None)
        rig.house.appear(restored, "Left over from before the restart.")
        rig.view.replace(snapshot_of(rig.house, rig.clock))
        rig.house.set_state(
            restored.entity_id, "Left over from before the restart.", icon="mdi:bell"
        )
        await rig.say("Dinner is ready.", restored.entity_id)

    assert await _texts(rig) == ["Dinner is ready."]
    assert [reason for reason, _ in _dropped(rig)] == [Outcome.BASELINE, Outcome.DUPLICATE]


async def test_a_change_seen_while_the_house_is_loading_belongs_to_that_loads_baseline() -> None:
    rig = build_node_rig()

    async with pulling(rig):
        rig.view.replace(None)
        await rig.say("Said while the mirror was reloading.")
        rig.view.replace(snapshot_of(rig.house, rig.clock))
        await rig.say(WASHING)

    assert await _texts(rig) == [WASHING]
    assert _dropped(rig) == [(Outcome.HOUSE_NOT_SYNCED, None)]


async def test_control_characters_and_line_breaks_are_flattened_and_the_cap_applies() -> None:
    rig = build_node_rig()

    async with pulling(rig):
        await rig.say("The washing\r\n\tmachine\x00 has\u2028finished\x1b.\x07 \ud800")
        await rig.say("la " * 200)

    flattened, capped = await _texts(rig)
    assert flattened == WASHING
    assert capped == ("la " * 100).strip()
    assert len("la " * 100) == MAX_ANNOUNCEMENT_LENGTH


async def test_an_item_is_tainted_unless_the_owner_vouched_for_the_helper() -> None:
    rig = build_node_rig()
    by_default = (await _said_to_the_kitchen(rig, AnnounceSource(HOUSE_NOTICE)))[0]
    vouched = AnnounceSource(HOUSE_NOTICE, OutboxPriority.HIGH, tainted=False)

    rig = build_node_rig()
    (item,) = await _said_to_the_kitchen(rig, vouched)

    assert (by_default.tainted, by_default.priority) == (True, OutboxPriority.NORMAL)
    assert (item.tainted, item.priority) == (False, OutboxPriority.HIGH)
    assert item.to_wire()["tainted"] is False, "what the node reads carries it"
    (record,) = rig.audit.records
    assert (record.tainted, record.priority) == (False, OutboxPriority.HIGH)


async def _said_to_the_kitchen(rig: NodeRig, source: AnnounceSource) -> list[OutboxItem]:
    _only_the_kitchen_lists(rig, source)
    async with pulling(rig):
        await rig.say(WASHING)
    return await rig.waiting()


async def test_a_client_over_its_announcement_rate_is_skipped_and_that_is_counted() -> None:
    rig = build_node_rig()
    rig.limiter.empty = {RateBucket.ANNOUNCE}

    async with pulling(rig):
        await rig.say(WASHING)

    assert await _texts(rig, KITCHEN) == await _texts(rig, LOUNGE) == []
    assert _dropped(rig) == [(Outcome.RATE_LIMITED, KITCHEN), (Outcome.RATE_LIMITED, LOUNGE)]
    assert (_counted(rig, Outcome.RATE_LIMITED), rig.audit.records, rig.cue.cues) == (2, [], [])
    (pulled,) = rig.telemetry.events_named(LogEvent.ANNOUNCE_PULLED)
    assert pulled.fields["clients"] == 0


async def test_a_full_outbox_drops_the_sentence_for_that_node_alone() -> None:
    rig = build_node_rig()
    for _ in range(MAX_OUTBOX_DEPTH):
        await rig.queue.enqueue(AnnouncementDraft(KITCHEN, "Already waiting."))

    async with pulling(rig):
        await rig.say(WASHING)

    assert WASHING not in await _texts(rig, KITCHEN)
    assert await _texts(rig, LOUNGE) == [WASHING]
    assert _dropped(rig) == [(Outcome.OUTBOX_FULL, KITCHEN)]
    assert rig.cue.cues == [rig.queue.uri_for(LOUNGE)]


async def test_a_store_that_fails_reports_itself_and_nothing_is_cued_or_recorded() -> None:
    rig = build_node_rig()
    rig.queue.failing = True

    async with pulling(rig):
        await rig.say(WASHING)

    assert [reason for reason, _ in _dropped(rig)] == [Outcome.STORE_FAILED, Outcome.STORE_FAILED]
    assert rig.telemetry.events_named(LogEvent.OUTBOX_STORE_FAILED) == [], "not said twice"
    assert (rig.cue.cues, rig.audit.records) == ([], [])


async def test_a_queue_that_hangs_is_given_up_on_and_said_because_it_may_be_heard() -> None:
    clock = FakeClock()
    rig = build_node_rig(queue=QueuesThenHangs(clock, SequentialIdSource("item")), clock=clock)
    _only_the_kitchen_lists(rig, AnnounceSource(HOUSE_NOTICE))

    async with pulling(rig):
        await rig.say(WASHING)
        await clock.advance(9.9)  # literal seconds: the documented bound is ten
        assert _dropped(rig) == []
        await clock.advance(0.1)

    assert await _texts(rig) == [WASHING], "this double queues before it hangs"
    assert (rig.cue.cues, rig.audit.records) == ([], []), "no item is known, so none is recorded"
    (stuck,) = rig.telemetry.events_named(LogEvent.OUTBOX_STORE_FAILED)
    assert stuck.level is LogLevel.ERROR
    assert dict(stuck.fields) == {"operation": StoreOperation.PUT, "error_type": "TimeoutError"}
    assert _dropped(rig) == [(Outcome.STORE_FAILED, KITCHEN)]


async def test_a_held_queue_is_abandoned_and_the_pull_goes_on_to_the_next_change() -> None:
    clock = FakeClock()
    queue = HeldQueue(clock)
    rig = build_node_rig(queue=queue, clock=clock)
    _only_the_kitchen_lists(rig, AnnounceSource(HOUSE_NOTICE))

    async with pulling(rig):
        queue.gate.shut = True
        await rig.say("Lost to a stuck disk.")
        await clock.advance(10)
        queue.gate.shut = False
        await rig.say(WASHING)

    assert queue.gate.abandoned == 1, "the abandoned write was left running"
    assert await _texts(rig) == [WASHING]


async def test_a_hung_cue_costs_two_seconds_and_a_failing_audit_trail_costs_nothing() -> None:
    cue = HeldCue()
    rig = build_node_rig(cue=cue)
    _only_the_kitchen_lists(rig, AnnounceSource(HOUSE_NOTICE))
    cue.gate.shut = True
    rig.audit.failing = True

    async with pulling(rig) as pull:
        await rig.say(WASHING)
        assert _counted(rig, Outcome.QUEUED) == 0, "still waiting for the cue to leave"
        await rig.clock.advance(2)  # literal seconds: the documented bound is two
        assert not pull.done()

    assert await _texts(rig) == [WASHING], "queued is queued, whatever came after"
    assert (cue.gate.abandoned, _counted(rig, Outcome.QUEUED)) == (1, 1)
    assert rig.telemetry.events_named(LogEvent.AUDIT_WRITE_FAILED) == [], "the sink says so itself"


def _nobody_lists(rig: NodeRig) -> None:
    rig.clients.replace(clients_document(client_entry(voice_client("kitchen-node"), "a-test-key")))


def _the_listers_are_suspended(rig: NodeRig) -> None:
    entries = [replace(e, client=replace(e.client, suspended=True)) for e in elm_clients().entries]
    rig.clients.replace(clients_document(*entries))


def _two_entities_carry_the_reference(rig: NodeRig) -> None:
    twin = make_entity("input_text.copy", platform="input_text", unique_id=HOUSE_NOTICE.unique_id)
    rig.house.add_entity(twin, "")
    rig.view.replace(snapshot_of(rig.house, rig.clock))


def _the_helper_left_the_registry(rig: NodeRig) -> None:
    snapshot = snapshot_of(rig.house, rig.clock)
    entities = {k: v for k, v in snapshot.entities.items() if k != Elm.house_notice}
    rig.view.replace(replace(snapshot, entities=entities))


@pytest.mark.parametrize(
    "arrange",
    [
        _nobody_lists,
        _the_listers_are_suspended,
        _two_entities_carry_the_reference,
        _the_helper_left_the_registry,
    ],
)
async def test_a_change_nobody_can_be_told_of_costs_nothing_and_says_nothing(
    arrange: Callable[[NodeRig], None],
) -> None:
    rig = build_node_rig()
    other = make_entity("input_text.shopping_list", platform="input_text")
    rig.house.add_entity(other, "")
    rig.view.replace(snapshot_of(rig.house, rig.clock))
    arrange(rig)

    async with pulling(rig):
        await rig.say(WASHING)
        await rig.say("Milk, eggs.", other.entity_id)  # a helper that no client lists
        rig.house.set_state(Elm.kitchen_ceiling, "on")  # any other entity of the house
        await rig.drain()

    assert (rig.telemetry.events, rig.telemetry.metrics) == ([], [])
    assert (rig.audit.records, rig.cue.cues, rig.limiter.acquired) == ([], [], [])


async def test_nobody_lists_a_helper_so_an_unsynced_house_is_not_even_asked() -> None:
    rig = build_node_rig()
    _nobody_lists(rig)
    rig.view.replace(None)

    async with pulling(rig):
        await rig.say(WASHING)

    assert (rig.telemetry.events, rig.view.taken) == ([], 0)


async def test_changes_beyond_the_backlog_are_dropped_and_counted_and_cancelling_unsubscribes() -> (
    None
):
    rig = build_node_rig()
    _only_the_kitchen_lists(rig, AnnounceSource(HOUSE_NOTICE))

    async with pulling(rig):
        for number in range(HELPER_BACKLOG_LIMIT + 3):  # all at once: the pull gets no turn
            rig.house.set_state(Elm.house_notice, f"Sentence {number}.")
        await rig.drain(HELPER_BACKLOG_LIMIT)
    await rig.say("Said to nobody: the pull has stopped.")

    assert len(await _texts(rig)) == min(HELPER_BACKLOG_LIMIT, MAX_OUTBOX_DEPTH)
    assert _counted(rig, Outcome.BACKLOG_FULL) == 3
    assert "Said to nobody: the pull has stopped." not in await _texts(rig)
