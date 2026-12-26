"""Across a restart of Home Assistant: the real link, codec and mirror, and what is built on them.

Home Assistant restarts on every update, and it answers the registries long before its
integrations have loaded: an entity is there, its state is not, and the owner's name for it and
its feature bits exist only as state attributes. These scenarios run the real link, codec, mirror,
resolver and voice facade over a scripted Home Assistant that answers `get_states` with whatever
it holds AT THAT MOMENT.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest

from haso_house.domain import (
    AuditedTargets,
    EntityId,
    HouseService,
    HouseSnapshot,
    NeverRules,
    ResolutionStatus,
    ServiceCall,
    TargetSelector,
)
from haso_house.fast_path import INTENT_TABLE, narrow
from haso_house.ha import VoiceHa
from haso_house.house_model import HouseModel
from haso_house.ports import HouseNotSyncedError, HouseUnavailableError, LogEvent, NeverTierError
from haso_house.resolver import TargetResolver
from haso_house.testing import RecordingTelemetry, kitchen_node
from tests.ha_link.harness import (
    Harness,
    Json,
    area_row,
    device_row,
    entity_row,
    extended_entry,
    state_json,
)

CEILING = EntityId("light.kitchen_ceiling")
SPEAKER = EntityId("media_player.kitchen_speaker")
PLAY_PAUSE_VOLUME = 16389
A_LONG_WHILE_S = 60.0


@dataclass
class RestartedHouse:
    """Elm Cottage's kitchen on a Home Assistant that has only just started."""

    harness: Harness
    model: HouseModel
    states: dict[str, Json] = field(default_factory=dict[str, Json])

    def integration_loads(self, entity_id: EntityId, state: str, **attributes: Any) -> None:
        """An integration finishes loading: the entity's real state arrives as an event."""
        new = state_json(entity_id, state, **attributes)
        event = {"entity_id": entity_id, "old_state": self.states.get(entity_id), "new_state": new}
        self.states[entity_id] = new
        assert self.harness.transport.push_event("state_changed", event)

    async def some_time_passes(self) -> HouseSnapshot:
        """Let a long while go by with no registry event at all, and return what is served."""
        await self.harness.clock.advance(A_LONG_WHILE_S)
        return self.model.snapshot()


@asynccontextmanager
async def restarted(
    restored: Mapping[str, Json] | None = None,
) -> AsyncGenerator[RestartedHouse]:
    """Run the link and the mirror against a Home Assistant whose integrations are not up yet."""
    harness = Harness()
    states = dict(restored or {})
    rows = [entity_row(CEILING, area_id="kitchen"), entity_row(SPEAKER, area_id="kitchen")]
    transport = harness.transport
    transport.answer("config/entity_registry/list", rows)
    transport.answer("config/device_registry/list", [])
    transport.answer("config/area_registry/list", [area_row("kitchen", "Kitchen")])
    transport.answer("config/entity_registry/get_entries", {})
    transport.answer("get_states", lambda _: list(states.values()))
    async with mirrored(harness) as model:
        yield RestartedHouse(harness, model, states)


@asynccontextmanager
async def mirrored(harness: Harness) -> AsyncGenerator[HouseModel]:
    """Run the real link and the real mirror over it, and hand the mirror over once it serves."""
    model = HouseModel(harness.link, harness.clock, harness.telemetry)
    async with harness.running():
        mirror = asyncio.ensure_future(model.run())
        try:
            await harness.until(lambda: model.is_synced)
            yield model
        finally:
            mirror.cancel()
            await asyncio.gather(mirror, return_exceptions=True)


def resolved_by_name(name: str, snapshot: HouseSnapshot) -> tuple[ResolutionStatus, int]:
    resolver = TargetResolver(Harness().clock, RecordingTelemetry())
    resolution = resolver.resolve(TargetSelector(name=name), kitchen_node(), snapshot)
    return resolution.status, len(resolution.entities)


