from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain.entities import Area, Entity, EntityRef
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import AreaId, EntityId, HaConnectionId
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.testing.builders import make_entity, make_state
from haso_house.testing.fake_clock import ELM_EPOCH

CEILING = make_entity("light.kitchen_ceiling", area="kitchen", platform="hue", supported_features=5)
COUNTER = make_entity("light.kitchen_counter", area="kitchen")
LAMP = make_entity("light.lounge_lamp", area="lounge")


def _snapshot() -> HouseSnapshot:
    return HouseSnapshot.build(
        entities=[LAMP, COUNTER, CEILING],
        areas=[Area(AreaId("kitchen"), "Kitchen")],
        states=[make_state("light.kitchen_ceiling", "on", brightness=128)],
        synced_at=ELM_EPOCH,
        connection_id=HaConnectionId("connection-1"),
    )


def test_an_entity_knows_its_domain_and_its_features() -> None:
    assert CEILING.domain == "light"
    assert CEILING.supports(4)
    assert CEILING.supports(5)
    assert not CEILING.supports(2)


@pytest.mark.parametrize(
    ("state", "available"), [("on", True), ("unavailable", False), ("unknown", False)]
)
def test_unavailable_and_unknown_mean_the_device_is_not_answering(
    state: str, available: bool
) -> None:
    assert make_state("light.kitchen_ceiling", state).is_available is available


def test_a_snapshot_finds_entities_and_states_by_id() -> None:
    snapshot = _snapshot()

    assert snapshot.entity(EntityId("light.lounge_lamp")) is LAMP
    assert snapshot.entity(EntityId("light.attic")) is None
    assert snapshot.state(EntityId("light.lounge_lamp")) is None
    found = snapshot.state(EntityId("light.kitchen_ceiling"))
    assert found is not None
    assert found.attributes["brightness"] == 128
    assert snapshot.generation == 1


def test_a_reference_by_domain_platform_and_unique_id_survives_a_rename() -> None:
    renamed = replace(CEILING, entity_id=EntityId("light.kitchen_main"))
    snapshot = replace(_snapshot(), entities={renamed.entity_id: renamed})

    assert snapshot.by_ref(EntityRef("light", "hue", "elm-kitchen-ceiling")) is renamed
    assert snapshot.by_ref(EntityRef("light", "hue", "elm-attic")) is None


def test_a_unique_id_shared_across_domains_never_resolves_to_the_wrong_entity() -> None:
    # One relay, two entities, one unique id: common in real integrations.
    relay = make_entity("light.porch_relay", platform="shelly", unique_id="relay-7")
    power = make_entity("sensor.porch_relay_power", platform="shelly", unique_id="relay-7")
    snapshot = replace(_snapshot(), entities={e.entity_id: e for e in (power, relay)})

    assert snapshot.by_ref(EntityRef("light", "shelly", "relay-7")) is relay
    assert snapshot.by_ref(EntityRef("sensor", "shelly", "relay-7")) is power
    assert snapshot.by_ref(EntityRef("switch", "shelly", "relay-7")) is None


def test_an_ambiguous_reference_fails_closed() -> None:
    twin = replace(CEILING, entity_id=EntityId("light.kitchen_twin"))
    snapshot = replace(_snapshot(), entities={e.entity_id: e for e in (CEILING, twin)})

    assert snapshot.by_ref(CEILING.ref) is None


def test_an_entity_cannot_carry_a_reference_of_another_domain() -> None:
    with pytest.raises(InvalidValueError):
        Entity(EntityId("light.kitchen_ceiling"), EntityRef("sensor", "hue", "x"), "Ceiling")


def test_an_entity_may_belong_to_a_device() -> None:
    speaker = make_entity("media_player.kitchen_speaker", device_id="device-1")

    assert speaker.device_id == "device-1"
    assert CEILING.device_id is None


def test_entities_of_an_area_come_back_sorted_by_id() -> None:
    ids = [entity.entity_id for entity in _snapshot().entities_in(AreaId("kitchen"))]

    assert ids == ["light.kitchen_ceiling", "light.kitchen_counter"]


def test_replacing_a_state_gives_a_new_snapshot_and_leaves_the_old_one_alone() -> None:
    before = _snapshot()

    after = before.with_state(make_state("light.lounge_lamp", "on"))

    assert before.state(EntityId("light.lounge_lamp")) is None
    lamp = after.state(EntityId("light.lounge_lamp"))
    assert lamp is not None
    assert lamp.state == "on"
    assert after.entities is before.entities


def test_a_snapshot_cannot_be_edited_in_place() -> None:
    with pytest.raises(TypeError):
        _snapshot().entities[EntityId("light.attic")] = LAMP  # type: ignore[index]  # the test
