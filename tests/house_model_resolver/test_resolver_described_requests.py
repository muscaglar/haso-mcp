"""A DESCRIBED request (a name, a room) means what the requested action can act on.

At home no device is one entity: the kitchen counter light of Elm Cottage is a plug shown as a
light, so its name is shared by a `switch` twin, and its room also holds the plug's sensors, its
firmware `update` and its restart `button`. None of those is what "the kitchen" means.
"""

from __future__ import annotations

import pytest

from haso_house.domain import (
    ALL_AREAS,
    ActionKind,
    EntityId,
    HouseService,
    Resolution,
    ResolutionStatus,
    TargetSelector,
)
from haso_house.resolver import TargetResolver
from haso_house.service_table import plan_service
from haso_house.testing import Elm, FakeClock, RecordingTelemetry, elm_snapshot, kitchen_node

SNAPSHOT = elm_snapshot(FakeClock())
KITCHEN_LIGHTS = (
    Elm.kitchen_ceiling,
    Elm.kitchen_counter,
    EntityId("light.kitchen_table"),
)
COOKING = EntityId("scene.kitchen_cooking")
A_VALUE_THAT_FITS: dict[ActionKind, float | str] = {
    ActionKind.SET_BRIGHTNESS: 50.0,
    ActionKind.SET_TEMPERATURE: 20.0,
    ActionKind.SET_HVAC_MODE: "heat",
    ActionKind.SET_VOLUME: 20.0,
    ActionKind.SET_POSITION: 50.0,
}


def _resolve(selector: TargetSelector, kind: ActionKind | None) -> Resolution:
    resolver = TargetResolver(FakeClock(), RecordingTelemetry())
    return resolver.resolve(selector, kitchen_node(), SNAPSHOT, kind=kind)


def test_the_kitchen_holds_far_more_than_its_lights() -> None:
    everything = _resolve(TargetSelector(area="kitchen"), None)

    domains = {entity.domain for entity in everything.entities}
    assert {"light", "switch", "sensor", "binary_sensor", "update", "button"} <= domains
    assert len(everything.entities) > 6, "counted as they are, they would cross the key-alone cap"


def test_a_lamp_behind_a_plug_is_meant_by_its_name_and_its_switch_twin_is_not() -> None:
    twins = _resolve(TargetSelector(name="Kitchen Counter"), None)
    assert twins.entity_ids == (Elm.kitchen_counter, Elm.kitchen_counter_plug)

    switched_on = _resolve(TargetSelector(name="Kitchen Counter"), ActionKind.TURN_ON)

    assert switched_on.status is ResolutionStatus.MATCHED
    assert switched_on.entity_ids == (Elm.kitchen_counter,)


@pytest.mark.parametrize("kind", [ActionKind.TURN_OFF, ActionKind.TURN_ON])
def test_switching_the_kitchen_means_its_lights_and_nothing_else(kind: ActionKind) -> None:
    for selector in (TargetSelector(area="kitchen"), TargetSelector(area="Kitchen")):
        assert _resolve(selector, kind).entity_ids == KITCHEN_LIGHTS, (
            "no firmware entity, no twin, and never a scene that nobody named"
        )


def test_a_scene_is_meant_by_its_name_or_by_its_domain_only() -> None:
    by_name = _resolve(TargetSelector(name="Kitchen Cooking"), ActionKind.TURN_ON)
    by_domain = _resolve(TargetSelector(domain="scene"), ActionKind.TURN_ON)

    assert by_name.entity_ids == (COOKING,)
    assert by_domain.entity_ids == (COOKING,)


def test_each_action_means_the_things_of_its_own_kind_in_a_room() -> None:
    lounge = TargetSelector(area="lounge")

    assert _resolve(lounge, ActionKind.SET_TEMPERATURE).entity_ids == (Elm.lounge_thermostat,)
    assert _resolve(lounge, ActionKind.OPEN).entity_ids == (Elm.lounge_blind,)
    assert _resolve(TargetSelector(area="kitchen"), ActionKind.SET_VOLUME).entity_ids == (
        Elm.kitchen_speaker,
    )


def test_what_is_written_out_stays_exactly_as_strict_as_it_was() -> None:
    # Policy must still see, and refuse, what a caller asked for in so many words.
    ids = TargetSelector((Elm.kitchen_counter_plug, Elm.kitchen_counter_firmware))
    as_a_switch = TargetSelector(name="Kitchen Counter", domain="switch")

    assert _resolve(ids, ActionKind.TURN_ON).entity_ids == ids.entity_ids
    assert _resolve(as_a_switch, ActionKind.TURN_ON).entity_ids == (Elm.kitchen_counter_plug,)


def test_a_name_the_action_cannot_act_on_at_all_is_handed_on_for_policy_to_refuse() -> None:
    # "Open the kitchen counter": nothing of that name opens. Dropping it would read as absent.
    opened = _resolve(TargetSelector(name="Kitchen Counter"), ActionKind.OPEN)

    assert opened.status is ResolutionStatus.MATCHED
    assert opened.entity_ids == (Elm.kitchen_counter, Elm.kitchen_counter_plug)


@pytest.mark.parametrize("kind", list(ActionKind))
def test_what_an_action_means_is_exactly_what_the_service_table_has_a_row_for(
    kind: ActionKind,
) -> None:
    # Whatever the table can plan for a kind is what a description means; the resolver only
    # NARROWS by it, and the policy engine still asks the table about every entity left.
    every_domain = sorted({service.domain for service in HouseService} | {"switch", "sensor"})
    in_the_table = {
        domain
        for domain in every_domain
        if plan_service(kind, domain, A_VALUE_THAT_FITS.get(kind), None) is not None
    }
    in_the_house = {entity.domain for entity in SNAPSHOT.entities.values()}

    meant = _resolve(TargetSelector(area=ALL_AREAS), kind).entities

    assert {entity.domain for entity in meant} == (in_the_table - {"scene"}) & in_the_house
