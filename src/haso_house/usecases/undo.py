"""Undo: what is remembered of each client's last executed action, and what puts it back.

The state of every target is read from the mirror BEFORE the executor acts and kept, in memory,
for five minutes. `undo` turns it into an ordinary `EntityAction`, so the inverse meets scope,
NEVER, clamps, tiers, taint and rate limits like any other request: undo is no way round policy.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType

from haso_house.domain import (
    COLOR_MODES,
    REPLAY_WINDOW_S,
    ActionKind,
    ActuationRef,
    ClientId,
    DecisionId,
    Entity,
    EntityAction,
    EntityId,
    EntityState,
    ExecutionReport,
    HouseSnapshot,
    IdempotencyKey,
    LightLook,
    ProposedWork,
    lit_percent,
    mutes_by_volume,
    rgb_of,
)
from haso_house.ports import Clock, LogEvent, Telemetry, UndoOutcome
from haso_house.usecases.muting import volume_percent

UNDO_WINDOW_S = 300.0
"""How long after it ran an action can still be undone."""

UNDONE = "Undone."

UNDONE_WITHIN_BOUNDS = "I put it back as far as I'm allowed to."
"""What `undo` says when a clamp kept the old value away: "Undone." would not be true."""

_PERCENT = 100
_PLAIN_MODES = frozenset({"onoff", "brightness", "white"})
_DEAD = "unavailable"
"""Exactly this state: the device does not answer, so the call to it fails and changes nothing."""


@dataclass(frozen=True, slots=True)
class Restore:
    """A state written as the action that leads to it: what `undo` asks for to bring it back.

    `look` is how a light looked, for a `set_light`: its brightness and its colour or white.
    """

    kind: ActionKind
    value: float | None = None
    look: LightLook | None = None


type _Reader = Callable[[EntityState], Restore | None]
"""Reads the state an entity was in as a `Restore`; None when the state does not tell."""

_K = ActionKind
_POWER = {"on": Restore(_K.TURN_ON), "off": Restore(_K.TURN_OFF)}
_TRANSPORT = {"playing": Restore(_K.MEDIA_PLAY), "paused": Restore(_K.MEDIA_PAUSE)}


def _number(state: EntityState, attribute: str) -> float | None:
    value = state.attributes.get(attribute)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value)


def _level(attribute: str, kind: ActionKind, scale: float = 1.0) -> _Reader:
    """A reader of one numeric attribute, in the unit the action kind takes its value in."""

    def read(state: EntityState) -> Restore | None:
        level = _number(state, attribute)
        return None if level is None else Restore(kind, round(level * scale, 1))

    return read


def _brightness(state: EntityState) -> Restore | None:
    level = _number(state, "brightness")
    if state.state == "on" and level is not None:
        return Restore(_K.SET_BRIGHTNESS, lit_percent(level))
    return Restore(_K.TURN_OFF) if state.state == "off" else None


def _look(state: EntityState) -> Restore | None:
    """How a light looked, in the colour mode it was in: what puts a `set_light` back.

    A colour or a white of a colour temperature that the state does not tell is no state at all,
    and leaves the action `not_undoable`.
    """
    if state.state != "on":
        return Restore(_K.TURN_OFF) if state.state == "off" else None
    level = _number(state, "brightness")
    brightness = None if level is None else lit_percent(level)
    mode = state.attributes.get("color_mode")
    if mode in _PLAIN_MODES:  # a light that shows no colour and no white of its own
        return Restore(_K.TURN_ON) if brightness is None else Restore(_K.SET_BRIGHTNESS, brightness)
    if mode == "color_temp":
        kelvin = _number(state, "color_temp_kelvin")
        look = None if kelvin is None else LightLook(brightness, color_temp=kelvin)
    elif mode in COLOR_MODES:
        color = rgb_of(state.attributes.get("rgb_color"))
        look = None if color is None else LightLook(brightness, color=color)
    else:  # lit, and not saying how: Home Assistant always does, so nothing is guessed
        return None
    return None if look is None else Restore(_K.SET_LIGHT, look=look)


def _mute(state: EntityState) -> Restore | None:
    muted = state.attributes.get("is_volume_muted")
    return Restore(_K.MUTE if muted else _K.UNMUTE) if isinstance(muted, bool) else None


_position = _level("current_position", _K.SET_POSITION)

_READERS: Mapping[ActionKind, _Reader] = MappingProxyType(
    {
        _K.TURN_ON: lambda state: _POWER.get(state.state),
        _K.TURN_OFF: lambda state: _POWER.get(state.state),
        _K.SET_BRIGHTNESS: _brightness,
        _K.SET_LIGHT: _look,
        _K.SET_VOLUME: _level("volume_level", _K.SET_VOLUME, _PERCENT),
        _K.MUTE: _mute,
        _K.UNMUTE: _mute,
        _K.MEDIA_PLAY: lambda state: _TRANSPORT.get(state.state),
        _K.MEDIA_PAUSE: lambda state: _TRANSPORT.get(state.state),
        _K.SET_TEMPERATURE: _level("temperature", _K.SET_TEMPERATURE),
        _K.SET_POSITION: _position,
        _K.OPEN: _position,
        _K.CLOSE: _position,
    }
)
"""THE table of undoable action kinds: each with the reader of the state it changes.

