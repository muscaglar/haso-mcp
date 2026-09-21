"""`readable`: the read scope. Deny by default, and never a NEVER entity."""

from __future__ import annotations

from haso_house.domain.ids import AreaId, EntityId
from haso_house.testing.builders import automation_client, operator_client, voice_client
from haso_house.testing.elm_cottage import Elm, kitchen_node, lounge_node
from tests.policy_engine.bench import Bench


def readable_ids(bench: Bench, *, by: str) -> list[EntityId]:
    clients = {"kitchen": kitchen_node(), "lounge": lounge_node()}
    everything = sorted(bench.snapshot.entities.values(), key=lambda entity: entity.entity_id)
    return [entity.entity_id for entity in bench.engine.readable(clients[by], everything)]


def test_a_client_reads_its_own_room_its_shared_set_and_its_witness_scope() -> None:
    ids = readable_ids(Bench.build(), by="kitchen")

    assert Elm.kitchen_ceiling in ids  # its own room
    assert Elm.kitchen_temperature in ids  # a sensor is readable although nothing can act on it
    assert Elm.hallway_ceiling in ids  # the shared set
    assert Elm.lounge_thermostat in ids  # the witness scope
    assert ids == sorted(ids), "the order of the entities handed in is kept"


def test_everything_else_is_denied_by_default() -> None:
    ids = readable_ids(Bench.build(), by="kitchen")

    assert "light.bedroom_lamp" not in ids  # another room
    assert "sensor.outdoor_temperature" not in ids  # no area at all
    assert Elm.goodnight not in ids
    assert readable_ids(Bench.build(), by="lounge") == [
        "binary_sensor.lounge_confirm_button",
        "climate.lounge_thermostat",
        "cover.lounge_blind",
        "light.lounge_ceiling",
        "light.lounge_lamp",
        "light.lounge_shelf",
        "media_player.lounge_tv",
        "scene.lounge_movie",
    ]


def test_a_never_entity_is_not_readable_even_inside_the_clients_scope() -> None:
    # The hallway is in the kitchen node's witness scope; the lock, the alarm panel, the siren,
    # the doorbell button and the door release all live there.
    bench = Bench.build()
    ids = readable_ids(bench, by="kitchen")
    hallway = [entity.entity_id for entity in bench.snapshot.entities_in(AreaId("hallway"))]

    assert sorted(set(hallway) & set(ids)) == [
        Elm.hallway_ceiling,
        "light.hallway_porch",
        "vacuum.downstairs",
    ]
    assert Elm.front_door not in ids
    assert Elm.door_release not in ids


def test_a_client_with_no_reach_reads_nothing() -> None:
    bench = Bench.build()
    everything = list(bench.snapshot.entities.values())
    homeless = voice_client("spare-node", area="attic")

    for client in (operator_client(), automation_client(), homeless):
        assert bench.engine.readable(client, everything) == ()


def test_reading_emits_no_telemetry() -> None:
    bench = Bench.build()

    bench.engine.readable(kitchen_node(), list(bench.snapshot.entities.values()))

    assert (bench.telemetry.events, bench.telemetry.spans, bench.telemetry.metrics) == ([], [], [])
