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

from haso_house.domain import (
    SERVICE_DATA,
    TARGET_KEYS,
    AuditedTargets,
    CallService,
    Entity,
    EntityId,
    EntityRef,
    HaRequest,
    HouseService,
    HouseSnapshot,
    InvalidValueError,
    JsonObject,
    NeverRule,
    NeverRules,
    ServiceCall,
    entity_domain,
    parse_entity_id,
)
from haso_house.ha import VoiceHa
from haso_house.ports import ActuationBlockedError, LogEvent
from haso_house.testing import (
    FakeClock,
    FakeHaLink,
    FakeHouse,
    RecordingTelemetry,
    StaticHouseView,
    make_entity,
    make_state,
)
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
    sets: Mapping[EntityId, tuple[EntityId, ...]]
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
        if service is _S.SCENE_TURN_ON:
            return entity.ref in self.audited and self._sets_only_lights(entity)
        return service is not _S.SCRIPT_TURN_ON or entity.ref in self.audited

    def _sets_only_lights(self, scene: Entity) -> bool:
        if scene.entity_id not in self.sets:  # Home Assistant's own scenes say what they set
            return scene.ref.platform != "homeassistant"
        return all(
            entity_domain(member) == "light"
            and not (
                member in self.known
                and (
                    self.entities[member].ref in self.pinned
                    or "critical_power" in self.entities[member].labels
                )
            )
            for member in self.sets[scene.entity_id]
        )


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
    members = st.lists(st.sampled_from(ids), max_size=3).map(tuple)
    scenes = (i for i in ids if entity_domain(i) == "scene")
    sets = {i: draw(members) for i in scenes if draw(st.integers(0, 3)) > 0}
    honest = draw(st.booleans())
    call = draw(_honest_calls(ids) if honest else _forged_calls(ids))
    return _World(entities, known, pinned, audited, sets, call, honest)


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
    states = {entity_id: make_state(entity_id, "unknown") for entity_id in world.known}
    states |= {
        scene: make_state(scene, "unknown", entity_id=[*m]) for scene, m in world.sets.items()
    }
    snapshot = HouseSnapshot.build(
        entities=[world.entities[entity_id] for entity_id in sorted(world.known)],
        areas=(),
        states=states.values(),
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
        link,
        StaticHouseView(snapshot),
        NeverRules.with_additions(pins),
        audited,
        telemetry,
        clock=clock,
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
