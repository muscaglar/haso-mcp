"""Where every field of an `Entity` comes from, and what happens when a source is missing."""

from __future__ import annotations

from typing import Any

import pytest

from haso_house.domain import Entity, EntityRef, FetchRegistries, HouseRegistries
from haso_house.ha.commands import HaDecodeError, decode, encode, follow_up
from haso_house.ha.commands.requests import ENTRIES_PER_FRAME
from tests.ha_link.harness import area_row, device_row, entity_row, extended_entry, state_json

BLIND = "cover.lounge_blind"


def merged(
    entities: list[dict[str, Any]],
    *,
    devices: list[dict[str, Any]] | None = None,
    areas: list[dict[str, Any]] | None = None,
    states: list[dict[str, Any]] | None = None,
    extended: list[dict[str, Any]] | None = None,
) -> HouseRegistries:
    entries = {entry["entity_id"]: entry for entry in extended or []}
    return decode(FetchRegistries(), [entities, devices or [], areas or [], states or [], entries])


def only_entity(*args: Any, **kwargs: Any) -> Entity:
    (entity,) = merged(*args, **kwargs).entities
    return entity


def without(row: dict[str, Any], key: str) -> dict[str, Any]:
    return {name: value for name, value in row.items() if name != key}


def test_the_registries_are_asked_for_in_four_frames_that_a_non_administrator_may_send() -> None:
    assert [frame["type"] for frame in encode(FetchRegistries())] == [
        "config/entity_registry/list",
        "config/device_registry/list",
        "config/area_registry/list",
        "get_states",
    ]


def test_the_extended_entries_are_asked_for_by_id_once_the_list_is_in() -> None:
    rows = [entity_row("light.kitchen_ceiling"), entity_row("light.kitchen_counter")]

    assert follow_up(FetchRegistries(), [rows, [], [], []]) == (
        {
            "type": "config/entity_registry/get_entries",
            "entity_ids": ["light.kitchen_ceiling", "light.kitchen_counter"],
        },
    )


def test_a_big_house_is_read_in_chunks_and_disabled_entities_are_not_asked_about() -> None:
    rows = [entity_row(f"sensor.elm_{number}") for number in range(ENTRIES_PER_FRAME + 5)]
    rows.append(entity_row("sensor.elm_disabled", disabled_by="user"))

    frames = follow_up(FetchRegistries(), [rows, [], [], []])

    asked: list[Any] = [frame["entity_ids"] for frame in frames]
    assert [len(ids) for ids in asked] == [ENTRIES_PER_FRAME, 5]
    assert all("sensor.elm_disabled" not in ids for ids in asked)


def test_identity_is_domain_platform_and_unique_id_and_the_device_is_carried() -> None:
    row = entity_row(
        BLIND, platform="somfy", unique_id="elm-lounge-blind", device_id="device-blind"
    )

    entity = only_entity([row], devices=[device_row("device-blind")])

    assert entity.entity_id == BLIND
    assert entity.ref == EntityRef("cover", "somfy", "elm-lounge-blind")
    assert entity.device_id == "device-blind"


def test_a_numeric_unique_id_is_kept_as_text_so_that_a_pin_still_matches() -> None:
    assert only_entity([entity_row(BLIND, unique_id=4711)]).ref.unique_id == "4711"


def test_the_area_is_the_entitys_own_before_its_devices() -> None:
    devices = [device_row("device-blind", area_id="lounge")]
    inherited = entity_row(BLIND, device_id="device-blind")
    own = entity_row(BLIND, device_id="device-blind", area_id="study")

    assert only_entity([inherited], devices=devices).area_id == "lounge"
    assert only_entity([own], devices=devices).area_id == "study"
    assert only_entity([entity_row(BLIND)]).area_id is None


def test_labels_are_the_entitys_plus_the_devices() -> None:
    devices = [device_row("device-rack", labels=["critical_power"])]
    row = entity_row("switch.server_rack", device_id="device-rack", labels=["haso_witness"])

    entity = only_entity([row], devices=devices)

    assert entity.labels == {"critical_power", "haso_witness"}


