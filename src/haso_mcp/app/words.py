"""The server's own hand on the audit trail: what was said leaves it after `audit_text_days`."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from haso_house.audit import forget_words
from haso_house.ports import AuditWriteError, Clock, LogEvent, Telemetry

_BETWEEN_PASSES_S = 86_400.0


@dataclass(frozen=True, slots=True)
class OldWords:
    """Takes out what was said more than `days` days ago: once at the start, then once a day."""

    path: Path
    days: int
    clock: Clock
    telemetry: Telemetry

    async def run(self) -> None:
        """Run until cancelled. A pass that fails is logged, and tried again the next day."""
        while True:
            before = self.clock.now() - timedelta(days=self.days)
            try:
                records = await asyncio.to_thread(forget_words, self.path, before=before)
            except (AuditWriteError, RuntimeError) as error:  # no disk, or no thread to spare
                reason = type(error.__cause__ or error).__name__
                self.telemetry.event(LogEvent.AUDIT_WORDS_FAILED, error_type=reason)
            else:
                if records:
                    self.telemetry.event(LogEvent.AUDIT_WORDS_FORGOTTEN, lines=records)
            await self.clock.sleep(_BETWEEN_PASSES_S)
