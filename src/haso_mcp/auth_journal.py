"""The auth journal: every 401 and 403, classified, logged, counted and audited in one place.

Identical failures are coalesced into one audit record a window, so the trail survives a flood.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from haso_house.domain import (
    AuditEvent,
    AuditKind,
    AuditRecord,
    Client,
    ClientId,
    KeyCheck,
    KeyStatus,
    Mount,
)
from haso_house.ports import (
    AuditCoalescer,
    AuditSink,
    AuthFailure,
    Clock,
    LogEvent,
    MetricName,
    Outgoing,
    Telemetry,
    record_all_within,
)

UNAUTHORIZED = 401
FORBIDDEN = 403

COALESCE_S = 60.0
"""At most one AUTH record per mount, reason and client is written in this many seconds."""

_AUDIT_EVENTS: Mapping[AuthFailure, AuditEvent] = MappingProxyType(
    {
        AuthFailure.MISSING: AuditEvent.MISSING_KEY,
        AuthFailure.UNKNOWN_KEY: AuditEvent.UNKNOWN_KEY,
        AuthFailure.EXPIRED_KEY: AuditEvent.EXPIRED_KEY,
        AuthFailure.SUSPENDED: AuditEvent.SUSPENDED,
        AuthFailure.WRONG_MOUNT: AuditEvent.WRONG_MOUNT,
    }
)
"""The audit trail's word for each failure. Complete: a test asserts every failure is here."""

type _TallyKey = tuple[Mount, AuditEvent, ClientId | None]


def classify(status: int, presented: bool, check: KeyCheck | None) -> AuthFailure | None:
    """Say why a request was answered `status`; None when that is not an authentication failure.

    The state of the key decides first; the status only matters for a valid key, whose every 403
    that is not `suspended` reads `wrong_mount` (also the SDK's refusal of an `Origin`).
    """
    if status not in (UNAUTHORIZED, FORBIDDEN):
        return None
    if not presented:
        return AuthFailure.MISSING
    if check is None or check.client is None or check.status is not KeyStatus.VALID:
        expired = check is not None and check.status is KeyStatus.EXPIRED
        return AuthFailure.EXPIRED_KEY if expired else AuthFailure.UNKNOWN_KEY
    if status == UNAUTHORIZED:
        return AuthFailure.UNKNOWN_KEY
    return AuthFailure.SUSPENDED if check.client.suspended else AuthFailure.WRONG_MOUNT


class AuthJournal:
    """Reports authentication failures: a log line and a counter each, and a coalesced audit trail.

    Nothing here raises, whatever the sink does. At most one record per mount, reason and client
    is written in `COALESCE_S` seconds.
    """

    def __init__(self, audit: AuditSink, clock: Clock, telemetry: Telemetry) -> None:
        self._audit = audit
        self._clock = clock
        self._telemetry = telemetry
        self._tallies = AuditCoalescer[_TallyKey](COALESCE_S)

    async def observe(
        self, mount: Mount | None, status: int, presented: bool, check: KeyCheck | None
    ) -> AuthFailure | None:
        """Take note of one answer the application gave; report it when it is an auth failure.

        The gate calls this for every answer, so that overdue tallies get written; `mount` None
        (a path outside the mounts) is never a failure. Never raises.
        """
        failure = classify(status, presented, check)
        if mount is None or failure is None:
            await self._put_on_record(self._tallies.due(self._clock.monotonic()))
            return None
        await self.report(mount, failure, None if check is None else check.client)
        return failure

    async def report(self, mount: Mount, failure: AuthFailure, client: Client | None) -> None:
        """Log, count and audit one classified failure. Never raises.

        `client` is the owner of the presented key when the key was recognised.
        """
        self._telemetry.event(LogEvent.AUTH_FAILED, mount=mount, failure=failure)
        self._telemetry.count(MetricName.AUTH_FAILURES, mount=mount, failure=failure)
        event = _AUDIT_EVENTS[failure]
        record = AuditRecord(
            at=self._clock.now(),
            kind=AuditKind.AUTH,
            event=event,
            mount=mount,
            client_id=None if client is None else client.client_id,
            client_kind=None if client is None else client.kind,
        )
        now = self._clock.monotonic()
        own = self._tallies.offer((mount, event, record.client_id), record, now)
        overdue = self._tallies.due(now)
        await self._put_on_record(overdue if own is None else [own, *overdue])

    async def flush(self) -> None:
        """Write every tally still waiting, whatever its window; for shutdown. Never raises."""
        await self._put_on_record(self._tallies.due(self._clock.monotonic(), even_open=True))

    async def _put_on_record(self, outgoing: list[Outgoing[_TallyKey]]) -> None:
        """Write the records within one bounded wait, however many there are."""
        await record_all_within(self._audit, outgoing, self._tallies, self._clock, self._telemetry)
