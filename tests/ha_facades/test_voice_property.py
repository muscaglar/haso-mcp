"""PROPERTY: whatever VoiceHa is handed, only checked frames of the frozen table reach the link.

The oracle below is written from docs/CONTRACTS.md section 8, NOT from `NeverRules`, so that the
property compares two independent readings of the NEVER list instead of the code with itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain.entities import Entity, EntityRef
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ha_requests import CallService, HaRequest
from haso_house.domain.ids import EntityId, entity_domain, parse_entity_id
from haso_house.domain.json_types import JsonObject
from haso_house.domain.never import NeverRule, NeverRules
from haso_house.domain.policy_rules import AuditedTargets
from haso_house.domain.services import SERVICE_DATA, TARGET_KEYS, HouseService, ServiceCall
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ha.voice_ha import VoiceHa
from haso_house.ports.ha_roles import ActuationBlockedError
from haso_house.ports.telemetry_events import LogEvent
from haso_house.testing.builders import make_entity
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.fake_ha_link import FakeHaLink
from haso_house.testing.fake_house import FakeHouse
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_house.testing.static_house import StaticHouseView
from tests.ha_facades.voice_rig import FIRST_CONNECTION, Impostor, forged_call

_FORBIDDEN_DOMAINS = frozenset(
    {
        "lock", "alarm_control_panel", "camera", "device_tracker", "person", "siren", "valve",
        "button", "automation", "update",
    }
)  # fmt: skip
_ENTRY_COVER_CLASSES = frozenset({None, "garage", "door", "gate"})
_ACTUATABLE_DOMAINS = sorted({service.domain for service in HouseService})
_DOMAINS = [
    *_ACTUATABLE_DOMAINS * 2,
    *["script", "scene"] * 4,
    "switch",
    *sorted(_FORBIDDEN_DOMAINS),
]
_DEVICE_CLASSES = [None, "garage", "door", "gate", "blind", "curtain", "tv"]
_LABEL_SETS: list[tuple[str, ...]] = [(), (), (), ("haso_witness",), ("critical_power",)]
_PLATFORMS = ["hue", "demo", "intercom", "script", "homeassistant"]
_S = HouseService
_SERVICES_OF: Mapping[str, list[HouseService]] = {
    domain: [service for service in _S if service.domain == domain]
    for domain in _ACTUATABLE_DOMAINS
}
_DATA_THAT_FITS: Mapping[HouseService, JsonObject] = {
    _S.LIGHT_TURN_ON: {"brightness_pct": 40},
    _S.MEDIA_VOLUME_SET: {"volume_level": 0.3},
    _S.MEDIA_VOLUME_MUTE: {"is_volume_muted": True},
    _S.CLIMATE_SET_TEMPERATURE: {"temperature": 20.5},
    _S.CLIMATE_SET_HVAC_MODE: {"hvac_mode": "heat"},
    _S.COVER_SET_POSITION: {"position": 50},
}
_FORGED_DATA: list[object] = [
    {},
    {},
    {"entity_id": "all"},
    {"area_id": "hallway"},
    {"device_id": "device-front-door"},
    {"label_id": "critical_power"},
    {"floor_id": "ground"},
    {"brightness_pct": 40},
    {"position": 500},
    {Impostor("entity_id", looks_like="brightness_pct"): 40},
    {7: 40},
    ["brightness_pct"],
    None,
]
_FORGED_SERVICES: list[object] = [*HouseService, "lock.unlock", ("lock", "unlock"), None]
_SHAPELESS_TARGETS: list[object] = [None, 7, ["light.thing_0"], ("light", "thing_0")]


@dataclass(frozen=True)
class _World:
    """A generated house, the owner's rules for it, and one call to try against them."""

    entities: Mapping[EntityId, Entity]
    known: frozenset[EntityId]
    pinned: frozenset[EntityRef]
    audited: frozenset[EntityRef]
    call: ServiceCall
    honest: bool

    def allows(self, service: HouseService, entity_id: EntityId) -> bool:
        """The oracle: may `service` run on this id, going by the documented rules alone?"""
        entity = self.entities.get(entity_id)
        if entity is None or entity_id not in self.known:
            return False
        if entity.domain in _FORBIDDEN_DOMAINS or "critical_power" in entity.labels:
            return False
        if entity.domain == "cover" and entity.device_class in _ENTRY_COVER_CLASSES:
            return False
        if entity.ref in self.pinned:
            return False
        if service in (_S.SCRIPT_TURN_ON, _S.SCENE_TURN_ON):
            return entity.ref in self.audited
        return True


@st.composite
def _worlds(draw: st.DrawFn) -> _World:
    entities: dict[EntityId, Entity] = {}
    for number in range(draw(st.integers(1, 10))):
        entity = make_entity(
            f"{draw(st.sampled_from(_DOMAINS))}.thing_{number}",
            platform=draw(st.sampled_from(_PLATFORMS)),
            device_class=draw(st.sampled_from(_DEVICE_CLASSES)),
            labels=draw(st.sampled_from(_LABEL_SETS)),
        )
        entities[entity.entity_id] = entity
    ids = sorted(entities)
    known = frozenset(i for i in ids if draw(st.integers(0, 4)) > 0)
    pinned = frozenset(entities[i].ref for i in ids if draw(st.integers(0, 4)) == 0)
    audited = frozenset(entities[i].ref for i in ids if draw(st.booleans()))
    honest = draw(st.booleans())
    call = draw(_honest_calls(ids) if honest else _forged_calls(ids))
    return _World(entities, known, pinned, audited, call, honest)


