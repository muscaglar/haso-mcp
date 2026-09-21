"""A script or a scene can do anything, so VoiceHa turns on only the ones the owner reviewed."""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain.entities import Entity
from haso_house.domain.ids import EntityId
from haso_house.domain.never import CRITICAL_LABEL, NeverRule, NeverRules
from haso_house.domain.policy_rules import AuditedTargets
from haso_house.domain.services import HouseService, ServiceCall
from haso_house.ha.voice_ha import VoiceHa
from haso_house.ports.ha_roles import ActuationBlockedError, NeverTierError, UnauditedTargetError
from haso_house.ports.telemetry_events import LogEvent
from haso_house.testing.builders import make_entity
from haso_house.testing.elm_cottage import WELCOME_SCRIPT, Elm, elm_policy
from tests.ha_facades.voice_rig import voice_rig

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
    assert rig.link.timeouts == [5.0, 5.0]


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
    )

    with pytest.raises(UnauditedTargetError) as refused:
        await strict.call_service(ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,)))

    assert refused.value.rule_id == "unaudited_target"
    assert rig.link.asked == []
