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
)
from haso_house.testing import Elm
from tests.ha_facades.voice_rig import Impostor, forged_call, voice_rig

VACUUM = EntityId("vacuum.downstairs")
TABLE = EntityId("light.kitchen_table")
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


async def test_a_light_that_has_no_state_yet_is_a_failed_call_and_nothing_is_sent() -> None:
    # Home Assistant is starting: the registry has the light, and its integration is not up. It
    # would accept the call and answer success, and a person in a dark room heard nothing.
    rig = voice_rig()
    rig.house.lose_state(TABLE)
    rig.resync()

    with pytest.raises(HaRequestFailedError) as failed:
        await rig.voice.call_service(
            ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.kitchen_ceiling, TABLE))
        )

    assert failed.value.code == "entity_unavailable"
    assert rig.sent == []
    assert rig.telemetry.events == []


async def test_a_never_target_that_is_unavailable_is_still_reported_as_never() -> None:
    rig = voice_rig()
    rig.house.set_state(Elm.door_release, "unavailable")
    rig.resync()

    with pytest.raises(NeverTierError):
        await rig.voice.call_service(ServiceCall(HouseService.LIGHT_TURN_ON, (Elm.door_release,)))

    assert len(rig.telemetry.events_named(LogEvent.HA_VOICE_BLOCKED)) == 1
