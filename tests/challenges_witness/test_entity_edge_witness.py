"""The evidence rules of the entity-edge witness: a forged press fails closed, rule by rule."""

from __future__ import annotations

import asyncio
import math
from dataclasses import replace

import pytest

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.evidence import EventOrigin, Evidence, EvidenceKind
from haso_house.domain.ha_requests import FetchState
from haso_house.domain.house_events import StateChanged
from haso_house.domain.ids import EntityId
from haso_house.ports.ha_link import HaRequestFailedError
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_labels import EvidenceVerdict
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.ports.witness import WitnessSource
from haso_house.testing.elm_cottage import KITCHEN_BUTTON, Elm
from haso_house.witness import EntityEdgeWitness
from tests.challenges_witness.stage import KITCHEN, Kitchen, finished, kitchen

BUTTON = Elm.kitchen_button


async def _examine(room: Kitchen, event: StateChanged) -> Evidence | None:
    return await room.witness.examine(event, room.clients, room.snapshot())


def _assert_rejected_as(room: Kitchen, verdict: EvidenceVerdict) -> None:
    (line,) = room.telemetry.events_named(LogEvent.WITNESS_EVIDENCE_REJECTED)
    assert line.fields == {"evidence_kind": EvidenceKind.ENTITY_EDGE, "verdict": verdict}
    assert line.level is LogLevel.WARNING
    assert room.telemetry.total(MetricName.WITNESS_EVIDENCE) == 1
    assert room.telemetry.total(MetricName.WITNESS_EVIDENCE, verdict=verdict) == 1


async def _press_again_after(room: Kitchen, seconds: float) -> StateChanged:
    """Press, let go, rest for `seconds`, and press again: the second press is the one returned."""
    room.house.press(BUTTON)
    room.house.release(BUTTON)
    await room.clock.advance(seconds)
    return room.house.press(BUTTON)


def test_it_fits_the_witness_source_port() -> None:
    source: WitnessSource = kitchen().witness

    assert source.kind is EvidenceKind.ENTITY_EDGE


@pytest.mark.parametrize("settle_s", [9.999, 0.0, -1.0, math.inf, math.nan])
def test_a_settle_time_below_the_contracts_ten_seconds_is_rejected_at_construction(
    settle_s: float,
) -> None:
    room = kitchen()

    with pytest.raises(InvalidValueError):
        EntityEdgeWitness(room.feed, room.telemetry, settle_s=settle_s)


async def test_a_witness_built_with_no_settle_time_of_its_own_asks_for_ten_seconds() -> None:
    room = kitchen()
    as_deployed = EntityEdgeWitness(room.feed, room.telemetry)
    await room.let_the_button_settle()

    too_soon = await _press_again_after(room, 9)
    assert await as_deployed.examine(too_soon, room.clients, room.snapshot()) is None
    _assert_rejected_as(room, EvidenceVerdict.NOT_SETTLED)

    room.house.release(BUTTON)
    await room.clock.advance(10)
    settled = room.house.press(BUTTON)
    assert await as_deployed.examine(settled, room.clients, room.snapshot()) is not None


async def test_a_longer_settle_time_is_honoured() -> None:
    room = kitchen()
    patient = EntityEdgeWitness(room.feed, room.telemetry, settle_s=30.0)
    await room.clock.advance(30)

    too_soon = await _press_again_after(room, 29)
    assert await patient.examine(too_soon, room.clients, room.snapshot()) is None
    _assert_rejected_as(room, EvidenceVerdict.NOT_SETTLED)

    room.house.release(BUTTON)
    await room.clock.advance(30)
    settled = room.house.press(BUTTON)
    assert await patient.examine(settled, room.clients, room.snapshot()) is not None


async def test_a_settled_local_press_of_the_pinned_button_is_evidence_for_its_client() -> None:
    room = kitchen()
    await room.let_the_button_settle()

    evidence = await _examine(room, room.house.press(BUTTON))

    assert evidence == Evidence(
        kind=EvidenceKind.ENTITY_EDGE,
        client_id=KITCHEN,
        witness=KITCHEN_BUTTON,
        entity_id=BUTTON,
        observed_at=room.clock.now(),
        origin=EventOrigin.LOCAL,
    )
    assert room.link.asked == [FetchState(BUTTON)], "Home Assistant itself was asked"
    assert not room.telemetry.events, "accepting is the ledger's word to say, not the witness's"
    assert not room.telemetry.metrics


async def test_a_remote_origin_press_is_rejected_as_not_local() -> None:
    room = kitchen()
    await room.let_the_button_settle()

    evidence = await _examine(room, room.house.press(BUTTON, origin=EventOrigin.REMOTE))

    assert evidence is None
    _assert_rejected_as(room, EvidenceVerdict.NOT_LOCAL)


