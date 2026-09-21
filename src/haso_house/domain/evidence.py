"""Proof that a confirmation happened: a soft answer from the client, or witnessed evidence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from haso_house.domain.entities import EntityRef
from haso_house.domain.ids import ChallengeId, ClientId, EntityId


class EventOrigin(StrEnum):
    """Where Home Assistant says an event came from.

    Only LOCAL events count as evidence. A REMOTE event can be injected by anyone who holds an
    integration's webhook credentials, so it proves nothing about a person being in the room.
    """

    LOCAL = "local"
    REMOTE = "remote"


class EvidenceKind(StrEnum):
    """The kinds of witness this version understands."""

    ENTITY_EDGE = "entity_edge"
    """An off-to-on edge of the entity pinned to the client by platform and unique id."""


@dataclass(frozen=True, slots=True)
class Evidence:
    """Something the SERVER observed through Home Assistant that shows a person confirmed.

    It is never built from anything a client sent. ONLY `haso_house.witness` constructs one (a
    meta-test enforces that), after checking every evidence rule: pinned entity, off-to-on edge
    from a real `off`, the entity available beforehand, LOCAL origin, confirmed against live
    state. The challenge ledger additionally requires `observed_at` to fall between the
    challenge's mint and its deadline, and is the only thing that hands evidence onwards (inside
    a `ConfirmedChallenge`). The policy engine and `ApprovedAction` still check that it belongs to
    the approved client and its pin, is LOCAL and is fresh: three layers, none trusting another.

    Attributes:
        kind: Which kind of witness produced it.
        client_id: The client whose pinned witness this is.
        witness: The pinned identity that was observed.
        entity_id: The entity id that identity carried when observed (for the audit record).
        observed_at: When Home Assistant fired the event (UTC).
        origin: Always LOCAL for accepted evidence; recorded so the audit trail can show it.
    """

    kind: EvidenceKind
    client_id: ClientId
    witness: EntityRef
    entity_id: EntityId
    observed_at: datetime
    origin: EventOrigin


@dataclass(frozen=True, slots=True)
class SoftConfirmation:
    """The client's own "yes" to a soft confirmation.

    It shows only that the client answered. It defeats a television talking to the node; it does
    not defeat a compromised node, which is why it is accepted for the KEY_ALONE tier only.
    """

    challenge_id: ChallengeId
    accepted_at: datetime


type ConfirmationProof = SoftConfirmation | Evidence
"""What the challenge ledger hands back when a challenge is consumed."""
