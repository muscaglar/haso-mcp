"""The in-memory house's memory: state history, numeric statistics, logbook and system log."""

from __future__ import annotations

from datetime import datetime

from haso_house.domain.diagnostics import SystemLogEntry, SystemLogLevel
from haso_house.domain.entities import EntityState
from haso_house.domain.readings import LogbookEntry, NumericSummary, RecorderWindow, StateSample


class FakeRecorder:
    """Remembers every state the in-memory house has been in, and answers recorder reads from it.

    The house feeds it through `remember`; a test can also back-fill the past with `remember`
    directly, to ask "when was the porch light last on?" without living through it.
    """

    def __init__(self) -> None:
        self._samples: list[StateSample] = []
        self._names: dict[str, str] = {}
        self._system_log: list[SystemLogEntry] = []

    def remember(self, state: EntityState, name: str | None = None) -> None:
        """Add one point of history, at `state.last_changed`."""
        self._samples.append(StateSample(state.entity_id, state.state, state.last_changed))
        if name is not None:
            self._names[state.entity_id] = name

    def log_problem(
        self, at: datetime, source: str, message: str, level: SystemLogLevel = SystemLogLevel.ERROR
    ) -> None:
        """Add an entry to the imitation system log."""
        self._system_log.append(SystemLogEntry(at, level, source, message))

    def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        """Return the remembered samples inside `window`: the newest `max_rows`, oldest first."""
        inside = [sample for sample in self._samples if _covers(window, sample)]
        return tuple(sorted(inside, key=lambda sample: sample.at)[-window.max_rows :])

    def statistics(self, window: RecorderWindow) -> tuple[NumericSummary, ...]:
        """Return min, max and mean per entity with numeric samples in `window`."""
        summaries: list[NumericSummary] = []
        for entity_id in window.entity_ids:
            values = [
                float(sample.state)
                for sample in self.history(window)
                if sample.entity_id == entity_id and _is_number(sample.state)
            ]
            if values:
                mean = sum(values) / len(values)
                summaries.append(NumericSummary(entity_id, min(values), max(values), mean))
        return tuple(summaries)

    def logbook(self, window: RecorderWindow) -> tuple[LogbookEntry, ...]:
        """Return one logbook line per remembered change inside `window`, oldest first."""
        return tuple(
            LogbookEntry(
                at=sample.at,
                name=self._names.get(sample.entity_id, sample.entity_id),
                message=f"changed to {sample.state}",
                entity_id=sample.entity_id,
            )
            for sample in self.history(window)
        )

    def system_log(self) -> tuple[SystemLogEntry, ...]:
        """Return the imitation system log, newest first."""
        return tuple(sorted(self._system_log, key=lambda entry: entry.at, reverse=True))


def _covers(window: RecorderWindow, sample: StateSample) -> bool:
    return sample.entity_id in window.entity_ids and window.start <= sample.at <= window.end


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True
