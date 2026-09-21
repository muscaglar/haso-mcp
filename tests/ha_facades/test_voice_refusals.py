"""VoiceHa fails closed: NEVER, unknown targets, an unsynced house, unaudited scripts and scenes."""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    CRITICAL_LABEL,
    AuditedTargets,
    Entity,
    EntityId,
    HouseService,
    NeverRule,
    NeverRules,
    ServiceCall,
)
from haso_house.ha import VoiceHa
from haso_house.ports import (
    ActuationBlockedError,
    HouseNotSyncedError,
    LogEvent,
    NeverTierError,
    UnauditedTargetError,
)
from haso_house.testing import WELCOME_SCRIPT, Elm, elm_policy, make_entity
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
    assert rig.link.timeouts == [4.5]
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


WELCOME_HOME = EntityId("script.welcome_home")
KITCHEN_COOKING = EntityId("scene.kitchen_cooking")
OPEN_EVERYTHING = EntityId("script.open_everything")
HALLWAY_PARTY = EntityId("scene.hallway_party")


async def test_a_declared_routines_script_and_an_audited_scene_go_through() -> None:
    rig = voice_rig()
    script = ServiceCall(HouseService.SCRIPT_TURN_ON, (WELCOME_HOME,))
    scene = ServiceCall(HouseService.SCENE_TURN_ON, (KITCHEN_COOKING,))

    await rig.voice.call_service(script)
    await rig.voice.call_service(scene)

    assert rig.sent == [script, scene]
    assert rig.link.timeouts == [4.5, 4.5]


@pytest.mark.parametrize(
    ("entity_id", "platform", "service", "rule_id"),
    [
        (OPEN_EVERYTHING, "script", HouseService.SCRIPT_TURN_ON, "unaudited_script"),
        (HALLWAY_PARTY, "homeassistant", HouseService.SCENE_TURN_ON, "unaudited_scene"),
    ],
)
async def test_a_script_or_scene_nobody_reviewed_is_refused_and_nothing_is_sent(
    entity_id: EntityId, platform: str, service: HouseService, rule_id: str
) -> None:
    rig = voice_rig()
    rig.house.add_entity(make_entity(entity_id, platform=platform), "off")
    rig.resync()

    with pytest.raises(UnauditedTargetError) as refused:
        await rig.voice.call_service(ServiceCall(service, (entity_id,)))

    assert isinstance(refused.value, ActuationBlockedError), "the executor reports it as blocked"
    assert refused.value.rule_id == rule_id
    assert refused.value.entity_id == entity_id
    assert rig.link.asked == []
    assert rig.link.service_calls == ()


async def test_a_routines_script_the_owner_also_pinned_as_never_does_not_run() -> None:
    declared = elm_policy()
    pin = NeverRule(
        "elm.no_welcome",
        domain=WELCOME_SCRIPT.domain,
        platform=WELCOME_SCRIPT.platform,
        unique_id=WELCOME_SCRIPT.unique_id,
    )
    rig = voice_rig(replace(declared, never=(*declared.never, pin)))

    with pytest.raises(NeverTierError) as refused:
        await rig.voice.call_service(ServiceCall(HouseService.SCRIPT_TURN_ON, (WELCOME_HOME,)))

    assert refused.value.rule_id == "elm.no_welcome", "the audit does not outrank the NEVER list"
    assert rig.link.asked == []
    (blocked,) = rig.telemetry.events_named(LogEvent.HA_VOICE_BLOCKED)
    assert blocked.fields == {"rule_id": "elm.no_welcome", "service": HouseService.SCRIPT_TURN_ON}


async def test_an_audited_scene_the_owner_labelled_critical_power_does_not_run() -> None:
    rig = voice_rig()
    scene = rig.view.snapshot().entity(KITCHEN_COOKING)
    assert scene is not None
    rig.house.update_entity(replace(scene, labels=frozenset({CRITICAL_LABEL})))
    rig.resync()

    with pytest.raises(NeverTierError) as refused:
        await rig.voice.call_service(ServiceCall(HouseService.SCENE_TURN_ON, (KITCHEN_COOKING,)))

    assert refused.value.rule_id == "builtin.critical_power"
    assert rig.link.asked == []


async def test_a_refusal_names_the_never_rule_when_a_script_is_unaudited_as_well() -> None:
    rig = voice_rig()
    rig.house.add_entity(make_entity(OPEN_EVERYTHING, platform="script", labels=[CRITICAL_LABEL]))
    rig.resync()

    with pytest.raises(NeverTierError) as refused:
        await rig.voice.call_service(ServiceCall(HouseService.SCRIPT_TURN_ON, (OPEN_EVERYTHING,)))

    assert refused.value.rule_id == "builtin.critical_power", "the stronger of the two reasons"
    assert rig.link.asked == []


async def test_with_no_routines_declared_no_script_can_run_at_all() -> None:
    rig = voice_rig(replace(elm_policy(), routines=(), audited_scenes=frozenset()))

    with pytest.raises(UnauditedTargetError):
        await rig.voice.call_service(ServiceCall(HouseService.SCRIPT_TURN_ON, (Elm.goodnight,)))
    with pytest.raises(UnauditedTargetError):
        await rig.voice.call_service(ServiceCall(HouseService.SCENE_TURN_ON, (KITCHEN_COOKING,)))

    assert rig.link.asked == []


async def test_the_audit_follows_the_script_through_a_rename_not_its_entity_id() -> None:
    rig = voice_rig()
    arrive = EntityId("script.arrive")
    rig.house.rename(WELCOME_HOME, arrive)
    rig.house.add_entity(make_entity(WELCOME_HOME, platform="script", unique_id="elm-impostor"))
    rig.resync()

    await rig.voice.call_service(ServiceCall(HouseService.SCRIPT_TURN_ON, (arrive,)))
    with pytest.raises(UnauditedTargetError) as refused:
        await rig.voice.call_service(ServiceCall(HouseService.SCRIPT_TURN_ON, (WELCOME_HOME,)))

    assert refused.value.rule_id == "unaudited_script"
    assert [call.entity_ids for call in rig.sent] == [(arrive,)]


async def test_one_unaudited_scene_among_audited_ones_stops_the_whole_call() -> None:
    rig = voice_rig()
    rig.house.add_entity(make_entity(HALLWAY_PARTY, platform="homeassistant"), "off")
    rig.resync()
    mixed = ServiceCall(HouseService.SCENE_TURN_ON, (KITCHEN_COOKING, HALLWAY_PARTY))

    with pytest.raises(UnauditedTargetError) as refused:
        await rig.voice.call_service(mixed)

    assert refused.value.entity_id == HALLWAY_PARTY
    assert rig.link.asked == []


class _NothingIsAudited(AuditedTargets):
    """An audited list that says no to every service, not only to scripts and scenes."""

    def permits(self, service: HouseService, entity: Entity) -> bool:
        del service, entity
        return False


async def test_the_audited_lists_verdict_is_final_whatever_the_service() -> None:
    rig = voice_rig()
    strict = VoiceHa(
        rig.link,
        rig.view,
        NeverRules.with_additions(),
        _NothingIsAudited(frozenset(), frozenset()),
        rig.telemetry,
        clock=rig.clock,
    )

    with pytest.raises(UnauditedTargetError) as refused:
        await strict.call_service(ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,)))

    assert refused.value.rule_id == "unaudited_target"
    assert rig.link.asked == []
