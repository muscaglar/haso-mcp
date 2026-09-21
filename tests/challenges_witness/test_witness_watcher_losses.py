"""What the witness watcher does with an event it cannot examine: it fails closed and carries on.

An unsynced house, a full backlog and a source that raises each cost the one event. Only a press
of somebody's pin that is lost this way is reported (as `unconfirmed`); ordinary sensor traffic
never is, so that the verdict stays worth watching.
"""

from __future__ import annotations

from haso_house.domain.evidence import EvidenceKind
from haso_house.domain.ha_requests import FetchState
from haso_house.domain.ids import EntityId
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import EvidenceVerdict
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.elm_cottage import Elm
from haso_house.testing.fake_challenge_ledger import ScriptedWitnessSource
from haso_house.witness import EVENT_BACKLOG_LIMIT
from tests.challenges_witness.doubles import BrokenSource, OfferOnlyInbox
from tests.challenges_witness.stage import Kitchen, kitchen, press_seen, running, watch_over

BUTTON = Elm.kitchen_button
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
    assert _rejections(room) == [
        {"evidence_kind": EvidenceKind.ENTITY_EDGE, "verdict": EvidenceVerdict.UNCONFIRMED}
    ], "only the press of a pin was a press that was lost; the rest is nobody's pin"
    assert _unconfirmed(room) == 1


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
