"""`UncheckedHa`: every role port, passed straight through to a link, with NO policy re-check.

The real facades (`haso_house.ha.voice_ha` and friends) restrict and re-check. This double does
neither, on purpose: it lets the consumers of the role ports (the executor, the fast path, the
read and operator services, the witness watcher) be tested against the in-memory house without
the real facades existing. It must never be used to test that something is BLOCKED, and it cannot
reach production: import-linter forbids importing `haso_house.testing` from anywhere else.
"""

from __future__ import annotations

from collections.abc import Callable

from haso_house.domain.diagnostics import SystemLogEntry
from haso_house.domain.entities import EntityState
from haso_house.domain.ha_requests import (
    CallService,
    FetchHistory,
    FetchLogbook,
    FetchState,
    FetchStatistics,
    FetchSystemLog,
    RecogniseSentence,
)
from haso_house.domain.house_events import HouseEvent, StateChanged
from haso_house.domain.ids import EntityId
from haso_house.domain.readings import LogbookEntry, NumericSummary, RecorderWindow, StateSample
from haso_house.domain.recognition import Recognition
from haso_house.domain.services import ServiceCall
from haso_house.ports.ha_link import HaLink, Unsubscribe


class UncheckedHa:
    """Every role port over one `HaLink`, unchecked. Test-only.

    Implements `ServiceCaller`, `SentenceRecogniser`, `RecorderReader`, `DiagnosticsReader` and
    `WitnessFeed`. Every request gets the same `timeout_s`.
    """

    def __init__(self, link: HaLink, *, timeout_s: float = 5.0) -> None:
        self._link = link
        self._timeout_s = timeout_s

    async def call_service(self, call: ServiceCall) -> None:
        """Send the call as it is. No NEVER re-check happens here."""
        await self._link.ask(CallService(call), timeout_s=self._timeout_s)

    async def recognise(
        self, text: str, language: str, device_id: str | None = None
    ) -> Recognition:
        """Ask the link what the sentence would do."""
        request = RecogniseSentence(text, language, device_id)
        return await self._link.ask(request, timeout_s=self._timeout_s)

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        """Read state history through the link."""
        return await self._link.ask(FetchHistory(window), timeout_s=self._timeout_s)

    async def statistics(self, window: RecorderWindow) -> tuple[NumericSummary, ...]:
        """Read numeric statistics through the link."""
        return await self._link.ask(FetchStatistics(window), timeout_s=self._timeout_s)

    async def logbook(self, window: RecorderWindow) -> tuple[LogbookEntry, ...]:
        """Read logbook lines through the link."""
        return await self._link.ask(FetchLogbook(window), timeout_s=self._timeout_s)

    async def system_log(self) -> tuple[SystemLogEntry, ...]:
        """Read the system log through the link."""
        return await self._link.ask(FetchSystemLog(), timeout_s=self._timeout_s)

    def watch(self, listener: Callable[[StateChanged], None]) -> Unsubscribe:
        """Forward the link's state changes, and nothing else, to `listener`."""

        def only_state_changes(event: HouseEvent) -> None:
            if isinstance(event, StateChanged):
                listener(event)

        return self._link.listen(only_state_changes)

    async def current_state(self, entity_id: EntityId) -> EntityState | None:
        """Ask the link for one entity's state right now."""
        return await self._link.ask(FetchState(entity_id), timeout_s=self._timeout_s)
