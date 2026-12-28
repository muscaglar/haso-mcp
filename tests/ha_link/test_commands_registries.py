"""Where every field of an `Entity` comes from, and what happens when a source is missing."""

from __future__ import annotations

from typing import Any

import pytest

from haso_house.domain import (
    Entity,
    EntityRef,
    FetchRegistries,
    HaConnectionId,
    HouseRegistries,
    HouseSnapshot,
    NeverRule,
    NeverRules,
    TargetSelector,
)
from haso_house.ha.commands import HaDecodeError, decode, follow_up
from haso_house.ha.commands.requests import ENTRIES_PER_FRAME
from haso_house.resolver import TargetResolver
from haso_house.testing import ELM_EPOCH, FakeClock, RecordingTelemetry, kitchen_node
from tests.ha_link.harness import (
    area_row,
    child_device_row,
    device_row,
    entity_row,
    extended_entry,
    state_json,
)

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


def test_a_channel_of_a_relay_stands_in_the_relays_room_unless_it_has_its_own() -> None:
    # Home Assistant's rule (`async_get_effective_area_id`): own area, else the parent's.
    relay = device_row("relay", area_id="kitchen")
    dimmer = entity_row("light.kitchen_dimmer_1", device_id="channel-1")

    def area_of(channel: dict[str, Any]) -> str | None:
        return only_entity([dimmer], devices=[relay, channel]).area_id

    assert area_of(child_device_row("channel-1", "relay")) == "kitchen"
    assert area_of(child_device_row("channel-1", "relay", area_id="study")) == "study"


def test_labels_are_the_entitys_plus_the_devices() -> None:
    # The NEVER list refuses anything labelled critical_power; a label set on the DEVICE must not
    # be a way around it, whatever labels the entity has of its own.
    devices = [device_row("device-rack", labels=["critical_power"])]
    row = entity_row("switch.server_rack", device_id="device-rack", labels=["haso_witness"])

    entity = only_entity([row], devices=devices)

    assert entity.labels == {"critical_power", "haso_witness"}


def test_a_label_on_a_relay_reaches_the_things_on_its_channels() -> None:
    # A channel of a multi-channel relay is a CHILD device, with no labels of its own. The owner
    # labels the relay, and Home Assistant takes a label on a device to mean its children too.
    channel = entity_row("light.server_rack", device_id="channel-1", labels=["haso_witness"])
    relay = device_row("relay", labels=["critical_power"])

    entity = only_entity([channel], devices=[child_device_row("channel-1", "relay"), relay])

    assert entity.labels == {"critical_power", "haso_witness"}
    assert NeverRules.with_additions().match(entity) is not None


def test_the_gate_and_the_lamp_of_one_gate_controller_are_known_to_be_on_one_device() -> None:
    # Each on a channel, so each with a `device_id` of its own: whoever compares those takes the
    # controller's relay output for a lamp that has nothing to do with a gate.
    rows = [
        entity_row("cover.drive", device_id="channel-1"),
        entity_row("light.output_2", device_id="channel-2"),
        entity_row("sensor.controller_power", device_id="controller"),
        entity_row("light.lounge_lamp", device_id="lamp"),
        entity_row("light.loose_1"),
        entity_row("light.loose_2"),
    ]
    channels = [child_device_row(f"channel-{number}", "controller") for number in (1, 2)]
    devices = [device_row("controller"), device_row("lamp"), *channels]

    gate, output, power, lamp, *loose = merged(rows, devices=devices).entities

    assert output.shares_device_with(gate) and gate.shares_device_with(output)
    assert output.shares_device_with(power) and power.shares_device_with(output)
    assert not output.shares_device_with(lamp)
    assert not loose[0].shares_device_with(loose[1]), "no device is not a device they share"