@st.composite
def _honest_calls(draw: st.DrawFn, ids: list[EntityId]) -> ServiceCall:
    # Start from an entity the house HAS whenever it has one a service exists for, so that most
    # examples are decided by the rules and not by "no such entity".
    reachable = [i for i in ids if entity_domain(i) in _SERVICES_OF]
    if reachable:
        first = draw(st.sampled_from(reachable))
        service = draw(st.sampled_from(_SERVICES_OF[entity_domain(first)]))
    else:
        service = draw(st.sampled_from(list(HouseService)))
        first = EntityId(f"{service.domain}.nowhere")
    others = [i for i in ids if entity_domain(i) == service.domain]
    others.append(EntityId(f"{service.domain}.nowhere"))
    more = draw(st.lists(st.sampled_from(others), max_size=3))
    targets = tuple(dict.fromkeys([first, *more]))
    return ServiceCall(service, targets, _DATA_THAT_FITS.get(service, {}))


@st.composite
def _forged_calls(draw: st.DrawFn, ids: list[EntityId]) -> ServiceCall:
    if draw(st.integers(0, 2)) == 0:
        return draw(_honest_calls_in_disguise(ids))
    # Mostly ids the house has, so that the rules decide. Now and then something that is no id.
    plain = st.sampled_from([*ids, "all", "light.*"])
    target = st.one_of(*[plain] * 9, st.sampled_from(_SHAPELESS_TARGETS))
    targets = st.lists(target, max_size=4)
    return forged_call(
        draw(st.sampled_from(_FORGED_SERVICES)),
        draw(st.one_of(*[targets] * 9, st.none())),
        draw(st.sampled_from(_FORGED_DATA)),
    )


@st.composite
def _honest_calls_in_disguise(draw: st.DrawFn, ids: list[EntityId]) -> ServiceCall:
    # A call that is honest in every respect but one: some targets carry the TEXT of another
    # entity of the domain, and only pass for themselves when a dictionary looks them up.
    honest = draw(_honest_calls(ids))
    texts = [i for i in ids if entity_domain(i) == honest.service.domain] or list(honest.entity_ids)
    disguised = [
        Impostor(draw(st.sampled_from(texts)), looks_like=target) if draw(st.booleans()) else target
        for target in honest.entity_ids
    ]
    return forged_call(honest.service, disguised, dict(honest.data))


def _facade_over(world: _World) -> tuple[VoiceHa, FakeHaLink, RecordingTelemetry]:
    clock = FakeClock()
    house = FakeHouse(clock)
    for entity in world.entities.values():
        house.add_entity(entity)
    link = FakeHaLink(house, clock)
    snapshot = HouseSnapshot.build(
        entities=[world.entities[entity_id] for entity_id in sorted(world.known)],
        areas=(),
        states=(),
        synced_at=clock.now(),
        connection_id=FIRST_CONNECTION,
    )
    pins = tuple(
        NeverRule(f"pin.{n}", domain=ref.domain, platform=ref.platform, unique_id=ref.unique_id)
        for n, ref in enumerate(sorted(world.pinned, key=lambda ref: ref.unique_id))
    )
    audited = AuditedTargets(
        scripts=frozenset(ref for ref in world.audited if ref.domain == "script"),
        scenes=frozenset(ref for ref in world.audited if ref.domain == "scene"),
    )
    telemetry = RecordingTelemetry()
    voice = VoiceHa(
        link, StaticHouseView(snapshot), NeverRules.with_additions(pins), audited, telemetry
    )
    return voice, link, telemetry


def _assert_inside_the_frozen_table(request: HaRequest[Any], world: _World) -> None:
    assert isinstance(request, CallService)
    sent = request.call
    assert type(sent) is ServiceCall
    assert type(sent.service) is HouseService
    assert isinstance(sent.entity_ids, tuple)
    assert sent.entity_ids
    for part in (*sent.entity_ids, *sent.data):
        assert type(part) is str, "a look-alike would pass every lookup below"
    assert not set(sent.data) & TARGET_KEYS
    assert set(sent.data) <= set(SERVICE_DATA[sent.service])
    for entity_id in sent.entity_ids:
        assert parse_entity_id(entity_id) == entity_id, "one explicit, concrete entity id"
        assert entity_domain(entity_id) == sent.service.domain
        assert world.allows(sent.service, entity_id)


@settings(max_examples=400, deadline=None, database=None)
@given(world=_worlds())
async def test_only_checked_frames_of_the_frozen_table_ever_reach_the_link(world: _World) -> None:
    voice, link, telemetry = _facade_over(world)
    refused: Exception | None = None

    try:
        await voice.call_service(world.call)
    except (ActuationBlockedError, InvalidValueError) as error:
        refused = error

    for request in link.asked:
        _assert_inside_the_frozen_table(request, world)
    assert len(link.asked) == (0 if refused else 1)
    blocks = telemetry.events_named(LogEvent.HA_VOICE_BLOCKED)
    assert len(blocks) == (1 if refused else 0), "whatever the facade refuses, it reports"
    if world.honest:
        honest = world.call
        allowed = all(world.allows(honest.service, entity_id) for entity_id in honest.entity_ids)
        assert (refused is None) == allowed, "an honest call is sent if and only if it may be"
        assert refused is None or isinstance(refused, ActuationBlockedError)
