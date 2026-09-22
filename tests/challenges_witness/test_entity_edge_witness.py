"""The entity-edge witness: the evidence rules, and whose button a pin is."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace

import pytest

from haso_house.domain import (
    DebouncedPress,
    EntityId,
    EventOrigin,
    Evidence,
    EvidenceKind,
    FetchState,
    StateChanged,
)
from haso_house.ports import (
    EvidenceVerdict,
    HaRequestFailedError,
    LogEvent,
    LogLevel,
    MetricName,
)
from haso_house.testing import KITCHEN_BUTTON, Elm, make_entity, voice_client
from tests.challenges_witness.rig import KITCHEN, Kitchen, finished, kitchen

# ------------------------------------------------------------------------------------------------
# The evidence rules of the entity-edge witness: a forged press fails closed, rule by rule.
# ------------------------------------------------------------------------------------------------

BUTTON = Elm.kitchen_button


async def _examine(room: Kitchen, event: StateChanged) -> Evidence | DebouncedPress | None:
    return await room.witness.examine(event, room.clients, room.snapshot())


def _assert_rejected_as(room: Kitchen, verdict: EvidenceVerdict) -> None:
    (line,) = room.telemetry.events_named(LogEvent.WITNESS_EVIDENCE_REJECTED)
    assert line.fields == {"evidence_kind": EvidenceKind.ENTITY_EDGE, "verdict": verdict}
    assert line.level is LogLevel.WARNING
    assert dict(line.context) == {"client_id": KITCHEN}, "the pin's owner: whose button it was"
    assert room.telemetry.total(MetricName.WITNESS_EVIDENCE) == 1
    assert room.telemetry.total(MetricName.WITNESS_EVIDENCE, verdict=verdict) == 1


async def _press_again_after(room: Kitchen, seconds: float) -> StateChanged:
    """Press, let go, rest for `seconds`, and press again: the second press is the one returned."""
    room.house.press(BUTTON)
    room.house.release(BUTTON)
    await room.clock.advance(seconds)
    return room.house.press(BUTTON)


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


async def _on_again(room: Kitchen) -> StateChanged:
    """The button is held, and reports `on` once more (a battery level came with it)."""
    await room.let_the_button_settle()
    room.house.press(BUTTON)
    await room.let_the_button_settle()
    return room.house.set_state(BUTTON, "on", battery=80)


async def _back_from_unavailable(room: Kitchen) -> StateChanged:
    """The button dropped off the network and comes back reporting `on`."""
    room.house.set_state(BUTTON, "unavailable")
    await room.let_the_button_settle()
    return room.house.press(BUTTON)


async def _just_appeared(room: Kitchen) -> StateChanged:
    """The first state Home Assistant ever had for the button is `on`: there is no state before."""
    await room.let_the_button_settle()
    return replace(room.house.press(BUTTON), old_state=None)


@pytest.mark.parametrize("turned_on", [_on_again, _back_from_unavailable, _just_appeared])
async def test_a_change_to_on_that_does_not_start_from_off_is_rejected_as_not_an_edge(
    turned_on: Callable[[Kitchen], Awaitable[StateChanged]],
) -> None:
    room = kitchen()

    evidence = await _examine(room, await turned_on(room))

    assert evidence is None
    _assert_rejected_as(room, EvidenceVerdict.NOT_AN_EDGE)


@pytest.mark.parametrize(
    ("rested_s", "debounced"),
    [
        pytest.param(0.2, True, id="a-bounce-200-ms-after-the-release"),
        pytest.param(1.9, True, id="just-inside-the-debounce"),
        pytest.param(2.0, False, id="exactly-two-seconds-counts"),
    ],
)
async def test_a_button_must_have_rested_in_off_for_two_seconds_before_its_press_counts(
    rested_s: float, debounced: bool
) -> None:
    room = kitchen()
    await room.let_the_button_settle()

    seen = await _examine(room, await _press_again_after(room, rested_s))

    if not debounced:
        assert isinstance(seen, Evidence)
        return
    # Never evidence: all it carries is whose press it was and when, for "Press once more.".
    assert seen == DebouncedPress(KITCHEN, room.clock.now())
    _assert_rejected_as(room, EvidenceVerdict.DEBOUNCED)


async def test_the_debounce_is_the_last_rule_so_a_forged_bounce_is_never_a_press_to_repeat() -> (
    None
):
    room = kitchen()
    await room.let_the_button_settle()
    room.house.press(BUTTON)
    resting = room.house.release(BUTTON).new_state
    assert resting is not None
    await room.clock.advance(0.2)
    forged = StateChanged(
        BUTTON, resting, replace(resting, state="on"), room.clock.now(), EventOrigin.LOCAL
    )

    assert await _examine(room, forged) is None, "the house says off: nobody is asked to press"
    _assert_rejected_as(room, EvidenceVerdict.UNCONFIRMED)


async def test_an_attribute_update_while_resting_does_not_restart_the_debounce() -> None:
    room = kitchen()
    await room.clock.advance(1.5)
    room.house.set_state(BUTTON, "off", battery=79)
    await room.clock.advance(0.5)

    evidence = await _examine(room, room.house.press(BUTTON))

    assert isinstance(evidence, Evidence), (
        "it has BEEN off for two seconds; only its battery is new"
    )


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


def _unreachable(room: Kitchen) -> None:
    room.link.disconnect()


def _refusing_the_request(room: Kitchen) -> None:
    room.link.fail_next(FetchState, HaRequestFailedError("unknown_error"))


@pytest.mark.parametrize("home_assistant_is", [_unreachable, _refusing_the_request])
async def test_a_live_state_home_assistant_cannot_give_is_rejected_as_unconfirmed(
    home_assistant_is: Callable[[Kitchen], None],
) -> None:
    room = kitchen()
    await room.let_the_button_settle()
    pressed = room.house.press(BUTTON)
    home_assistant_is(room)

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


# ------------------------------------------------------------------------------------------------
# Whose button is it? The pin is a platform and a unique id, and anything unclear is nobody's.
# ------------------------------------------------------------------------------------------------


def _assert_silent(room: Kitchen) -> None:
    assert not room.link.asked, "Home Assistant was not even asked"
    assert not room.telemetry.events
    assert not room.telemetry.metrics


async def test_an_entity_that_shares_only_the_entity_id_of_a_pin_is_ignored() -> None:
    room = kitchen()
    await room.let_the_button_settle()
    impostor = make_entity(BUTTON, area="kitchen", platform="demo", unique_id="impostor")
    snapshot = room.snapshot()
    snapshot = replace(snapshot, entities={**snapshot.entities, BUTTON: impostor})

    evidence = await room.witness.examine(room.house.press(BUTTON), room.clients, snapshot)

    assert evidence is None, "the pin is a platform and a unique id, never an entity id"
    _assert_silent(room)


async def test_the_pin_survives_a_rename() -> None:
    room = kitchen()
    renamed = EntityId("binary_sensor.kitchen_knob")
    room.house.rename(BUTTON, renamed)
    await room.let_the_button_settle()

    evidence = await _examine(room, room.house.press(renamed))

    assert isinstance(evidence, Evidence)
    assert (evidence.client_id, evidence.witness, evidence.entity_id) == (
        KITCHEN,
        KITCHEN_BUTTON,
        renamed,
    )


async def test_changes_on_entities_that_are_nobodys_pin_are_ignored_silently() -> None:
    room = kitchen()
    await room.let_the_button_settle()
    lounge_button = EntityId("binary_sensor.lounge_confirm_button")

    for event in (
        room.house.set_state(Elm.kitchen_ceiling, "on"),
        room.house.press(lounge_button),
        room.house.press(lounge_button, origin=EventOrigin.REMOTE),
    ):
        assert await _examine(room, event) is None

    _assert_silent(room)


async def test_an_entity_the_snapshot_does_not_know_is_ignored_silently() -> None:
    room = kitchen()
    await room.let_the_button_settle()
    snapshot = room.snapshot()
    snapshot = replace(
        snapshot, entities={k: v for k, v in snapshot.entities.items() if k != BUTTON}
    )

    assert await room.witness.examine(room.house.press(BUTTON), room.clients, snapshot) is None
    _assert_silent(room)


async def test_a_release_is_no_press_and_is_ignored_silently() -> None:
    room = kitchen()
    await room.let_the_button_settle()
    room.house.press(BUTTON)

    assert await _examine(room, room.house.release(BUTTON)) is None
    assert await _examine(room, room.house.set_state(BUTTON, "unavailable")) is None

    _assert_silent(room)


async def test_a_pin_claimed_by_two_clients_confirms_for_neither() -> None:
    room = kitchen()
    await room.let_the_button_settle()
    twin = voice_client("study-node", area="study", witness_pin=KITCHEN_BUTTON)

    evidence = await room.witness.examine(
        room.house.press(BUTTON), (*room.clients, twin), room.snapshot()
    )

    assert evidence is None, "the clients document refuses a shared pin; so does the witness"
    _assert_silent(room)


async def test_a_pin_that_two_entities_carry_confirms_nothing() -> None:
    room = kitchen()
    await room.let_the_button_settle()
    double = make_entity(
        "binary_sensor.kitchen_button_twin",
        area="kitchen",
        platform=KITCHEN_BUTTON.platform,
        unique_id=KITCHEN_BUTTON.unique_id,
    )
    snapshot = room.snapshot()
    snapshot = replace(snapshot, entities={**snapshot.entities, double.entity_id: double})
    assert snapshot.by_ref(KITCHEN_BUTTON) is None, "the mirror is corrupt: the pin is ambiguous"

    evidence = await room.witness.examine(room.house.press(BUTTON), room.clients, snapshot)

    assert evidence is None, "a pin that does not resolve to exactly one entity fails closed"
    _assert_silent(room)