@pytest.mark.parametrize(
    ("options", "protected"),
    [
        ({"switch_as_x": {"entity_id": "switch.freezer", "invert": False}}, True),
        # Nothing to read the label from: the light is left with its own, and the house is served.
        ({"switch_as_x": {"entity_id": "switch.taken_away"}}, False),
        ({"switch_as_x": {}}, False),
        ({"switch_as_x": None}, False),
        ({"conversation": {"should_expose": True}}, False),
        (None, False),
    ],
)
def test_a_plug_shown_as_a_light_has_the_labels_of_its_switch(
    options: dict[str, Any] | None, protected: bool
) -> None:
    # "Show as light" makes a second entity, which switches the first and gets none of its labels.
    # Voice cannot move a switch, so the light is the only way it could cut the freezer's power.
    switch = entity_row("switch.freezer", labels=["critical_power"], device_id="plug")
    light = entity_row(
        "light.freezer", platform="switch_as_x", options=options, labels=["warm"], device_id="strip"
    )
    devices = [device_row("plug", labels=["haso_witness"]), device_row("strip")]

    registries = merged([switch, light], devices=devices)

    shown = next(entity for entity in registries.entities if entity.entity_id == "light.freezer")
    of_the_switch = {"critical_power", "haso_witness"} if protected else set[str]()
    assert shown.labels == {"warm"} | of_the_switch
    assert (NeverRules.with_additions().match(shown) is not None) is protected


def test_a_never_pin_of_a_switch_holds_for_the_light_it_is_shown_as() -> None:
    # The contract tells the owner to pin a door release by domain, platform and unique id: the
    # switch's, the only ones he can read there. Voice can move the light alone.
    pin = NeverRule("gate", domain="switch", platform="zwave", unique_id="elm-gate")
    switch = entity_row("switch.gate", platform="zwave", unique_id="elm-gate")
    options = {"switch_as_x": {"entity_id": "switch.gate", "invert": False}}
    light = entity_row("light.gate", platform="switch_as_x", options=options)

    release, shown = merged([switch, light]).entities

    assert shown.shows == release
    assert NeverRules.with_additions((pin,)).match(shown) == pin


def test_a_light_that_names_itself_as_its_switch_shows_nothing() -> None:
    options = {"switch_as_x": {"entity_id": "light.gate"}}
    light = entity_row("light.gate", platform="switch_as_x", options=options)

    assert only_entity([light]).shows is None


def test_an_option_of_that_name_on_any_other_light_means_nothing() -> None:
    switch = entity_row("switch.freezer", labels=["critical_power"])
    light = entity_row("light.porch", options={"switch_as_x": {"entity_id": "switch.freezer"}})

    assert not merged([switch, light]).entities[1].labels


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


def test_the_name_is_the_whole_one_the_state_carries_and_the_registrys_until_there_is_a_state() -> (
    None
):
    # Home Assistant 2026.12 keeps the owner's name WITHOUT the device's ("Light" on the device
    # "Reading Corner"). The whole name, the one people see and say, is in the state alone.
    state = [state_json(BLIND, "open", friendly_name="Lounge Big Blind")]
    named_by_owner = entity_row(BLIND, name="Big Blind", original_name="Blind")
    named_by_integration = entity_row(BLIND, original_name="Blind")

    assert only_entity([named_by_owner], states=state).name == "Lounge Big Blind"
    assert only_entity([named_by_integration], states=state).name == "Lounge Big Blind"
    assert only_entity([named_by_owner]).name == "Big Blind"
    assert only_entity([named_by_owner], states=[state_json(BLIND, "open")]).name == "Big Blind"


