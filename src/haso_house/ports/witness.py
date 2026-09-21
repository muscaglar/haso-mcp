"""The witness source port: one way of turning something the SERVER saw into `Evidence`."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from haso_house.domain.clients import Client
from haso_house.domain.evidence import Evidence, EvidenceKind
from haso_house.domain.house_events import StateChanged
from haso_house.domain.snapshot import HouseSnapshot


class WitnessSource(Protocol):
    """A kind of witness. v0.1 has one: `haso_house.witness.EntityEdgeWitness`.

    The witness watcher feeds every state change to every source and offers whatever evidence
    comes back to the challenge ledger. A source decides only whether an event is GENUINE
    evidence for some client. Whether a challenge is waiting for it, and whether it came after
    the mint and before the deadline, is the ledger's decision. Later kinds (a Zigbee remote, a
    phone approval) are new implementations of this port, not changes to the watcher.
    """

    @property
    def kind(self) -> EvidenceKind:
        """The kind of evidence this source produces."""
        ...

    async def examine(
        self, event: StateChanged, clients: Sequence[Client], snapshot: HouseSnapshot
    ) -> Evidence | None:
        """Return evidence when `event` is a genuine confirmation for one of `clients`, else None.

        A pin belongs to exactly one client (the clients document refuses a shared one), so an
        event can be evidence for at most one of them.

        The rules for an entity edge, ALL of which must hold: the entity is the one pinned to the
        client by platform and unique id (never by entity id); the change is from exactly `off`
        to exactly `on`; the entity had been `off`, hence available, for at least 10 seconds
        before; Home Assistant reports the event's origin as LOCAL; and Home Assistant, asked
        directly, agrees the state is `on`. Nothing a client sent is ever looked at.

        A rejected event is logged and counted with the rule that failed. Failing to reach Home
        Assistant for the last check rejects the event: this method does not raise.
        """
        ...
