"""An audit sink a test can put in trouble, the ways a disk gets into trouble."""

from __future__ import annotations

import asyncio

from haso_house.domain.audit import AuditRecord


class TroubledSink:
    """An `AuditSink` that writes to a list until a test stalls or breaks it.

    Attributes:
        records: Everything that reached the trail, oldest first.
        stalled: While True, a write never finishes, as on a disk that hangs.
        error: While set, a write raises it.
        started: How many writes were attempted.
        cancelled: How many of them were cancelled while they hung.
    """

    def __init__(self) -> None:
        self.records: list[AuditRecord] = []
        self.stalled = False
        self.error: Exception | None = None
        self.started = 0
        self.cancelled = 0

    @property
    def counts(self) -> list[int | None]:
        """The `count` of every record on the trail, oldest first."""
        return [record.count for record in self.records]

    async def record(self, record: AuditRecord) -> None:
        self.started += 1
        if self.error is not None:
            raise self.error
        if self.stalled:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        self.records.append(record)

    async def tail(self, limit: int) -> tuple[AuditRecord, ...]:
        return tuple(self.records[-limit:]) if limit > 0 else ()