@pytest.mark.parametrize(
    ("typed", "shown", "aliases", "expected"),
    [
        # He sees "Bulb 3 Floor Lamp" and says what he typed: "floor lamp".
        ("Floor Lamp", "Bulb 3 Floor Lamp", [], ("Floor Lamp",)),
        ("Floor Lamp", "Bulb 3 Floor Lamp", ["tall one"], ("tall one", "Floor Lamp")),
        ("Floor Lamp", "Bulb 3 Floor Lamp", ["floor  lamp"], ("floor  lamp",)),  # he said so
        ("Floor Lamp", "Floor Lamp", [], ()),  # an older version, or a name kept as it was
        ("Floor Lamp", None, [], ()),  # no state yet: it IS the name
        (None, "Bulb 3", [], ()),
        # "Turn off the light" means the room's, not the one lamp whose own part is "Light".
        ("Light", "Reading Corner Light", [], ()),
        ("lights", "Reading Corner Lights", [], ()),
    ],
)
def test_the_name_the_owner_typed_still_finds_a_thing_that_is_shown_with_its_devices_in_front(
    typed: str | None, shown: str | None, aliases: list[str], expected: tuple[str, ...]
) -> None:
    lamp = "light.bulb_3"
    state = state_json(lamp) if shown is None else state_json(lamp, friendly_name=shown)

    entity = only_entity(
        [entity_row(lamp, name=typed)],
        states=[state],
        extended=[extended_entry(lamp, aliases=aliases)],
    )

    assert (entity.name, entity.aliases) == (shown or typed, expected)


def test_a_lamp_is_found_by_its_whole_name_and_by_the_one_its_owner_typed() -> None:
    lamp = "light.bulb_3"
    house = merged(
        [entity_row(lamp, name="Floor Lamp", area_id="kitchen")],
        areas=[area_row("kitchen", "Kitchen")],
        states=[state_json(lamp, friendly_name="Bulb 3 Floor Lamp")],
    )
    snapshot = HouseSnapshot.build(
        entities=house.entities,
        areas=house.areas,
        states=[],
        synced_at=ELM_EPOCH,
        connection_id=HaConnectionId("connection-1"),
    )
    resolver = TargetResolver(FakeClock(), RecordingTelemetry())

    for said in ("floor lamp", "Bulb 3 Floor Lamp"):
        found = resolver.resolve(TargetSelector(name=said), kitchen_node(), snapshot)
        assert [entity.entity_id for entity in found.entities] == [lamp], said


def test_supported_features_come_from_the_state() -> None:
    state = [state_json(BLIND, "open", supported_features=15)]

    assert only_entity([entity_row(BLIND)], states=state).supported_features == 15
    flag = [state_json(BLIND, "open", supported_features=True)]
    assert only_entity([entity_row(BLIND)], states=flag).supported_features == 0, "no mask"


@pytest.mark.parametrize(
    ("row", "hidden", "category"),
    [
        (entity_row(BLIND, hidden_by="user"), True, None),
        (entity_row(BLIND, hidden_by="integration"), False, None),  # a group's member: still said
        (entity_row(BLIND, entity_category="diagnostic"), False, "diagnostic"),
        (entity_row(BLIND, entity_category="config"), False, "config"),
        (entity_row(BLIND), False, None),
        (without(without(entity_row(BLIND), "hidden_by"), "entity_category"), False, None),
    ],
    ids=["by-the-owner", "by-an-integration", "diagnostic", "config", "null", "absent"],
)
def test_hidden_and_the_category_come_from_the_registry_row(
    row: dict[str, Any], hidden: bool, category: str | None
) -> None:
    # Only the vocabulary reads them: a hidden entity, a setting and a health reading are no names
    # a person says. Neither is a permission, so a field that is missing is no error.
    entity = only_entity([row])

    assert (entity.hidden, entity.entity_category) == (hidden, category)


def test_an_entity_with_no_state_has_no_features_and_only_the_device_class_of_the_registry() -> (
    None
):
    # None is what the NEVER list treats as dangerous: an unclassified cover is an entry cover.
    garage = [extended_entry("cover.garage_door", original_device_class="garage")]

    blind = only_entity(
        [entity_row(BLIND, original_name="Blind")], extended=[extended_entry(BLIND)]
    )
    door = only_entity([entity_row("cover.garage_door")], extended=garage)

    assert (blind.supported_features, blind.device_class, blind.name) == (0, None, "Blind")
    assert (door.device_class, door.name) == ("garage", "cover.garage_door")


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


