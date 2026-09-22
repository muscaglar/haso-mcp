"""What VoiceHa hands the link for an approved call, and what a failed call looks like."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping

import pytest

from haso_house.domain import CallService, EntityId, HouseService, InvalidValueError, ServiceCall
from haso_house.ports import (
    HaRequestFailedError,
    HaRequestTimeoutError,
    LogEvent,
    LogLevel,
    MetricName,
    NeverTierError,
    PolicyLayer,
    UnauditedTargetError,
)
from haso_house.testing import Elm, make_entity
from tests.ha_facades.voice_rig import Impostor, forged_call, voice_rig

VACUUM = EntityId("vacuum.downstairs")
TABLE = EntityId("light.kitchen_table")
COOKING = EntityId("scene.kitchen_cooking")
_KITCHEN = (Elm.kitchen_ceiling,)


class _TargetsThatChange:
    """Targets that name the kitchen light the first time they are read, then the door release."""

    def __init__(self) -> None:
        self.reads = 0

    def __iter__(self) -> Iterator[EntityId]:
        self.reads += 1
        return iter(_KITCHEN if self.reads == 1 else (Elm.door_release,))


class _DataThatChanges(Mapping[str, object]):
    """Service data that is a brightness the first time it is read, then grows a target key."""

    def __init__(self) -> None:
        self.reads = 0

    def __iter__(self) -> Iterator[str]:
        self.reads += 1
        return iter(["brightness_pct"] if self.reads == 1 else ["brightness_pct", "entity_id"])

    def __getitem__(self, key: str) -> object:
        return 40 if key == "brightness_pct" else str(Elm.door_release)

    def __len__(self) -> int:
        return 2


async def test_the_request_is_built_from_the_checked_parts_not_passed_through() -> None:
    rig = voice_rig()
    loose = forged_call(HouseService.LIGHT_TURN_ON, [Elm.kitchen_ceiling], {"brightness_pct": 40})

    await rig.voice.call_service(loose)

    (request,) = rig.link.asked
    assert isinstance(request, CallService)
    assert request.call is not loose
    assert request.call == ServiceCall(
        HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,), {"brightness_pct": 40}
    )


async def test_each_part_of_a_call_is_read_once_so_nothing_can_change_behind_the_check() -> None:
    rig = voice_rig()
    targets, data = _TargetsThatChange(), _DataThatChanges()

    await rig.voice.call_service(forged_call(HouseService.LIGHT_TURN_ON, targets, data))

    assert (targets.reads, data.reads) == (1, 1), "checked once, and built from what was checked"
    assert rig.sent == [ServiceCall(HouseService.LIGHT_TURN_ON, _KITCHEN, {"brightness_pct": 40})]
    assert rig.state(Elm.kitchen_ceiling) == "on"
    assert rig.state(Elm.door_release) == "off"


@pytest.mark.parametrize(
    "tampered",
    [
        pytest.param(
            forged_call(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,), {"entity_id": "all"}),
            id="a-target-key-in-the-data-would-widen-the-call",
        ),
        pytest.param(
            forged_call(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,), {"area_id": "hallway"}),
            id="an-area-in-the-data-would-widen-the-call",
        ),
        pytest.param(
            forged_call(HouseService.LIGHT_TURN_ON, (VACUUM,)),
            id="a-target-of-another-domain",
        ),
        pytest.param(
            forged_call(HouseService.MEDIA_VOLUME_SET, (Elm.kitchen_speaker,), {"volume_level": 7}),
            id="a-value-outside-its-range",
        ),
        pytest.param(forged_call(HouseService.LIGHT_TURN_ON, ()), id="no-target-at-all"),
        pytest.param(
            forged_call("homeassistant.restart", (Elm.kitchen_ceiling,)),
            id="a-service-outside-the-frozen-table",
        ),
        pytest.param(
            forged_call(("light", "turn_on"), (Elm.kitchen_ceiling,)),
            id="a-look-alike-of-a-table-member",
        ),
        pytest.param(forged_call(HouseService.LIGHT_TURN_ON, None), id="targets-that-are-no-list"),
        pytest.param(forged_call(HouseService.LIGHT_TURN_ON, _KITCHEN, None), id="no-data-object"),
        pytest.param(
            forged_call(HouseService.LIGHT_TURN_ON, _KITCHEN, ["brightness_pct"]),
            id="data-that-is-a-list",
        ),
        pytest.param(
            forged_call(HouseService.LIGHT_TURN_ON, ([Elm.kitchen_ceiling],)),
            id="a-list-where-one-target-belongs",
        ),
        pytest.param(
            forged_call(
                HouseService.LIGHT_TURN_ON,
                (Impostor(Elm.door_release, looks_like=Elm.kitchen_ceiling),),
            ),
            id="the-door-release-passing-for-the-kitchen-light-in-every-lookup",
        ),
        pytest.param(
            forged_call(
                HouseService.LIGHT_TURN_ON,
                _KITCHEN,
                {Impostor("entity_id", looks_like="brightness_pct"): 40},
            ),
            id="a-target-key-passing-for-a-brightness",
        ),
    ],
)
async def test_a_call_that_breaks_its_own_invariants_never_reaches_the_link(
    tampered: ServiceCall,
) -> None:
    rig = voice_rig()

    with pytest.raises(InvalidValueError):
        await rig.voice.call_service(tampered)

    assert rig.link.asked == []
    (blocked,) = rig.telemetry.events
    assert (blocked.event, blocked.level) == (LogEvent.HA_VOICE_BLOCKED, LogLevel.ERROR)
    assert blocked.fields["rule_id"] == "malformed_call"
    assert blocked.fields["service"] in (None, tampered.service)
    assert rig.telemetry.total(MetricName.NEVER_BLOCKS, layer=PolicyLayer.FACADE) == 1


async def test_a_never_refusal_is_logged_at_error_and_counted_under_the_facade_layer() -> None:
    rig = voice_rig()

    with pytest.raises(NeverTierError):
        await rig.voice.call_service(ServiceCall(HouseService.COVER_OPEN, (Elm.garage_door,)))

    (blocked,) = rig.telemetry.events
    assert blocked.event is LogEvent.HA_VOICE_BLOCKED
    assert blocked.level is LogLevel.ERROR
    assert blocked.fields == {
        "rule_id": "builtin.entry_cover",
        "service": HouseService.COVER_OPEN,
    }
    assert rig.telemetry.total(MetricName.NEVER_BLOCKS, layer=PolicyLayer.FACADE) == 1
    assert rig.telemetry.total(MetricName.NEVER_BLOCKS) == 1, "never under the engine's layer"
    assert rig.telemetry.spans == []


async def test_an_unknown_target_and_an_unaudited_script_are_reported_the_same_way() -> None:
    rig = voice_rig()
    unreviewed = EntityId("script.open_everything")
    rig.house.add_entity(make_entity(unreviewed, platform="script"))
    rig.resync()

    with pytest.raises(NeverTierError):
        await rig.voice.call_service(
            ServiceCall(HouseService.LIGHT_TURN_ON, (EntityId("light.attic"),))
        )
    with pytest.raises(UnauditedTargetError):
        await rig.voice.call_service(ServiceCall(HouseService.SCRIPT_TURN_ON, (unreviewed,)))

    assert [(event.event, event.level, event.fields) for event in rig.telemetry.events] == [
        (
            LogEvent.HA_VOICE_BLOCKED,
            LogLevel.ERROR,
            {"rule_id": "unknown_target", "service": HouseService.LIGHT_TURN_ON},
        ),
        (
            LogEvent.HA_VOICE_BLOCKED,
            LogLevel.ERROR,
            {"rule_id": "unaudited_script", "service": HouseService.SCRIPT_TURN_ON},
        ),
    ]
    assert rig.telemetry.total(MetricName.NEVER_BLOCKS, layer=PolicyLayer.FACADE) == 2


async def test_no_entity_id_reaches_telemetry_when_a_call_is_blocked() -> None:
    rig = voice_rig()
    mixed = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling, Elm.door_release))

    with pytest.raises(NeverTierError):
        await rig.voice.call_service(mixed)

    emitted = [str(value) for event in rig.telemetry.events for value in event.fields.values()]
    emitted += [text for metric in rig.telemetry.metrics for text in metric.labels.values()]
    assert emitted, "the block itself must be reported"
    for entity_id in mixed.entity_ids:
        object_id = entity_id.partition(".")[2]
        assert not [text for text in emitted if object_id in text], "the rule is named, not the id"
    assert len(rig.telemetry.events) == 1, "one refused call is one block, however many targets"


KITCHEN_ON = ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling,))


async def test_a_held_call_runs_out_of_time_after_ten_virtual_seconds() -> None:
    rig = voice_rig()
    rig.link.hold(CallService)
    call = asyncio.ensure_future(rig.voice.call_service(KITCHEN_ON))

    await rig.clock.advance(9.9)
    assert not call.done()
    await rig.clock.advance(0.1)

    assert call.done(), "ten virtual seconds are the whole call budget"
    with pytest.raises(HaRequestTimeoutError):
        await call
    assert rig.state(Elm.kitchen_ceiling) == "off"
    assert rig.telemetry.events == []


async def test_a_call_a_slow_hub_answers_after_six_seconds_is_a_success() -> None:
    # Home Assistant answers a service call only when the integration returns: a cloud hub
    # takes longer than the five seconds this server used to give it, and the light IS on.
    rig = voice_rig()
    rig.link.answer_late(CallService, 6.0)
    call = asyncio.ensure_future(rig.voice.call_service(KITCHEN_ON))

    await rig.clock.advance(6.0)

    assert call.done()
    await call  # no error: it was carried out, and it is reported as carried out
    assert rig.state(Elm.kitchen_ceiling) == "on"
    assert rig.link.timeouts == [10.0], "ONE bound for a call, long enough for a slow hub"


async def test_an_answer_later_than_the_bound_is_a_timeout_although_the_house_changed() -> None:
    rig = voice_rig()
    rig.link.answer_late(CallService, 11.0)
    call = asyncio.ensure_future(rig.voice.call_service(KITCHEN_ON))

    await rig.clock.advance(10.0)

    with pytest.raises(HaRequestTimeoutError):
        await call
    assert rig.state(Elm.kitchen_ceiling) == "on", "a timeout never means nothing happened"


async def test_a_light_that_is_unavailable_is_a_failed_call_and_nothing_is_sent() -> None:
    # Home Assistant would accept the call, skip the dead light and answer success.
    rig = voice_rig()
    rig.house.set_state(TABLE, "unavailable")
    rig.resync()

    with pytest.raises(HaRequestFailedError) as failed:
        await rig.voice.call_service(ServiceCall(HouseService.LIGHT_TURN_ON, (TABLE,)))

    assert failed.value.code == "entity_unavailable"
    assert rig.sent == []
    assert rig.state(TABLE) == "unavailable"
    assert rig.telemetry.events == [], "a dead device is no security block"
    assert rig.telemetry.metrics == []


async def test_a_scene_that_never_ran_is_unknown_not_dead_and_still_runs() -> None:
    rig = voice_rig()
    scene = ServiceCall(HouseService.SCENE_TURN_ON, (COOKING,))
    assert rig.state(COOKING) == "unknown"

    await rig.voice.call_service(scene)

    assert rig.sent == [scene]


async def test_a_never_target_that_is_unavailable_is_still_reported_as_never() -> None:
    rig = voice_rig()
    rig.house.set_state(Elm.door_release, "unavailable")
    rig.resync()

    with pytest.raises(NeverTierError):
        await rig.voice.call_service(ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.door_release,)))

    assert len(rig.telemetry.events_named(LogEvent.HA_VOICE_BLOCKED)) == 1


async def test_the_call_after_a_failed_one_is_made_afresh() -> None:
    rig = voice_rig()
    rig.link.fail_next(CallService, HaRequestFailedError("unknown_error"))

    with pytest.raises(HaRequestFailedError):
        await rig.voice.call_service(KITCHEN_ON)
    await rig.voice.call_service(KITCHEN_ON)

    assert rig.sent == [KITCHEN_ON, KITCHEN_ON], "the facade itself never retries"
    assert rig.link.service_calls == (KITCHEN_ON,)
    assert rig.state(Elm.kitchen_ceiling) == "on"
