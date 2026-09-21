"""VoiceHa re-checks the NEVER list itself. Every test here goes red when its rule is removed."""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain.ids import EntityId
from haso_house.domain.services import HouseService, ServiceCall
from haso_house.ports.actuation_path import HouseNotSyncedError
from haso_house.ports.ha_roles import NeverTierError
from haso_house.testing.builders import make_entity
from haso_house.testing.elm_cottage import Elm, elm_policy
from tests.ha_facades.voice_rig import forged_call, voice_rig

STUDY_HATCH = EntityId("cover.study_hatch")
RACK_LAMP = EntityId("light.study_rack_lamp")
OPEN_THE_DOOR = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.door_release,))
KITCHEN_ON = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,))


@pytest.mark.parametrize(
    ("call", "rule_id"),
    [
        pytest.param(
            forged_call(HouseService.LIGHT_TURN_ON, (Elm.front_door,)),
            "builtin.lock",
            id="lock.front_door",
        ),
        pytest.param(
            ServiceCall(HouseService.COVER_OPEN, (Elm.garage_door,)),
            "builtin.entry_cover",
            id="cover.garage_door",
        ),
        pytest.param(
            ServiceCall(HouseService.COVER_OPEN, (STUDY_HATCH,)),
            "builtin.entry_cover",
            id="cover.study_hatch-has-no-device-class",
        ),
        pytest.param(
            forged_call(HouseService.LIGHT_TURN_OFF, (Elm.server_rack,)),
            "builtin.critical_power",
            id="switch.server_rack",
        ),
        pytest.param(OPEN_THE_DOOR, "elm.door_release", id="light.front_door_release"),
    ],
)
async def test_a_never_target_is_refused_and_no_frame_leaves(
    call: ServiceCall, rule_id: str
) -> None:
    rig = voice_rig()

    with pytest.raises(NeverTierError) as refused:
        await rig.voice.call_service(call)

    assert refused.value.rule_id == rule_id
    assert refused.value.entity_id == call.entity_ids[0]
    assert rig.link.asked == []
    assert rig.link.service_calls == ()


async def test_the_door_release_is_a_light_and_only_the_owners_pin_stops_it() -> None:
    pinned = voice_rig()
    unpinned = voice_rig(replace(elm_policy(), never=()))

    with pytest.raises(NeverTierError) as refused:
        await pinned.voice.call_service(OPEN_THE_DOOR)
    await unpinned.voice.call_service(OPEN_THE_DOOR)

    assert refused.value.rule_id == "elm.door_release"
    assert pinned.state(Elm.door_release) == "off"
    assert unpinned.sent == [OPEN_THE_DOOR], "without the pin nothing knows this light is a door"
    assert unpinned.state(Elm.door_release) == "on"


async def test_a_critical_power_label_protects_an_entity_of_an_actuatable_domain() -> None:
    rig = voice_rig()
    rig.house.add_entity(make_entity(RACK_LAMP, area="study", labels=("critical_power",)), "on")
    rig.resync()

    with pytest.raises(NeverTierError) as refused:
        await rig.voice.call_service(ServiceCall(HouseService.LIGHT_TURN_OFF, (RACK_LAMP,)))

    assert refused.value.rule_id == "builtin.critical_power"
    assert rig.link.asked == []
    assert rig.state(RACK_LAMP) == "on"


async def test_an_ordinary_light_goes_through_with_the_call_budget() -> None:
    rig = voice_rig()

    await rig.voice.call_service(KITCHEN_ON)

    assert rig.sent == [KITCHEN_ON]
    assert rig.link.timeouts == [5.0]
    assert rig.state(Elm.kitchen_ceiling) == "on"
    assert rig.telemetry.events == []
    assert rig.telemetry.metrics == []


async def test_one_never_target_among_honest_ones_stops_the_whole_call() -> None:
    rig = voice_rig()
    mixed = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling, Elm.door_release))

    with pytest.raises(NeverTierError) as refused:
        await rig.voice.call_service(mixed)

    assert refused.value.entity_id == Elm.door_release
    assert rig.link.asked == []
    assert rig.state(Elm.kitchen_ceiling) == "off"


async def test_a_target_the_snapshot_does_not_know_cannot_be_checked_so_it_is_refused() -> None:
    rig = voice_rig()
    attic = EntityId("light.attic")
    rig.house.add_entity(make_entity(attic), "off")  # Home Assistant knows it; the mirror does not

    with pytest.raises(NeverTierError) as refused:
        await rig.voice.call_service(ServiceCall(HouseService.LIGHT_TURN_ON, (attic,)))

    assert refused.value.rule_id == "unknown_target"
    assert refused.value.entity_id == attic
    assert rig.link.asked == []
    assert rig.state(attic) == "off"


async def test_an_unsynced_house_is_not_acted_on() -> None:
    rig = voice_rig()
    rig.view.replace(None)

    with pytest.raises(HouseNotSyncedError):
        await rig.voice.call_service(KITCHEN_ON)

    assert rig.link.asked == []
    assert rig.telemetry.events == [], "an unsynced mirror is not a disagreement between layers"


async def test_a_snapshot_from_before_the_reconnect_is_not_trusted() -> None:
    rig = voice_rig()
    rig.link.disconnect()
    rig.link.reconnect()

    with pytest.raises(HouseNotSyncedError):
        await rig.voice.call_service(KITCHEN_ON)
    assert rig.link.asked == []

    rig.resync()
    await rig.voice.call_service(KITCHEN_ON)
    assert rig.sent == [KITCHEN_ON]


@pytest.mark.parametrize(
    ("old_id", "harmless_id", "service", "rule_id"),
    [
        (
            Elm.door_release,
            "light.hallway_nightlight",
            HouseService.LIGHT_TURN_ON,
            "elm.door_release",
        ),
        (Elm.garage_door, "cover.lounge_curtain", HouseService.COVER_OPEN, "builtin.entry_cover"),
    ],
)
async def test_a_renamed_never_entity_is_still_refused(
    old_id: EntityId, harmless_id: str, service: HouseService, rule_id: str
) -> None:
    rig = voice_rig()
    renamed = EntityId(harmless_id)
    rig.house.rename(old_id, renamed)
    rig.resync()

    with pytest.raises(NeverTierError) as under_new_name:
        await rig.voice.call_service(ServiceCall(service, (renamed,)))
    with pytest.raises(NeverTierError) as under_old_name:
        await rig.voice.call_service(ServiceCall(service, (old_id,)))

    assert under_new_name.value.rule_id == rule_id
    assert under_old_name.value.rule_id == "unknown_target"
    assert rig.link.asked == []
