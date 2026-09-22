"""The witness watcher: what it feeds and offers, and what it does with an event it cannot see."""

from __future__ import annotations

import asyncio

from haso_house.domain import ClientsDocument, EntityId, EvidenceKind, FetchState
from haso_house.ports import EvidenceVerdict, LogEvent, LogLevel, MetricName
from haso_house.testing import Elm, ScriptedWitnessSource
from haso_house.witness import EVENT_BACKLOG_LIMIT
from tests.challenges_witness.rig import (
    KITCHEN,
    BrokenSource,
    CountingFeed,
    Kitchen,
    OfferOnlyInbox,
    kitchen,
    press_seen,
    running,
    watch_over,
)

# ------------------------------------------------------------------------------------------------
# The witness watcher: it feeds the sources, offers what comes back, and cleans up after itself.
# ------------------------------------------------------------------------------------------------

BUTTON = Elm.kitchen_button


async def test_every_state_change_is_shown_to_every_source_and_what_comes_back_is_offered() -> None:
    room = kitchen()
    inbox = OfferOnlyInbox()
    first_press = press_seen(room.clock.now())
    second_press = press_seen(room.clock.now())
    one = ScriptedWitnessSource(None, first_press)
    other = ScriptedWitnessSource(None, second_press)

    async with running(watch_over(room, inbox, sources=[one, other])):
        light = room.house.set_state(Elm.kitchen_ceiling, "on")
        press = room.house.press(BUTTON)
        await room.clock.settle()

    assert one.examined == [light, press]
    assert other.examined == [light, press]
    assert inbox.offered == [first_press, second_press]


async def test_a_genuine_press_reaches_the_inbox_through_the_real_witness() -> None:
    room = kitchen()
    inbox = OfferOnlyInbox()

    async with running(watch_over(room, inbox)):
        await room.let_the_button_settle()
        room.house.press(BUTTON)
        await room.clock.settle()

    assert [evidence.entity_id for evidence in inbox.offered] == [BUTTON]
    assert inbox.too_soon == []


async def test_a_press_that_came_too_soon_is_handed_in_as_such_and_never_as_evidence() -> None:
    room = kitchen()
    inbox = OfferOnlyInbox()

    async with running(watch_over(room, inbox)):
        room.house.press(BUTTON)  # the button was added a moment ago: it has not rested
        pressed_at = room.clock.now()
        await room.clock.settle()

    assert inbox.offered == []
    assert [(press.client_id, press.observed_at) for press in inbox.too_soon] == [
        (KITCHEN, pressed_at)
    ]


async def test_each_event_is_judged_on_a_fresh_snapshot_so_a_rename_counts_at_once() -> None:
    room = kitchen()
    inbox = OfferOnlyInbox()
    watch = watch_over(room, inbox)
    renamed = EntityId("binary_sensor.kitchen_knob")

    async with running(watch):
        room.house.rename(BUTTON, renamed)
        watch.resync()
        await room.let_the_button_settle()
        room.house.press(renamed)
        await room.clock.settle()

    assert [evidence.entity_id for evidence in inbox.offered] == [renamed]


async def test_each_event_is_judged_against_the_current_clients_so_a_reload_counts_at_once() -> (
    None
):
    room = kitchen()
    inbox = OfferOnlyInbox()
    watch = watch_over(room, inbox)

    async with running(watch):
        watch.directory.replace(ClientsDocument(4, ()))
        await room.let_the_button_settle()
        room.house.press(BUTTON)
        await room.clock.settle()

    assert not inbox.offered, "the kitchen node was removed, so its button is nobody's pin"


async def test_cancelling_run_unsubscribes_and_leaves_nothing_behind() -> None:
    room = kitchen()
    feed = CountingFeed(room.feed)
    source = ScriptedWitnessSource()
    watch = watch_over(room, OfferOnlyInbox(), sources=[source], feed=feed)

    async with running(watch):
        assert feed.listeners == 1

    assert feed.listeners == 0
    room.house.press(BUTTON)
    await room.clock.settle()
    assert not source.examined
    assert asyncio.all_tasks() == {asyncio.current_task()}


async def test_cancelling_run_in_the_middle_of_an_examination_cleans_up_too() -> None:
    room = kitchen()
    feed = CountingFeed(room.feed)
    inbox = OfferOnlyInbox()

    async with running(watch_over(room, inbox, feed=feed)):
        await room.let_the_button_settle()
        room.link.hold(FetchState)
        room.house.press(BUTTON)
        await room.clock.settle()
        assert room.clock.sleepers == 1, "the live-state check is waiting for Home Assistant"

    assert feed.listeners == 0
    assert room.clock.sleepers == 0
    assert not inbox.offered
    assert asyncio.all_tasks() == {asyncio.current_task()}


# ------------------------------------------------------------------------------------------------
# What the witness watcher does with an event it cannot examine: it fails closed and carries on.
#
# An unsynced house, a full backlog and a source that raises each cost the one event. Only a press
# of somebody's pin that is lost this way is reported (as `unconfirmed`); ordinary sensor traffic
# never is, so that the verdict stays worth watching.
# ------------------------------------------------------------------------------------------------

