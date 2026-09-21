"""An in-memory house: registries, states, a scripted recogniser, and the events a change causes.

`FakeHouse` plays the part of Home Assistant itself. `FakeHaLink` plays the connection to it.
A test changes the house (`set_state`, `press`, `rename`) and the house tells whoever subscribed,
just as Home Assistant fires events. `haso_house.testing.elm_cottage` builds a furnished one.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from haso_house.domain.entities import Area, Entity, EntityState
from haso_house.domain.evidence import EventOrigin
from haso_house.domain.ha_requests import HouseRegistries
from haso_house.domain.house_events import RegistryChanged, RegistryKind, StateChanged
from haso_house.domain.ids import AreaId, EntityId
from haso_house.domain.json_types import JsonObject, JsonValue
from haso_house.domain.recognition import Recognition, RecognitionSource
from haso_house.domain.services import ServiceCall
from haso_house.ports.clock import Clock
from haso_house.testing.fake_recorder import FakeRecorder
from haso_house.testing.service_effects import attributes_after, state_after

type HouseSubscriber = Callable[[StateChanged | RegistryChanged], None]


class FakeHouse:
    """The house behind a `FakeHaLink`. Holds no policy: it does whatever it is told.

    Attributes:
        recorder: History, statistics, logbook and system log of this house.
        service_calls: Every service call the house carried out, in order.
    """

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._areas: dict[AreaId, Area] = {}
        self._entities: dict[EntityId, Entity] = {}
        self._states: dict[EntityId, EntityState] = {}
        self._sentences: dict[str, Recognition] = {}
        self._area_implicit: set[str] = set()
        self._subscribers: list[HouseSubscriber] = []
        self.recorder = FakeRecorder()
        self.service_calls: list[ServiceCall] = []

    def add_area(self, area: Area) -> None:
        """Add a room. Silent: furnish the house before anyone subscribes."""
        self._areas[area.area_id] = area

    def add_entity(self, entity: Entity, state: str = "off", **attributes: JsonValue) -> None:
        """Add an entity with its first state. Silent, like `add_area`."""
        now = self._clock.now()
        self._entities[entity.entity_id] = entity
        first = EntityState(entity.entity_id, state, now, now, attributes)
        self._states[entity.entity_id] = first
        self.recorder.remember(first, entity.name)

    def subscribe(self, subscriber: HouseSubscriber) -> None:
        """Be told of every state and registry change from now on."""
        self._subscribers.append(subscriber)

    def registries(self) -> HouseRegistries:
        """Return every entity and area, as a fresh registry load would."""
        return HouseRegistries(tuple(self._entities.values()), tuple(self._areas.values()))

    def states(self) -> tuple[EntityState, ...]:
        """Return the current state of every entity."""
        return tuple(self._states.values())

    def state_of(self, entity_id: EntityId) -> EntityState | None:
        """Return one entity's current state, or None when the house has no such entity."""
        return self._states.get(entity_id)

    def set_state(
        self,
        entity_id: EntityId,
        state: str,
        *,
        origin: EventOrigin = EventOrigin.LOCAL,
        **attributes: JsonValue,
    ) -> StateChanged:
        """Change an entity's state and fire the event. `origin=REMOTE` imitates a forged event.

        Attributes given here replace the ones of the same name; the others are kept.
        `last_changed` moves only when the state string itself changes, as in Home Assistant.
        """
        merged = {**self._states[entity_id].attributes, **attributes}
        return self._apply(entity_id, state, merged, origin)

    def press(
        self, entity_id: EntityId, *, origin: EventOrigin = EventOrigin.LOCAL
    ) -> StateChanged:
        """Press a witness button: an off-to-on edge. Call `release` before pressing it again."""
        return self.set_state(entity_id, "on", origin=origin)

    def release(self, entity_id: EntityId) -> StateChanged:
        """Let go of a witness button: back to `off`."""
        return self.set_state(entity_id, "off")

    def rename(self, entity_id: EntityId, new_entity_id: EntityId) -> None:
        """Give an entity a new entity id, as an owner can in the user interface.

        Platform and unique id stay the same, which is the whole point of keying rules by them.
        """
        entity = self._entities.pop(entity_id)
        state = self._states.pop(entity_id)
        self._entities[new_entity_id] = replace(entity, entity_id=new_entity_id)
        self._states[new_entity_id] = replace(state, entity_id=new_entity_id)
        self._tell(RegistryChanged(RegistryKind.ENTITY, self._clock.now()))

    def update_entity(self, entity: Entity) -> None:
        """Replace an entity's registry entry (a new area, new labels) and fire the event."""
        self._entities[entity.entity_id] = entity
        self._tell(RegistryChanged(RegistryKind.ENTITY, self._clock.now()))

    def script_sentence(
        self, text: str, recognition: Recognition, *, needs_area_context: bool = False
    ) -> None:
        """Teach the imitation recogniser one sentence. Matching ignores case and outer spaces.

        With `needs_area_context` the sentence matches only when the request names a device, as
        Home Assistant's own area-less sentences ("turn on the lights") do.
        """
        self._sentences[_normalised(text)] = recognition
        if needs_area_context:
            self._area_implicit.add(_normalised(text))

    def recognise(self, text: str, device_id: str | None = None) -> Recognition:
        """Return the scripted recognition of `text`, or "nothing matched"."""
        key = _normalised(text)
        if key in self._area_implicit and device_id is None:
            return Recognition(RecognitionSource.NONE)
        return self._sentences.get(key, Recognition(RecognitionSource.NONE))

    def carry_out(self, call: ServiceCall) -> None:
        """Do what a service call says to every one of its targets, and remember the call.

        A target the house does not know raises `KeyError`, which `FakeHaLink` reports the way
        Home Assistant would.
        """
        unknown = [entity_id for entity_id in call.entity_ids if entity_id not in self._states]
        if unknown:
            raise KeyError(unknown[0])
        self.service_calls.append(call)
        now = self._clock.now()
        for entity_id in call.entity_ids:
            current = self._states[entity_id]
            state = state_after(call.service, call.data, current.state, now)
            attributes = attributes_after(call.data, current.attributes)
            self._apply(entity_id, state, attributes, EventOrigin.LOCAL)

    def _apply(
        self, entity_id: EntityId, state: str, attributes: JsonObject, origin: EventOrigin
    ) -> StateChanged:
        old = self._states[entity_id]
        now = self._clock.now()
        changed_at = now if state != old.state else old.last_changed
        new = EntityState(entity_id, state, changed_at, now, attributes)
        self._states[entity_id] = new
        if state != old.state:
            self.recorder.remember(new, self._entities[entity_id].name)
        event = StateChanged(entity_id, old, new, now, origin)
        self._tell(event)
        return event

    def _tell(self, event: StateChanged | RegistryChanged) -> None:
        for subscriber in list(self._subscribers):
            subscriber(event)


def _normalised(text: str) -> str:
    return " ".join(text.lower().split())