def test_aliases_come_from_the_extended_entries_however_many_chunks_they_arrive_in() -> None:
    rows = [entity_row("light.kitchen_ceiling"), entity_row("light.lounge_lamp")]
    first = {
        "light.kitchen_ceiling": extended_entry(
            "light.kitchen_ceiling", aliases=["big light", None, "main light"]
        )
    }
    second = {"light.lounge_lamp": extended_entry("light.lounge_lamp", aliases=["reading lamp"])}

    registries = decode(FetchRegistries(), [rows, [], [], [], first, second])

    assert [entity.aliases for entity in registries.entities] == [
        ("big light", "main light"),
        ("reading lamp",),
    ]


def test_areas_carry_their_names_and_aliases() -> None:
    registries = merged([], areas=[area_row("lounge", "Lounge", ["living room"])])

    (area,) = registries.areas
    assert (area.area_id, area.name, area.aliases) == ("lounge", "Lounge", ("living room",))


def test_a_label_of_an_area_is_kept_for_lint_and_gives_the_things_in_it_nothing() -> None:
    lounge = area_row("lounge", "Lounge") | {"labels": ["critical_power"]}
    lamp = entity_row("light.lounge_lamp", area_id="lounge")

    registries = merged([lamp], areas=[lounge, area_row("kitchen", "Kitchen")])

    assert [area.labels for area in registries.areas] == [{"critical_power"}, frozenset()]
    assert registries.entities[0].labels == frozenset()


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
        pytest.param(
            [RACK],
            [child_device_row("device-rack", "relay"), without(device_row("relay"), "labels")],
            id="parent-labels",
        ),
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


CEILING = entity_row("light.kitchen_ceiling")
NO_IDENTITY = {"unique_id": None}


@pytest.mark.parametrize(
    ("entities", "devices"),
    [
        pytest.param([RACK | NO_IDENTITY], [device_row("device-rack")], id="no-identity"),
        pytest.param([RACK | {"unique_id": True}], [device_row("device-rack")], id="odd-identity"),
        # Its labels are read, and those of its device cannot be: it might be one nobody may touch.
        pytest.param([RACK], [device_row("device-hallway")], id="device-not-found"),
        pytest.param([RACK], [child_device_row("device-rack", "relay")], id="parent-not-found"),
    ],
)
def test_one_entity_that_cannot_be_read_is_left_out_whole_and_named(
    entities: list[dict[str, Any]], devices: list[dict[str, Any]]
) -> None:
    # One odd row of one integration is no reason for a house that answers nobody.
    read = merged([*entities, CEILING], devices=devices)

    assert [entity.entity_id for entity in read.entities] == ["light.kitchen_ceiling"]
    assert read.unreadable == {"switch.server_rack"}
    assert merged([CEILING]).unreadable == frozenset()


@pytest.mark.parametrize(
    "switch",
    [
        entity_row("switch.freezer", labels=["critical_power"]) | NO_IDENTITY,
        entity_row("switch.freezer", labels=["critical_power"], device_id="device-gone"),
    ],
    ids=["no-identity", "device-not-found"],
)
def test_a_light_does_not_stand_without_the_switch_it_shows(switch: dict[str, Any]) -> None:
    # The light would be there with no label, and it is the one way voice could cut that power.
    shows = {"switch_as_x": {"entity_id": "switch.freezer"}}
    light = entity_row("light.freezer", platform="switch_as_x", options=shows)

    read = merged([light, switch, CEILING])

    assert [entity.entity_id for entity in read.entities] == ["light.kitchen_ceiling"]
    assert read.unreadable == {"light.freezer", "switch.freezer"}


def test_a_disabled_entity_is_dropped_before_anything_about_it_can_fail_the_merge() -> None:
    gone = entity_row("switch.old_rack", device_id="device-removed", disabled_by="user")
    rows = [
        entity_row("light.kitchen_ceiling"),
        without(gone, "labels"),
        entity_row("light.kitchen_spare", disabled_by="device"),
    ]

    assert [entity.entity_id for entity in merged(rows).entities] == ["light.kitchen_ceiling"]


def test_the_follow_up_needs_a_list_to_read_the_ids_from() -> None:
    with pytest.raises(HaDecodeError):
        follow_up(FetchRegistries(), [])