A kind without a row (a scene, a routine, a skipped track, a vacuum) is `not_undoable`. One row
makes another kind undoable, provided some action kind can bring that state back.
"""


def _by_volume(state: EntityState, *, unmuting: bool) -> Restore | None:
    """A player that cannot mute, before a mute or an unmute: both are a volume it is sent.

    At 0 it was muted. Above 0, a mute is put back by `unmute`, which sets that very volume again
    (the mute keeps it), so a mute of players at different volumes has ONE inverse; an unmute is
    put back by the volume itself.
    """
    volume = volume_percent(state)
    if volume is None:
        return None
    if volume == 0:
        return Restore(_K.MUTE)
    return Restore(_K.SET_VOLUME, volume) if unmuting else Restore(_K.UNMUTE)


_BY_VOLUME: Mapping[ActionKind, _Reader] = MappingProxyType(
    {
        _K.MUTE: lambda state: _by_volume(state, unmuting=False),
        _K.UNMUTE: lambda state: _by_volume(state, unmuting=True),
    }
)
"""The readers of a mute and an unmute of a player that cannot mute (`mutes_by_volume`)."""


def _reader(kind: ActionKind, entity: Entity | None) -> _Reader:
    """The reader of `kind` for `entity`: of its volume, for a player that cannot mute."""
    by_volume = entity is not None and mutes_by_volume(entity)
    return _BY_VOLUME[kind] if by_volume and kind in _BY_VOLUME else _READERS[kind]


def prior_of(
    work: ProposedWork, snapshot: HouseSnapshot, entity_ids: Iterable[EntityId]
) -> Mapping[EntityId, Restore] | None:
    """What would put each target back, read from the mirror; None when the work is not undoable.

    `entity_ids` are the APPROVED targets: a group's members, not the group. A target the work
    leaves as it was (a light that is on already, a device that does not answer) needs no
    restoring and is left out.
    """
    if not isinstance(work, EntityAction) or work.kind not in _READERS:
        return None
    value = work.value if isinstance(work.value, int | float) else None
    asked = Restore(work.kind, value, work.look)
    found: dict[EntityId, Restore] = {}
    for entity_id in entity_ids:
        state = snapshot.state(entity_id)
        if state is not None and state.state == _DEAD:
            continue  # it will be a failed target, and must not make the others `not_undoable`
        reader = _reader(work.kind, snapshot.entity(entity_id))
        restore = None if state is None else reader(state)
        if restore is None:
            return None
        if restore != asked:
            found[entity_id] = restore
    return found


_NO_RUN = DecisionId("no-run")
"""What a scene that was saved stands under: policy decided no run, so there is no id to match."""

_NO_VOLUMES: Mapping[EntityId, float] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class Undoable:
    """A client's last executed action, as `undo` sees it. `restore` None: it cannot be undone.

    `volumes` are those a `mute` of players that cannot mute found, in percent: what its inverse,
    an `unmute`, sets back, as the undo of a `set_volume` sets back the volume it found.
    `running`: it was sent to the house and has not ended, so nobody knows yet what it changed.
    `unanswered`: every target of a run of which a call was never answered, else none.
    """

    decision_id: DecisionId
    entity_ids: tuple[EntityId, ...]
    restore: Restore | None
    forget_at: float
    undone_by: IdempotencyKey | None = None
    volumes: Mapping[EntityId, float] = _NO_VOLUMES
    running: bool = False
    unanswered: frozenset[EntityId] = frozenset()


class UndoMemory:
    """Each client's LAST executed action, for five minutes. In memory: a restart forgets it.

    An action counts from the moment it is SENT, not from the moment it ends: while it runs there
    is nothing to undo, for "undo that" means it and not the one before; and of two that overlap
    the one asked last is the last, whichever ends first. One in which nothing can have changed
    gives the place back to the one before.

    It logs what it made of every run (`undo.remembered`: an outcome and a count, never an entity
    id), so that the log of a client says why a later `undo` was refused.
    """

    def __init__(self, clock: Clock, telemetry: Telemetry) -> None:
        self._clock = clock
        self._telemetry = telemetry
        self._actions: dict[ClientId, tuple[Undoable, ...]] = {}
        """Per client, in the order they were sent: at most one that ended, then those running."""

    def begin(self, client_id: ClientId, ref: ActuationRef, decision_id: DecisionId) -> None:
        """Make the action that is about to be sent the client's last. An `undo` is not one."""
        if ref.undo_of is None:
            forget_at = self._clock.monotonic() + UNDO_WINDOW_S
            running = Undoable(decision_id, (), None, forget_at, running=True)
            self._actions[client_id] = (*self._actions.get(client_id, ()), running)

    def drop(self, client_id: ClientId, decision_id: DecisionId) -> None:
        """Take back a `begin`: nothing was sent, or nothing can have changed."""
        self._put(client_id, decision_id, None)

    def after_run(
        self,
        client_id: ClientId,
        ref: ActuationRef,
        report: ExecutionReport,
        prior: Mapping[EntityId, Restore] | None,
        *,
        dispatched: float,
        volumes: Mapping[EntityId, float] = _NO_VOLUMES,
    ) -> None:
        """File what the run that just ended changed; `prior` is `prior_of` it.

        A run in which nothing can have changed leaves what was remembered before it. One whose
        call was never answered MAY have changed its target, so it counts: putting back a light
        that never changed does no harm, and putting back the light before it does.
        A person who heard "it didn't respond" says it once more, and that run finds everything as
        asked: "undo that" then means what the unanswered one changed (`_said_again`).
        `dispatched` is the monotonic time just before the executor was asked, which is never
        later than its replay window began. `volumes` are those the run's `mute` found, as
        `MutedVolumes.after_run` kept them.
        """
        if ref.undo_of is not None:
            if not report.executed_ids:
                self.release(client_id, ref)  # no call was accepted: it is not undone
                return
            for earlier in self._actions.get(client_id, ()):
                if earlier.decision_id == ref.undo_of:
                    # One level only: it is not undone twice. It is kept just for as long as the
                    # executor REPLAYS this key; after that the key would run the inverse again.
                    forget_at = min(earlier.forget_at, dispatched + REPLAY_WINDOW_S)
                    undone = replace(earlier, undone_by=ref.idempotency_key, forget_at=forget_at)
                    self._swap(client_id, earlier, undone)
                    self._say(UndoOutcome.UNDONE)
            return
        touched = report.touched_ids
        if not touched:
            self.drop(client_id, report.decision_id)
            return
        kept = {} if prior is None else {e: prior[e] for e in touched if e in prior}
        states = set(kept.values())
        if prior is None:
            outcome = UndoOutcome.NOT_UNDOABLE
        elif len(states) == 1:
            outcome = UndoOutcome.REMEMBERED
        else:  # ONE inverse action or none: targets that were in different states have none
            outcome = UndoOutcome.MIXED_STATES if states else UndoOutcome.UNCHANGED
        remembered = outcome is UndoOutcome.REMEMBERED
        restore, ids = (states.pop(), tuple(kept)) if remembered else (None, ())
        now = self._clock.monotonic()
        # Every target was as asked: nothing to put back, and not the action before it either.
        forget_at = now if outcome is UndoOutcome.UNCHANGED else now + UNDO_WINDOW_S
        found = MappingProxyType({e: v for e, v in volumes.items() if e in ids})
        targets, none = frozenset(touched), frozenset[EntityId]()
        lost = none if targets.isdisjoint(report.failed_ids) else targets
        ended = Undoable(
            report.decision_id, ids, restore, forget_at, volumes=found, unanswered=lost
        )
        if outcome is UndoOutcome.UNCHANGED:
            ended = self._said_again(client_id, targets, ended)
        if self._put(client_id, report.decision_id, ended):
            self._say(outcome, len(kept))

    def _said_again(
        self, client_id: ClientId, targets: frozenset[EntityId], repeat: Undoable
    ) -> Undoable:
        """What a run that found all its `targets` as asked leaves to undo: `repeat`, so nothing.

        Unless the action before it was never answered and had the same targets: then that one,
        until a repeat of it is answered. After an answered one there is nothing, as ever.
        """
        earlier = next(iter(self._actions.get(client_id, ())), repeat)
        if earlier.undone_by is None and earlier.unanswered == targets:
            return replace(earlier, unanswered=repeat.unanswered)
        return repeat

    def not_undoable(self, client_id: ClientId) -> None:
        """Make something that was no run, and has no inverse, the client's last action."""
        forget_at = self._clock.monotonic() + UNDO_WINDOW_S
        self._actions[client_id] = (Undoable(_NO_RUN, (), None, forget_at),)
        self._say(UndoOutcome.NOT_UNDOABLE)

    def last(self, client_id: ClientId, key: IdempotencyKey) -> Undoable | None:
        """What an `undo` under `key` reverses; None when there is nothing (left) to undo."""
        entry = self._newest(client_id)
        if entry is None or self._clock.monotonic() >= entry.forget_at:
            self._actions.pop(client_id, None)
            return None
        if entry.running:
            return None
        # One level only. The key that undid it may ask again: the executor replays its report.
        return entry if entry.undone_by in (None, key) else None

    def claim(self, client_id: ClientId, ref: ActuationRef) -> bool:
        """Make `ref` THE undo of what it reverses, just before it runs. False: another key has.

        `last` is read before admission and policy, which await: two undos in flight both saw
        "not undone yet". This check and its mark have no await between them.
        """
        entry = self._newest(client_id)
        if entry is None or entry.decision_id != ref.undo_of:
            return False  # forgotten, or another action was sent since `last` was read
        if entry.undone_by not in (None, ref.idempotency_key):
            return False
        self._swap(client_id, entry, replace(entry, undone_by=ref.idempotency_key))
        return True

    def hung_up(self) -> None:
        """Say that a caller hung up on its run: there is nothing to undo until that run ends."""
        self._say(UndoOutcome.FORGOTTEN)

    def release(self, client_id: ClientId, ref: ActuationRef) -> None:
        """Give back a claim whose run changed nothing, so that another key may try."""
        for entry in self._actions.get(client_id, ()):
            if (entry.decision_id, entry.undone_by) == (ref.undo_of, ref.idempotency_key):
                self._swap(client_id, entry, replace(entry, undone_by=None))

    def _newest(self, client_id: ClientId) -> Undoable | None:
        return next(reversed(self._actions.get(client_id, ())), None)

    def _put(self, client_id: ClientId, decision_id: DecisionId, ended: Undoable | None) -> bool:
        """Put `ended` in the place of its own run, and drop what was sent before it.

        None drops only the run. False: a newer action has ended already, so it is not the last.
        """
        actions = self._actions.get(client_id, ())
        for place, entry in enumerate(actions):
            if entry.running and entry.decision_id == decision_id:
                after = actions[place + 1 :]
                self._actions[client_id] = (
                    (*actions[:place], *after) if ended is None else (ended, *after)
                )
                return True
        return False

    def _swap(self, client_id: ClientId, entry: Undoable, by: Undoable) -> None:
        actions = self._actions[client_id]
        self._actions[client_id] = tuple(by if held is entry else held for held in actions)

    def _say(self, outcome: UndoOutcome, entity_count: int = 0) -> None:
        self._telemetry.event(LogEvent.UNDO_REMEMBERED, outcome=outcome, entity_count=entity_count)
