"""Execution reports: what actually happened to each entity of an approved action."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from haso_house.domain.ids import DecisionId, EntityId
from haso_house.domain.services import HouseService


class CallStatus(StrEnum):
    """How one entity's service call ended. Bounded, so it is safe as a metric label."""

    EXECUTED = "executed"
    """Home Assistant accepted the call."""

    FAILED = "failed"
    """Home Assistant answered with an error."""

    TIMED_OUT = "timed_out"
    """No answer within the per-call timeout. The device may still act later."""

    BLOCKED = "blocked"
    """The actuation facade refused the call on its own re-check. Always a bug upstream."""

    UNAVAILABLE = "unavailable"
    """The connection to Home Assistant was down."""


@dataclass(frozen=True, slots=True)
class EntityOutcome:
    """The result for one entity.

    Attributes:
        entity_id: The target.
        service: The service that was called on it.
        status: How the call ended.
        error_code: A short stable code from the house port when not EXECUTED; never free text
            from a third party.
    """

    entity_id: EntityId
    service: HouseService
    status: CallStatus
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class ExecutionReport:
    """Everything that happened when an approved action ran.

    Attributes:
        decision_id: The approval that was executed.
        outcomes: One entry per entity per call, in dispatch order.
        started_at: When dispatch began (UTC).
        finished_at: When the last call ended or timed out (UTC).
        replayed: True when this is the stored report of an earlier identical request (same
            client, idempotency key and arguments); nothing was called again.
    """

    decision_id: DecisionId
    outcomes: tuple[EntityOutcome, ...]
    started_at: datetime
    finished_at: datetime
    replayed: bool = False

    @property
    def executed_ids(self) -> tuple[EntityId, ...]:
        """Entities whose every call was accepted, in order, without duplicates."""
        failed = set(self.failed_ids)
        ordered = dict.fromkeys(outcome.entity_id for outcome in self.outcomes)
        return tuple(entity_id for entity_id in ordered if entity_id not in failed)

    @property
    def failed_ids(self) -> tuple[EntityId, ...]:
        """Entities with at least one call that was not accepted, in order, without duplicates."""
        failed = (o.entity_id for o in self.outcomes if o.status is not CallStatus.EXECUTED)
        return tuple(dict.fromkeys(failed))

    @property
    def is_complete(self) -> bool:
        """True when every call was accepted."""
        return not self.failed_ids

    @property
    def is_total_failure(self) -> bool:
        """True when no entity was changed at all."""
        return not self.executed_ids