def test_a_label_on_the_device_alone_still_reaches_the_entity() -> None:
    # The NEVER list refuses anything labelled critical_power; a label set on the DEVICE must not
    # be a way around it.
    devices = [device_row("device-rack", labels=["critical_power"])]
    row = entity_row("switch.server_rack", device_id="device-rack")

    assert only_entity([row], devices=devices).labels == {"critical_power"}


def test_disabled_entities_are_dropped() -> None:
    rows = [
        entity_row("light.kitchen_ceiling"),
        entity_row("light.kitchen_old", disabled_by="user"),
        entity_row("light.kitchen_spare", disabled_by="device"),
    ]

    assert [entity.entity_id for entity in merged(rows).entities] == ["light.kitchen_ceiling"]


def test_aliases_come_from_the_extended_entry() -> None:
    extended = [extended_entry(BLIND, aliases=["the big blind", None, "lounge shade"])]

    assert only_entity([entity_row(BLIND)], extended=extended).aliases == (
        "the big blind",
        "lounge shade",
    )


def test_device_class_is_the_owners_override_then_the_integrations_then_the_states() -> None:
    state = [state_json(BLIND, "open", device_class="shade")]
    override = [extended_entry(BLIND, device_class="curtain", original_device_class="blind")]
    original = [extended_entry(BLIND, original_device_class="blind")]
    neither = [extended_entry(BLIND)]

    assert (
        only_entity([entity_row(BLIND)], states=state, extended=override).device_class == "curtain"
    )
    assert only_entity([entity_row(BLIND)], states=state, extended=original).device_class == "blind"
    assert only_entity([entity_row(BLIND)], states=state, extended=neither).device_class == "shade"


def test_supported_features_and_the_fallback_name_come_from_the_state() -> None:
    state = [state_json(BLIND, "open", supported_features=15, friendly_name="Lounge Blind")]
    named_by_owner = entity_row(BLIND, name="The Big Blind", original_name="Blind")
    named_by_integration = entity_row(BLIND, original_name="Blind")

    assert only_entity([named_by_owner], states=state).name == "The Big Blind"
    assert only_entity([named_by_integration], states=state).name == "Lounge Blind"
    assert only_entity([named_by_integration], states=state).supported_features == 15


def test_an_entity_with_no_state_has_no_features_and_no_device_class() -> None:
    # None is what the NEVER list treats as dangerous: an unclassified cover is an entry cover.
    entity = only_entity(
        [entity_row(BLIND, original_name="Blind")], extended=[extended_entry(BLIND)]
    )

    assert entity.supported_features == 0
    assert entity.device_class is None
    assert entity.name == "Blind"


def test_an_entity_with_no_state_keeps_the_device_class_the_registry_knows() -> None:
    extended = [extended_entry("cover.garage_door", original_device_class="garage")]

    entity = only_entity([entity_row("cover.garage_door")], extended=extended)

    assert entity.device_class == "garage"
    assert entity.name == "cover.garage_door"


def test_a_feature_mask_that_is_not_a_number_counts_as_no_features() -> None:
    state = [state_json(BLIND, "open", supported_features=True)]

    assert only_entity([entity_row(BLIND)], states=state).supported_features == 0


def test_a_field_the_list_leaves_out_is_found_in_the_extended_entry() -> None:
    # Which reply carries which field is knowledge of Home Assistant, not a promise it made.
    bare = {"entity_id": BLIND, "disabled_by": None}
    full = extended_entry(
        BLIND,
        platform="somfy",
        unique_id="elm-lounge-blind",
        area_id="lounge",
        labels=["haso_witness"],
    )

    entity = only_entity([bare], extended=[full])

    assert entity.ref == EntityRef("cover", "somfy", "elm-lounge-blind")
    assert entity.area_id == "lounge"
    assert entity.labels == {"haso_witness"}


def test_where_the_two_reads_disagree_the_later_one_is_believed() -> None:
    # The extended entries are read a moment after the list. A label the owner set in between is
    # only in them, and a label is how the owner says "never".
    listed = entity_row("switch.server_rack", area_id="lounge")
    later = extended_entry("switch.server_rack", area_id="study", labels=["critical_power"])

    entity = only_entity([listed], extended=[later])

    assert entity.labels == {"critical_power"}
    assert entity.area_id == "study"