async def test_after_a_restart_the_lights_answer_to_their_names_again() -> None:
    async with restarted() as house:
        before = house.model.snapshot().entity(CEILING)
        assert before is not None
        assert before.name == CEILING, "no state yet: the entity id is all there is to go by"

        house.integration_loads(CEILING, "off", friendly_name="Kitchen Ceiling")
        house.integration_loads(
            SPEAKER, "playing", friendly_name="Kitchen Speaker", supported_features=16389
        )
        await house.harness.clock.settle()
        assert house.model.is_synced, "the mirror keeps serving while it learns the names"
        snapshot = await house.some_time_passes()

    assert resolved_by_name("kitchen ceiling", snapshot) == (ResolutionStatus.MATCHED, 1)
    speaker = snapshot.entity(SPEAKER)
    assert speaker is not None
    assert speaker.supported_features == PLAY_PAUSE_VOLUME
    assert narrow(INTENT_TABLE["HassMediaPause"], [speaker], snapshot) == (speaker,)


async def test_a_restored_state_without_a_name_is_replaced_by_the_real_one() -> None:
    # Home Assistant restores `unavailable` for an entity whose integration is still loading.
    dead = state_json(CEILING, "unavailable", restored=True, supported_features=0)
    restored: dict[str, Json] = {CEILING: dead}

    async with restarted(restored) as house:
        house.integration_loads(CEILING, "on", friendly_name="Kitchen Ceiling")
        snapshot = await house.some_time_passes()

    assert resolved_by_name("Kitchen Ceiling", snapshot) == (ResolutionStatus.MATCHED, 1)
    state = snapshot.state(CEILING)
    assert state is not None
    assert state.state == "on"


async def test_an_ordinary_state_change_costs_no_reload() -> None:
    known: dict[str, Json] = {CEILING: state_json(CEILING, "off", friendly_name="Kitchen Ceiling")}

    async with restarted(known) as house:
        loads = len(house.harness.transport.sent_of("config/entity_registry/list"))
        house.integration_loads(CEILING, "on", friendly_name="Kitchen Ceiling", brightness=128)
        snapshot = await house.some_time_passes()

        assert len(house.harness.transport.sent_of("config/entity_registry/list")) == loads
    state = snapshot.state(CEILING)
    assert state is not None
    assert state.state == "on"


async def test_one_odd_row_costs_its_own_entity_and_not_the_house() -> None:
    async with restarted({CEILING: state_json(CEILING, "off")}) as house:
        odd = entity_row("switch.boiler") | {"unique_id": None}
        rows = [odd, entity_row(CEILING, area_id="kitchen")]
        house.harness.transport.answer("config/entity_registry/list", rows)
        assert house.harness.transport.push_event("entity_registry_updated", {"action": "create"})
        snapshot = await house.some_time_passes()

    assert set(snapshot.entities) == {CEILING}
    told = house.harness.telemetry.events_named(LogEvent.HOUSE_SYNC_FINISHED)
    assert [event.fields["unreadable"] for event in told] == [0, 1]


def feature_mask_changes(house: RestartedHouse, features: int) -> None:
    """What Home Assistant sends when a player connects: the registry first, then the state."""
    old = {"supported_features": features - 1}
    changed = {"action": "update", "entity_id": SPEAKER, "changes": old}
    assert house.harness.transport.push_event("entity_registry_updated", changed)
    house.integration_loads(SPEAKER, "idle", supported_features=features)


async def test_a_speaker_that_keeps_coming_and_going_never_takes_the_house_away() -> None:
    async with restarted({CEILING: state_json(CEILING, "off")}) as house:
        for features in range(1, 41):  # ten seconds, four times a second
            feature_mask_changes(house, features)
            await house.harness.clock.settle()
            assert house.model.is_synced
            await house.harness.clock.advance(0.25)
        snapshot = await house.some_time_passes()

    speaker = snapshot.entity(SPEAKER)
    assert speaker is not None
    assert speaker.supported_features == 40, "it is still loaded, once it is quiet"
    assert not house.harness.telemetry.events_named(LogEvent.HOUSE_UNSYNCED)


