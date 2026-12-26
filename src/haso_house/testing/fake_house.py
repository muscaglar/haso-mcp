"""An in-memory Home Assistant: registries, states, service effects, recorder and recogniser."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime

from haso_house.domain import (
    COLOR_MODES,
    Area,
    AreaId,
    CalendarEvent,
    Entity,
    EntityId,
    EntityState,
    EventOrigin,
    ForecastKind,
    HouseRegistries,
    HouseService,
    JsonObject,
    JsonValue,
    LogbookEntry,
    NumericSummary,
    PhonePush,
    Recognition,
    RecognitionSource,
    RecorderWindow,
    RegistryChanged,
    RegistryKind,
    ServiceCall,
    StateChanged,
    StateSample,
    SystemLogEntry,
    SystemLogLevel,
)
from haso_house.ports import Clock

_S = HouseService

_STATE_AFTER: Mapping[HouseService, str] = {
    _S.LIGHT_TURN_ON: "on",
    _S.LIGHT_TURN_OFF: "off",
    _S.MEDIA_PLAY: "playing",
    _S.MEDIA_PAUSE: "paused",
    _S.MEDIA_STOP: "idle",
    _S.COVER_OPEN: "open",
    _S.COVER_CLOSE: "closed",
    _S.VACUUM_START: "cleaning",
    _S.VACUUM_RETURN_TO_BASE: "returning",
}

# The keys are Home Assistant's own service data field names, which the service table must produce.
_ATTRIBUTE_OF: Mapping[str, str] = {
    "volume_level": "volume_level",
    "is_volume_muted": "is_volume_muted",
    "temperature": "temperature",
    "position": "current_position",
}

_FULL_BRIGHTNESS = 255
_PERCENT = 100
_DEAD = "unavailable"
"""The state of an entity whose device does not answer; Home Assistant skips it in a call."""


def state_after(service: HouseService, data: JsonObject, current: str, at: datetime) -> str:
    """Return the state an entity is in once `service` has run on it."""
    if service is _S.SCENE_TURN_ON:
        return at.isoformat()
    if service is _S.CLIMATE_SET_HVAC_MODE:
        return str(data.get("hvac_mode", current))
    if service is _S.COVER_SET_POSITION:
        position = data.get("position")
        return "open" if isinstance(position, int | float) and position > 0 else "closed"
    return _STATE_AFTER.get(service, current)


def attributes_after(data: JsonObject, current: JsonObject) -> dict[str, JsonValue]:
    """Return the entity's attributes once service data has been applied to them.

    A light that is sent a white or a colour reports it in the colour mode it shows it in.
    """
    attributes = dict(current)
    for key, value in data.items():
        if key in _ATTRIBUTE_OF:
            attributes[_ATTRIBUTE_OF[key]] = value
    percent = data.get("brightness_pct")
    if isinstance(percent, int | float):
        attributes["brightness"] = round(percent * _FULL_BRIGHTNESS / _PERCENT)
    kelvin = data.get("color_temp_kelvin")
    if isinstance(kelvin, int | float):
        attributes |= {"color_mode": "color_temp", "color_temp_kelvin": kelvin}
    color = data.get("rgb_color")
    if isinstance(color, Sequence) and not isinstance(color, str):
        attributes |= {"color_mode": _color_mode(current), "rgb_color": list(color)}
    return attributes


def _color_mode(current: JsonObject) -> str:
    """The colour mode a light shows a colour in: the first of its own, else `hs`."""
    modes = current.get("supported_color_modes")
    listed = modes if isinstance(modes, Sequence) and not isinstance(modes, str) else ()
    return next((mode for mode in listed if isinstance(mode, str) and mode in COLOR_MODES), "hs")


class FakeRecorder:
    """Remembers every state the in-memory house has been in, and answers recorder reads from it.

    The house feeds it; a test may also back-fill the past with `remember`.
    """

    def __init__(self) -> None:
        self._samples: list[StateSample] = []
        self._names: dict[str, str] = {}
        self._system_log: list[SystemLogEntry] = []

    def remember(self, state: EntityState, name: str | None = None) -> None:
        """Add one point of history, at `state.last_changed`."""
        self._samples.append(StateSample(state.entity_id, state.state, state.last_changed))
        if name is not None:
            self._names[state.entity_id] = name

    def log_problem(
        self, at: datetime, source: str, message: str, level: SystemLogLevel = SystemLogLevel.ERROR
    ) -> None:
        """Add an entry to the imitation system log."""
        self._system_log.append(SystemLogEntry(at, level, source, message))

    def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        """Return history shaped like Home Assistant's reply: the newest `max_rows`, oldest first.

        Per entity, first the state it had when the window BEGAN, stamped with the window's start.
        """
        rows: list[StateSample] = []
        for entity_id in window.entity_ids:
            own = sorted(self._of(entity_id, window.end), key=lambda sample: sample.at)
            before = [sample for sample in own if sample.at <= window.start]
            if before:
                rows.append(StateSample(entity_id, before[-1].state, window.start))
            rows += [sample for sample in own if sample.at > window.start]
        return tuple(sorted(rows, key=lambda sample: sample.at)[-window.max_rows :])

    def statistics(self, window: RecorderWindow) -> tuple[NumericSummary, ...]:
        """Return min, max and mean per entity with numeric samples in `window`."""
        summaries: list[NumericSummary] = []
        for entity_id in window.entity_ids:
            values = [
                float(sample.state)
                for sample in self._changes(window)
                if sample.entity_id == entity_id and _is_number(sample.state)
            ]
            if values:
                mean = sum(values) / len(values)
                summaries.append(NumericSummary(entity_id, min(values), max(values), mean))
        return tuple(summaries)

    def logbook(self, window: RecorderWindow) -> tuple[LogbookEntry, ...]:
        """Return one logbook line per remembered change inside `window`, oldest first."""
        return tuple(
            LogbookEntry(
                at=sample.at,
                name=self._names.get(sample.entity_id, sample.entity_id),
                message=f"changed to {sample.state}",
                entity_id=sample.entity_id,
            )
            for sample in self._changes(window)
        )

    def system_log(self) -> tuple[SystemLogEntry, ...]:
        """Return the imitation system log, newest first."""
        return tuple(sorted(self._system_log, key=lambda entry: entry.at, reverse=True))

    def _of(self, entity_id: str, until: datetime) -> list[StateSample]:
        return [s for s in self._samples if s.entity_id == entity_id and s.at <= until]

    def _changes(self, window: RecorderWindow) -> list[StateSample]:
        """The remembered changes INSIDE `window`, oldest first, the newest `max_rows` of them."""
        inside = [
            sample
            for entity_id in window.entity_ids
            for sample in self._of(entity_id, window.end)
            if sample.at >= window.start
        ]
        return sorted(inside, key=lambda sample: sample.at)[-window.max_rows :]


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


type HouseSubscriber = Callable[[StateChanged | RegistryChanged], None]


class FakeHouse:
    """The house behind a `FakeHaLink`. Holds no policy: it does whatever it is told.

    `service_calls` lists every call it accepted, in order; `recorder` holds its history;
    `calendars` holds the events a test gave each calendar (the asked window is not applied);
    `forecasts` the RAW rows a weather entity's provider sends, per kind of forecast;
    `todo_lists` the RAW rows of each to-do list, completed ones included; `phones` the
    `service_data` each phone's notify action received, by action (an action that is no key does
    not exist); `core_config` the RAW answer of `get_config`, Home Assistant's own configuration
    (empty: no location is set); `script_runs` every script started with variables, as
    `script.turn_on` starts one, in order.
    """

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._areas: dict[AreaId, Area] = {}
        self._entities: dict[EntityId, Entity] = {}
        self._unreadable: set[EntityId] = set()
        self._states: dict[EntityId, EntityState] = {}
        self._sentences: dict[str, Recognition] = {}
        self._area_implicit: set[str] = set()
        self._subscribers: list[HouseSubscriber] = []
        self.recorder = FakeRecorder()
        self.service_calls: list[ServiceCall] = []
        self.calendars: dict[EntityId, list[CalendarEvent]] = {}
        self.forecasts: dict[EntityId, dict[ForecastKind, JsonValue]] = {}
        self.todo_lists: dict[EntityId, list[dict[str, JsonValue]]] = {}
        self.phones: dict[str, list[dict[str, JsonValue]]] = {}
        self.core_config: dict[str, JsonValue] = {}
        self.script_runs: list[tuple[EntityId, dict[str, JsonValue]]] = []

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

    def appear(self, entity: Entity, state: str) -> StateChanged:
        """Add an entity while somebody watches: its first state change has NO state before it.

        The registry event that Home Assistant also fires is left to `update_entity`.
        """
        self.add_entity(entity, state)
        first, now = self._states[entity.entity_id], self._clock.now()
        event = StateChanged(entity.entity_id, None, first, now, EventOrigin.LOCAL)
        self._tell(event)
        return event

    def subscribe(self, subscriber: HouseSubscriber) -> None:
        """Be told of every state and registry change from now on."""
        self._subscribers.append(subscriber)

    def registries(self) -> HouseRegistries:
        """Return every entity and area, as a fresh registry load would."""
        read = (e for entity_id, e in self._entities.items() if entity_id not in self._unreadable)
        return HouseRegistries(
            tuple(read), tuple(self._areas.values()), frozenset(self._unreadable)
        )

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
        /,  # a group and a scene have an ATTRIBUTE called `entity_id`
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
        """Give an entity a new entity id, as an owner can; platform and unique id stay the same."""
        entity = self._entities.pop(entity_id)
        state = self._states.pop(entity_id)
        self._entities[new_entity_id] = replace(entity, entity_id=new_entity_id)
        self._states[new_entity_id] = replace(state, entity_id=new_entity_id)
        self._tell(RegistryChanged(RegistryKind.ENTITY, self._clock.now()))

    def remove(self, entity_id: EntityId) -> None:
        """Take an entity out of the registry, as deleting its device does, and fire the event."""
        del self._entities[entity_id]
        del self._states[entity_id]
        self._tell(RegistryChanged(RegistryKind.ENTITY, self._clock.now()))

    def lose_state(self, entity_id: EntityId) -> None:
        """Take an entity's state away and leave its registry entry. Silent, like `add_entity`.

        So it is while Home Assistant starts, until the entity's integration has loaded.
        """
        del self._states[entity_id]

    def garble(self, entity_id: EntityId) -> None:
        """Have an entity's registry row be one that cannot be read, and fire the event.

        The house has the entity as before, and moves it when it is told to.
        """
        self._unreadable.add(entity_id)
        self._tell(RegistryChanged(RegistryKind.ENTITY, self._clock.now()))

    def update_entity(self, entity: Entity) -> None:
        """Replace an entity's registry entry (a new area, new labels) and fire the event."""
        self._entities[entity.entity_id] = entity
        self._tell(RegistryChanged(RegistryKind.ENTITY, self._clock.now()))

    def script_sentence(
        self, text: str, recognition: Recognition, *, needs_area_context: bool = False
    ) -> None:
        """Teach the imitation recogniser one sentence. Matching ignores case and outer spaces.

        With `needs_area_context` it matches only when the request names a device.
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

    def add_todo_item(self, entity_id: EntityId, summary: str) -> None:
        """Append an open item under a uid of the house's own. `KeyError` for an unknown list.

        A list that is `unavailable` is skipped in silence, as `carry_out` skips a dead target.
        """
        rows = self.todo_lists[entity_id]
        if self._is_dead(entity_id):
            return
        rows.append({"summary": summary, "uid": f"item-{len(rows)}", "status": "needs_action"})

    def complete_todo_item(self, entity_id: EntityId, item: str) -> None:
        """Tick the item with this uid, else with this summary. `KeyError` when there is none.

        A list that is `unavailable` is skipped in silence, as `carry_out` skips a dead target.
        """
        rows = self.todo_lists[entity_id]
        if self._is_dead(entity_id):
            return
        by_uid = [row for row in rows if row.get("uid") == item]
        found = by_uid or [row for row in rows if row.get("summary") == item]
        if not found:
            raise KeyError(item)
        found[0]["status"] = "completed"

    def notify(self, action: str, push: PhonePush) -> None:
        """Take a push for the phone behind `action`, kept as the codec writes it.

        `KeyError` for an action the house does not have, which Home Assistant answers `not_found`.
        """
        sent: dict[str, JsonValue] = {"message": push.message}
        if push.title is not None:
            sent["title"] = push.title
        sent["data"] = push.data
        self.phones[action].append(sent)

    def start_script(self, entity_id: EntityId, variables: Mapping[str, JsonValue]) -> None:
        """Start a script with these variables and remember it; nothing waits for it to end.

        Raises `KeyError` for a script the house does not have. The script's own steps are not
        imitated: what it does is the owner's, and no state changes here. A script that is
        `unavailable` (its last edit does not validate) is skipped in silence, as in Home Assistant.
        """
        if entity_id not in self._entities:
            raise KeyError(entity_id)
        if self._is_dead(entity_id):
            return
        self.script_runs.append((entity_id, dict(variables)))

    def carry_out(self, call: ServiceCall) -> None:
        """Do what a service call says to every target that is alive, and remember the call.

        A target whose state is `unavailable`, or that has none yet, is skipped in silence and the
        call still succeeds, as in Home Assistant: a dead device never obeys. `unknown` is NOT
        dead (a scene that never ran). Raises `KeyError` for a target the house does not know.
        """
        unknown = [entity_id for entity_id in call.entity_ids if entity_id not in self._entities]
        if unknown:
            raise KeyError(unknown[0])
        self.service_calls.append(call)
        now = self._clock.now()
        for entity_id in call.entity_ids:
            if self._is_dead(entity_id):
                continue
            current = self._states[entity_id]
            state = state_after(call.service, call.data, current.state, now)
            attributes = attributes_after(call.data, current.attributes)
            self._apply(entity_id, state, attributes, EventOrigin.LOCAL)

    def _is_dead(self, entity_id: EntityId) -> bool:
        state = self._states.get(entity_id)
        if state is None:  # not judged when a test gave a to-do list and no entity for it
            return entity_id in self._entities
        return state.state == _DEAD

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