def test_an_extended_entry_that_went_away_between_the_two_reads_is_tolerated() -> None:
    registries = decode(FetchRegistries(), [[entity_row(BLIND)], [], [], [], {BLIND: None}])

    assert registries.entities[0].aliases == ()


def test_several_chunks_of_extended_entries_are_merged() -> None:
    rows = [entity_row("light.kitchen_ceiling"), entity_row("light.lounge_lamp")]
    first = {
        "light.kitchen_ceiling": extended_entry("light.kitchen_ceiling", aliases=["big light"])
    }
    second = {"light.lounge_lamp": extended_entry("light.lounge_lamp", aliases=["reading lamp"])}

    registries = decode(FetchRegistries(), [rows, [], [], [], first, second])

    assert [entity.aliases for entity in registries.entities] == [("big light",), ("reading lamp",)]


def test_areas_carry_their_names_and_aliases() -> None:
    registries = merged([], areas=[area_row("lounge", "Lounge", ["living room"])])

    (area,) = registries.areas
    assert (area.area_id, area.name, area.aliases) == ("lounge", "Lounge", ("living room",))


def test_an_entity_this_project_cannot_name_is_left_out_and_the_rest_still_load() -> None:
    rows = [entity_row("Light.Odd-One"), entity_row("light.kitchen_ceiling")]
    states = [state_json("Light.Odd-One"), state_json("light.kitchen_ceiling")]

    registries = merged(rows, states=states)

    assert [entity.entity_id for entity in registries.entities] == ["light.kitchen_ceiling"]


RACK = entity_row("switch.server_rack", device_id="device-rack")


@pytest.mark.parametrize(
    "results",
    [
        [],
        [[], [], []],
        ["not a list", [], [], []],
        [[], [], [], [], "not an object"],
        [[without(entity_row("light.kitchen_ceiling"), "platform")], [], [], []],
        [[entity_row("light.kitchen_ceiling") | {"unique_id": None}], [], [], []],
        [[], [{"area_id": "lounge"}], [], []],
        [[], [], [{"area_id": "lounge"}], []],
        [[], [], [], [{"entity_id": "light.kitchen_ceiling"}]],
        [["not a row"], [], [], []],
    ],
)
def test_a_reply_of_the_wrong_shape_is_loud_rather_than_an_empty_house(results: list[Any]) -> None:
    with pytest.raises(HaDecodeError):
        decode(FetchRegistries(), results)


@pytest.mark.parametrize(
    ("entities", "devices"),
    [
        pytest.param([without(RACK, "labels")], [device_row("device-rack")], id="no-labels"),
        pytest.param(
            [RACK | {"labels": "critical_power"}], [device_row("device-rack")], id="not-a-list"
        ),
        pytest.param(
            [RACK | {"labels": ["critical_power", 7]}], [device_row("device-rack")], id="not-text"
        ),
        pytest.param([RACK], [without(device_row("device-rack"), "labels")], id="device-labels"),
        pytest.param([RACK], [device_row("device-hallway")], id="device-not-found"),
    ],
)
def test_labels_that_cannot_be_read_are_never_read_as_no_labels(
    entities: list[dict[str, Any]], devices: list[dict[str, Any]]
) -> None:
    # A label is how the owner says "never" (critical_power) or "ask for the button"
    # (haso_witness). Losing one silently would open what it was put there to close.
    with pytest.raises(HaDecodeError) as refusal:
        merged(entities, devices=devices)

    assert "critical_power" not in str(refusal.value)


def test_a_disabled_entity_is_dropped_before_anything_about_it_can_fail_the_merge() -> None:
    gone = entity_row("switch.old_rack", device_id="device-removed", disabled_by="user")

    assert merged([without(gone, "labels")]).entities == ()


def test_the_follow_up_needs_a_list_to_read_the_ids_from() -> None:
    with pytest.raises(HaDecodeError):
        follow_up(FetchRegistries(), [])
