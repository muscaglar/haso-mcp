"""What a stolen key can do: every (entity, service) the engine APPROVES with no confirmation.

The reviewable reach list is generated elsewhere, from `explain`. This asks `evaluate` itself, by
brute force over every entity of Elm Cottage and every action kind, as a clean and attended turn,
and pins the answer. Anything that widens it has to change this test, in plain sight.
"""

from __future__ import annotations

from haso_house.domain.actions import ActionKind
from haso_house.domain.clients import Client
from haso_house.domain.decisions import Approved, EntityAction
from haso_house.testing.elm_cottage import kitchen_node, lounge_node
from tests.policy_engine.bench import Bench, propose, routine

K = ActionKind
PROBE_VALUES: dict[ActionKind, float | str] = {
    K.SET_BRIGHTNESS: 50.0,
    K.SET_TEMPERATURE: 20.0,
    K.SET_HVAC_MODE: "heat",
    K.SET_VOLUME: 20.0,
    K.SET_POSITION: 50.0,
}
LIGHT = {"light.turn_on", "light.turn_off"}
MEDIA = {
    "media_player.media_play",
    "media_player.media_pause",
    "media_player.media_stop",
    "media_player.media_next_track",
    "media_player.media_previous_track",
    "media_player.volume_set",
    "media_player.volume_mute",
}


def reach_of(client: Client, bench: Bench) -> dict[str, set[str]]:
    """Every service each entity gets from `client`'s key alone, asked one entity at a time."""
    reach: dict[str, set[str]] = {}
    for entity in bench.snapshot.entities.values():
        for kind in ActionKind:
            work = EntityAction(kind, (entity,), PROBE_VALUES.get(kind))
            decision = bench.evaluate(propose(client, work))
            if isinstance(decision, Approved):
                services = {call.service.dotted for call in decision.action.calls}
                reach.setdefault(entity.entity_id, set()).update(services)
    for routine_id in ("goodnight", "welcome_home"):
        decision = bench.evaluate(propose(client, routine(routine_id)))
        if isinstance(decision, Approved):
            (call,) = decision.action.calls
            reach.setdefault(call.entity_ids[0], set()).add(call.service.dotted)
    return reach


def test_the_reach_of_the_kitchen_nodes_key_is_its_room_the_shared_light_and_goodnight() -> None:
    assert reach_of(kitchen_node(), Bench.build()) == {
        "light.kitchen_ceiling": LIGHT,
        "light.kitchen_counter": LIGHT,
        "light.kitchen_table": LIGHT,
        "light.hallway_ceiling": LIGHT,
        "scene.kitchen_cooking": {"scene.turn_on"},
        "media_player.kitchen_speaker": MEDIA,
        "script.goodnight": {"script.turn_on"},
    }


def test_the_reach_of_the_lounge_nodes_key_stops_at_the_blind_and_at_the_heating_mode() -> None:
    assert reach_of(lounge_node(), Bench.build()) == {
        "light.lounge_ceiling": LIGHT,
        "light.lounge_lamp": LIGHT,
        "light.lounge_shelf": LIGHT,
        "scene.lounge_movie": {"scene.turn_on"},
        "media_player.lounge_tv": MEDIA,
        "climate.lounge_thermostat": {"climate.set_temperature"},
        "script.goodnight": {"script.turn_on"},
    }