NOBODYS_BUTTON = EntityId("binary_sensor.lounge_confirm_button")
"""A button like the kitchen's, in the same domain, that no client is pinned to."""


def _unconfirmed(room: Kitchen) -> float:
    return room.telemetry.total(MetricName.WITNESS_EVIDENCE, verdict=EvidenceVerdict.UNCONFIRMED)


def _rejections(room: Kitchen) -> list[dict[str, object]]:
    lines = room.telemetry.events_named(LogEvent.WITNESS_EVIDENCE_REJECTED)
    return [dict(line.fields) for line in lines]


async def test_an_event_that_arrives_while_the_house_is_unsynced_is_dropped_as_unconfirmed() -> (
    None
):
    room = kitchen()
    inbox = OfferOnlyInbox()
    watch = watch_over(room, inbox)

    async with running(watch) as task:
        await room.let_the_button_settle()
        watch.view.replace(None)
        room.house.press(BUTTON)
        await room.clock.settle()

        assert not inbox.offered
        assert _rejections(room) == [
            {"evidence_kind": None, "verdict": EvidenceVerdict.UNCONFIRMED}
        ]
        assert _unconfirmed(room) == 1
        assert not task.done(), "and the watcher carries on"

        watch.resync()
        room.house.release(BUTTON)
        await room.let_the_button_settle()
        room.house.press(BUTTON)
        await room.clock.settle()

    assert [evidence.entity_id for evidence in inbox.offered] == [BUTTON]


async def test_ordinary_chatter_while_the_house_is_unsynced_is_dropped_without_a_word() -> None:
    room = kitchen()
    watch = watch_over(room, OfferOnlyInbox())

    async with running(watch):
        await room.let_the_button_settle()
        room.house.press(BUTTON)
        await room.clock.settle()
        watch.view.replace(None)
        room.house.set_state(Elm.kitchen_ceiling, "on")
        room.house.set_state(Elm.kitchen_temperature, "21.0")
        room.house.release(BUTTON)
        await room.clock.settle()

    assert not room.telemetry.events, "no pin is a light or a sensor, and a release is no press"
    assert not room.telemetry.metrics


async def test_without_a_mirror_anything_that_could_be_a_pin_counts_as_a_lost_press() -> None:
    room = kitchen()
    watch = watch_over(room, OfferOnlyInbox())

    async with running(watch):
        watch.view.replace(None)
        room.house.press(NOBODYS_BUTTON)
        await room.clock.settle()

    assert _unconfirmed(room) == 1, "unsynced, a pin cannot be told from its like: an upper bound"


async def test_a_source_that_raises_does_not_stop_the_watcher() -> None:
    room = kitchen()
    inbox = OfferOnlyInbox()
    press = press_seen(room.clock.now())
    healthy = ScriptedWitnessSource(None, None, press)

    async with running(watch_over(room, inbox, sources=[BrokenSource(), healthy])) as task:
        shown = [
            room.house.set_state(Elm.kitchen_ceiling, "on"),
            room.house.press(NOBODYS_BUTTON),
            room.house.press(BUTTON),
        ]
        await room.clock.settle()

        assert not task.done()

    assert healthy.examined == shown, "the next source and the next event still ran"
    assert inbox.offered == [press]
    failures = room.telemetry.events_named(LogEvent.WITNESS_SOURCE_FAILED)
    assert [(line.level, dict(line.fields)) for line in failures] == [
        (LogLevel.ERROR, {"error_type": "RuntimeError", "evidence_kind": EvidenceKind.ENTITY_EDGE})
    ] * 3, "a bug is reported as a bug, with its type, for every event it cost"
    assert (_rejections(room), _unconfirmed(room)) == ([], 0)


async def test_a_backlog_that_overflows_drops_events_instead_of_growing() -> None:
    room = kitchen()
    inbox = OfferOnlyInbox()

    async with running(watch_over(room, inbox)) as task:
        await room.let_the_button_settle()
        room.link.hold(FetchState)
        room.house.press(BUTTON)
        await room.clock.settle()
        for count in range(EVENT_BACKLOG_LIMIT):
            room.house.set_state(Elm.kitchen_ceiling, "on" if count % 2 == 0 else "off")
        assert _unconfirmed(room) == 0, "the backlog is full now, and nothing was lost yet"

        room.house.set_state(Elm.kitchen_ceiling, "on")
        room.house.press(NOBODYS_BUTTON)
        room.house.release(BUTTON)
        assert _unconfirmed(room) == 0, "what did not fit was dropped; none of it was a pin's press"

        room.house.press(BUTTON)
        assert _rejections(room) == [
            {"evidence_kind": None, "verdict": EvidenceVerdict.UNCONFIRMED}
        ], "a press of the kitchen's pin did not fit either, and that one is reported"

        room.link.release(FetchState)
        await room.clock.settle()
        assert not task.done()

    assert [evidence.entity_id for evidence in inbox.offered] == [BUTTON]
    assert _unconfirmed(room) == 1, "the backlog itself was worked off quietly"
