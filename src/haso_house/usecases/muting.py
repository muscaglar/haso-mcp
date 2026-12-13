"""What `unmute` sets back on a media player that cannot mute: the volume it had before a mute.

Such a player (`mutes_by_volume`) is muted with a volume of 0, so its own state no longer says
how loud it was. The server keeps that volume here, read from the mirror just before the mute
ran, and every proposal carries what is kept to policy (`ProposedAction.volumes_before_mute`),
which plans the `unmute` with it or refuses it as `volume_unknown`. In memory only: a restart
forgets every volume (docs/CONTRACTS.md section 3.1, `act`).
"""

from __future__ import annotations

import math
from collections import OrderedDict
from collections.abc import Iterable, Mapping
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

MAX_MUTED_VOLUMES = 64
"""Most players whose volume is kept; the one muted longest ago is dropped first."""

_PERCENT = 100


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

    def __init__(self, capacity: int = MAX_MUTED_VOLUMES) -> None:
        self._capacity = capacity
        self._volumes: OrderedDict[EntityId, float] = OrderedDict()

    def remembered(self) -> Mapping[EntityId, float]:
        """What an `unmute` would set back now, per player, in percent. A copy: it never moves."""
        return MappingProxyType(dict(self._volumes))

    def after_run(
        self,
        work: ProposedWork,
        action: ApprovedAction,
        snapshot: HouseSnapshot,
        ran: Iterable[EntityId],
    ) -> None:
        """Keep or forget the volume of each player the run that just ended sent a volume.

        `snapshot` is the one the run was decided on, so its volumes are those of just before;
        `ran` are the targets whose call was accepted. A `mute` keeps the volume a player had.
        One that was at 0 already keeps what was kept; one whose volume is unknown forgets it.
        Any other volume this server sets on a player forgets it: an `unmute`, a `set_volume`.
        """
        accepted = frozenset(ran)
        muting = isinstance(work, EntityAction) and work.kind is ActionKind.MUTE
        for call in action.calls:
            if call.service is not HouseService.MEDIA_VOLUME_SET:
                continue  # a player that CAN mute is sent `volume_mute`, which keeps its volume
            for entity_id in (e for e in call.entity_ids if e in accepted):
                state = snapshot.state(entity_id)
                before = volume_percent(state) if muting and state is not None else None
                if muting and before == 0:
                    continue  # muted already: what was kept is still the volume it was at
                self._keep(entity_id, before)

    def _keep(self, entity_id: EntityId, volume: float | None) -> None:
        """Make `volume` what an `unmute` sets back; None forgets. The oldest goes past capacity."""
        self._volumes.pop(entity_id, None)
        if volume is None:
            return
        self._volumes[entity_id] = volume
        while len(self._volumes) > self._capacity:
            self._volumes.popitem(last=False)
