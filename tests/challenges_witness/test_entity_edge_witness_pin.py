"""Whose button is it? The pin is a platform and a unique id, and anything unclear is nobody's."""

from __future__ import annotations

from dataclasses import replace

from haso_house.domain.evidence import EventOrigin, Evidence
from haso_house.domain.house_events import StateChanged
from haso_house.domain.ids import EntityId
from haso_house.testing.builders import make_entity, voice_client
from haso_house.testing.elm_cottage import KITCHEN_BUTTON, Elm
from tests.challenges_witness.stage import KITCHEN, Kitchen, kitchen

BUTTON = Elm.kitchen_button


async def _examine(room: Kitchen, event: StateChanged) -> Evidence | None:
    return await room.witness.examine(event, room.clients, room.snapshot())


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

    assert evidence is not None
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