@pytest.mark.parametrize("also_wrong", ["not settled", "not an edge"])
async def test_a_remote_press_is_reported_as_not_local_whatever_else_is_wrong_with_it(
    also_wrong: str,
) -> None:
    room = kitchen()
    if also_wrong == "not an edge":
        await room.let_the_button_settle()
        room.house.press(BUTTON)
        await room.let_the_button_settle()

    forged = room.house.set_state(BUTTON, "on", origin=EventOrigin.REMOTE, battery=80)

    assert await _examine(room, forged) is None
    _assert_rejected_as(room, EvidenceVerdict.NOT_LOCAL)  # the verdict operators alert on


async def test_on_to_on_is_rejected_as_not_an_edge() -> None:
    room = kitchen()
    await room.let_the_button_settle()
    room.house.press(BUTTON)
    await room.let_the_button_settle()

    evidence = await _examine(room, room.house.set_state(BUTTON, "on", battery=80))

    assert evidence is None
    _assert_rejected_as(room, EvidenceVerdict.NOT_AN_EDGE)


async def test_unavailable_to_on_is_rejected_as_not_an_edge() -> None:
    room = kitchen()
    room.house.set_state(BUTTON, "unavailable")
    await room.let_the_button_settle()

    evidence = await _examine(room, room.house.press(BUTTON))

    assert evidence is None
    _assert_rejected_as(room, EvidenceVerdict.NOT_AN_EDGE)


async def test_a_button_that_has_just_appeared_is_rejected_as_not_an_edge() -> None:
    room = kitchen()
    await room.let_the_button_settle()
    pressed = room.house.press(BUTTON)

    evidence = await _examine(room, replace(pressed, old_state=None))

    assert evidence is None
    _assert_rejected_as(room, EvidenceVerdict.NOT_AN_EDGE)


async def test_off_for_less_than_ten_seconds_is_rejected_as_not_settled() -> None:
    room = kitchen()
    await room.let_the_button_settle()

    evidence = await _examine(room, await _press_again_after(room, 9))

    assert evidence is None
    _assert_rejected_as(room, EvidenceVerdict.NOT_SETTLED)


async def test_off_for_exactly_ten_seconds_is_settled() -> None:
    room = kitchen()
    await room.let_the_button_settle()

    assert await _examine(room, await _press_again_after(room, 10)) is not None


async def test_an_attribute_update_while_resting_does_not_restart_the_settle_time() -> None:
    room = kitchen()
    await room.clock.advance(8)
    room.house.set_state(BUTTON, "off", battery=79)
    await room.clock.advance(2)

    evidence = await _examine(room, room.house.press(BUTTON))

    assert evidence is not None, "it has BEEN off for ten seconds; only its battery level is new"


async def test_an_event_with_no_real_state_behind_it_is_rejected_as_unconfirmed() -> None:
    room = kitchen()
    await room.let_the_button_settle()
    resting = room.house.state_of(BUTTON)
    assert resting is not None
    forged = StateChanged(
        BUTTON, resting, replace(resting, state="on"), room.clock.now(), EventOrigin.LOCAL
    )

    evidence = await _examine(room, forged)

    assert evidence is None, "the event said on, the house says off"
    _assert_rejected_as(room, EvidenceVerdict.UNCONFIRMED)


async def test_a_button_home_assistant_no_longer_knows_is_rejected_as_unconfirmed() -> None:
    room = kitchen()
    await room.let_the_button_settle()
    stale_snapshot = room.snapshot()
    pressed = room.house.press(BUTTON)
    room.house.rename(BUTTON, EntityId("binary_sensor.kitchen_knob"))

    evidence = await room.witness.examine(pressed, room.clients, stale_snapshot)

    assert evidence is None
    _assert_rejected_as(room, EvidenceVerdict.UNCONFIRMED)


async def test_home_assistant_being_unreachable_is_rejected_as_unconfirmed() -> None:
    room = kitchen()
    await room.let_the_button_settle()
    pressed = room.house.press(BUTTON)
    room.link.disconnect()

    evidence = await _examine(room, pressed)

    assert evidence is None, "and it did not raise"
    _assert_rejected_as(room, EvidenceVerdict.UNCONFIRMED)


async def test_home_assistant_not_answering_in_time_is_rejected_as_unconfirmed() -> None:
    room = kitchen()
    await room.let_the_button_settle()
    room.link.hold(FetchState)
    examining = asyncio.ensure_future(_examine(room, room.house.press(BUTTON)))

    await room.clock.advance(5)

    assert await finished(examining) is None, "the feed's own time limit bounds the wait"
    _assert_rejected_as(room, EvidenceVerdict.UNCONFIRMED)


async def test_home_assistant_refusing_the_state_request_is_rejected_as_unconfirmed() -> None:
    room = kitchen()
    await room.let_the_button_settle()
    room.link.fail_next(FetchState, HaRequestFailedError("unknown_error"))

    evidence = await _examine(room, room.house.press(BUTTON))

    assert evidence is None
    _assert_rejected_as(room, EvidenceVerdict.UNCONFIRMED)
