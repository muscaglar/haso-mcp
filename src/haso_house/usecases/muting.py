"""What `unmute` sets back on a media player that cannot mute: the volume it had before a mute.

Such a player (`mutes_by_volume`) is muted with a volume of 0, so its own state no longer says
how loud it was. The server keeps that volume here, read from the mirror just before the mute
ran, and every proposal carries what is to be set back to policy
(`ProposedAction.volumes_before_mute`), which plans the `unmute` with it, or sends that player
nothing (`volume_unknown`). One that was turned up by hand since is left at that. In memory only:
a restart forgets every volume (docs/CONTRACTS.md section 3.1, `act`). What it made of a run is
logged (`muting.remembered`: an outcome and a count, never an entity id).
"""

from __future__ import annotations

import math
from collections import Counter, OrderedDict
from collections.abc import Iterable, Iterator, Mapping
from types import MappingProxyType

from haso_house.domain import (
    ActionKind,
    ApprovedAction,
    EntityAction,
    EntityId,
    EntityState,
    HouseService,
    HouseSnapshot,
    ProposedWork,
)
from haso_house.ports import LogEvent, MutingOutcome, Telemetry

MAX_MUTED_VOLUMES = 64
"""Most players whose volume is kept; the one muted longest ago is dropped first."""

_PERCENT = 100
_M = MutingOutcome


def volume_percent(state: EntityState) -> float | None:
    """A media player's volume in percent, to one decimal, as `set_volume` takes it.

    None when its state says no volume, or one that is no fraction from 0 to 1.
    """
    level = state.attributes.get("volume_level")
    if isinstance(level, bool) or not isinstance(level, int | float):
        return None
    if not math.isfinite(level) or not 0 <= level <= 1:
        return None
    return round(level * _PERCENT, 1)


class MutedVolumes:
    """The volume each player that cannot mute had just before this server last muted it."""

    def __init__(self, telemetry: Telemetry, capacity: int = MAX_MUTED_VOLUMES) -> None:
        self._telemetry = telemetry
        self._capacity = capacity
        self._volumes: OrderedDict[EntityId, float] = OrderedDict()

    def remembered(self) -> Mapping[EntityId, float]:
        """The volume kept of each player, in percent. A copy: it never moves."""
        return MappingProxyType(dict(self._volumes))

    def to_set_back(self, snapshot: HouseSnapshot) -> Mapping[EntityId, float]:
        """What an `unmute` sets now, per player it remembers, in percent.

        A player that says a volume above 0 is no longer muted: somebody set it since, and an
        `unmute` leaves it at that. Its run then forgets what was kept, as any volume does.
        """
        now = {
            entity_id: volume_percent(state)
            for entity_id in self._volumes
            if (state := snapshot.state(entity_id)) is not None
        }
        return MappingProxyType({i: now.get(i) or kept for i, kept in self._volumes.items()})

    def after_run(
        self,
        work: ProposedWork,
        action: ApprovedAction,
        snapshot: HouseSnapshot,
        ran: Iterable[EntityId],
        touched: Iterable[EntityId] = (),
    ) -> Mapping[EntityId, float]:
        """Keep or forget the volume of each player the run that just ended sent a volume.

        `snapshot` is the one the run was decided on, so its volumes are those of just before;
        `ran` are the targets whose call was accepted, `touched` those it may have reached too.
        A `mute` keeps the volume a player had, of both: the player may be silent. One that was
        at 0 already keeps what was kept; one whose volume is unknown forgets it.
        Any other volume this server sets on a player forgets it (an `unmute`, a `set_volume`),
        but only once its call was ACCEPTED: until then the player may be silent still.
        Returns the volumes this run kept: what an `undo` of this very mute sets back.
        """
        muting = _is_mute(work)
        sent = frozenset(ran).union(touched if muting else ())
        kept: dict[EntityId, float] = {}
        tally = Counter[MutingOutcome]()
        for entity_id in _sent_a_volume(action, sent):
            if not muting:  # another volume: what was kept is no longer what it was at
                if self._volumes.pop(entity_id, None) is not None:
                    tally[_M.FORGOTTEN] += 1
                continue
            state = snapshot.state(entity_id)
            before = None if state is None else volume_percent(state)
            if before == 0:
                tally[_M.ALREADY_MUTED] += 1  # muted already: what was kept is still its volume
                continue
            self._volumes.pop(entity_id, None)  # the newest now, or forgotten
            if before is None:
                tally[_M.NO_VOLUME] += 1
            else:
                self._volumes[entity_id] = kept[entity_id] = before
                tally[_M.KEPT] += 1
        while len(self._volumes) > self._capacity:
            self._volumes.popitem(last=False)
            tally[_M.DROPPED] += 1
        for outcome in MutingOutcome:  # one line per outcome the run had, in a fixed order
            if tally[outcome]:
                self._say(outcome, tally[outcome])
        return MappingProxyType(kept)

    def hung_up(
        self, work: ProposedWork, action: ApprovedAction, snapshot: HouseSnapshot
    ) -> Mapping[EntityId, float] | None:
        """`after_run` of a `mute` whose caller hung up, taken as done although it still runs.

        None for any other work: only its end tells whether what is kept may be forgotten.
        """
        if not _is_mute(work):
            return None
        return self.after_run(work, action, snapshot, action.entity_ids)

    def _say(self, outcome: MutingOutcome, entity_count: int) -> None:
        self._telemetry.event(
            LogEvent.MUTING_REMEMBERED, outcome=outcome, entity_count=entity_count
        )


def _is_mute(work: ProposedWork) -> bool:
    return isinstance(work, EntityAction) and work.kind is ActionKind.MUTE


def _sent_a_volume(action: ApprovedAction, sent: frozenset[EntityId]) -> Iterator[EntityId]:
    """The targets of the action's `volume_set` calls that are among `sent`.

    A player that CAN mute is sent `volume_mute`, which leaves its volume as it was.
    """
    for call in action.calls:
        if call.service is HouseService.MEDIA_VOLUME_SET:
            yield from (entity_id for entity_id in call.entity_ids if entity_id in sent)