LAMP = EntityId("light.lounge_lamp")
KITCHEN_ON = ServiceCall(HouseService.LIGHT_TURN_ON, (CEILING,))

# Every key Home Assistant 2026 lists for a row, written from its registry code and NOT recorded
# from a house: the codec reads a few of them by name and must not mind the rest.
_LISTED_TOO: Json = {
    "categories": {},
    "config_entry_id": "01JELMCOTTAGEHUE",
    "config_subentry_id": None,
    "created_at": 1761984000.0,
    "modified_at": 1772438400.123,
    "entity_category": None,
    "has_entity_name": True,
    "icon": None,
    "id": "3f0e9a5c7d1b4e2a8c6f",
    "options": {"conversation": {"should_expose": True}},
    "translation_key": None,
}
_LIT: Json = {
    "supported_color_modes": ["color_temp", "xy"],
    "color_mode": "xy",
    "brightness": 180,
    "hs_color": [28.4, 65.9],
    "rgb_color": [255, 167, 87],
    "effect_list": ["None", "candle"],
    "supported_features": 44,
}


async def test_across_a_restart_nothing_is_sent_blind_and_a_label_set_meanwhile_is_obeyed() -> None:
    harness = Harness()
    transport = harness.transport
    lamp_row = {**entity_row(LAMP, area_id="lounge", device_id="device-lamp"), **_LISTED_TOO}
    rows = [{**entity_row(CEILING, area_id="kitchen"), **_LISTED_TOO}, lamp_row]
    states = [
        state_json(CEILING, "off", friendly_name="Kitchen Ceiling", **_LIT),
        state_json(LAMP, "off", friendly_name="Lounge Lamp", **_LIT),
    ]
    transport.answer("config/entity_registry/list", rows)
    transport.answer("config/device_registry/list", [device_row("device-lamp", area_id="lounge")])
    transport.answer(
        "config/area_registry/list", [area_row("kitchen", "Kitchen"), area_row("lounge", "Lounge")]
    )
    transport.answer(
        "config/entity_registry/get_entries",
        lambda _: {row["entity_id"]: {**row, **extended_entry(row["entity_id"])} for row in rows},
    )
    transport.answer("get_states", states)
    transport.answer("call_service", {"context": {"id": "01HZX", "parent_id": None}})

    async with mirrored(harness) as model:
        voice = VoiceHa(
            harness.link,
            model,
            NeverRules.with_additions(),
            AuditedTargets(frozenset(), frozenset()),
            harness.telemetry,
            clock=harness.clock,
        )
        await voice.call_service(KITCHEN_ON)

        transport.drop()  # Home Assistant restarts ...
        await harness.until(lambda: harness.link.connection_id is None)
        lamp_row["labels"] = ["critical_power"]  # ... and meanwhile the owner labels the lamp
        with pytest.raises((HouseNotSyncedError, HouseUnavailableError)):
            await voice.call_service(KITCHEN_ON)
        assert len(transport.sent_of("call_service")) == 1, "nothing is sent into an outage"

        await harness.clock.advance(1)  # the back-off
        await harness.until(lambda: model.is_synced)
        assert model.snapshot().connection_id == harness.link.connection_id == "connection-2"
        await voice.call_service(KITCHEN_ON)
        with pytest.raises(NeverTierError) as refused:
            await voice.call_service(ServiceCall(HouseService.LIGHT_TURN_ON, (LAMP,)))

    assert refused.value.rule_id == "builtin.critical_power"
    calls = transport.sent_of("call_service")
    assert [call["target"] for call in calls] == [{"entity_id": [CEILING]}] * 2
    story = [frame["type"] for frame in transport.sent if frame["type"] in ("auth", "call_service")]
    assert story == ["auth", "call_service", "auth", "call_service"], "one call per connection"
    (blocked,) = harness.telemetry.events_named(LogEvent.HA_VOICE_BLOCKED)
    assert blocked.fields["rule_id"] == "builtin.critical_power"
