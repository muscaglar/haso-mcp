"""The telemetry port: the one way code reports what it is doing.

Logs, spans and metrics go through this port so that business code never imports a logging or
tracing library, and so that tests can assert on what was emitted. Every name comes from a closed
catalogue (`telemetry_events`, `telemetry_metrics`) that mirrors docs/TELEMETRY.md; adding a name
means adding it in both places, and a meta-test keeps them equal.

The production implementation (`haso_house.telemetry.facade`) fans out to structlog, OpenTelemetry
and Prometheus, fails open and is time-bounded: telemetry must never break the work it observes.
The test implementation (`haso_house.testing.recording_telemetry`) is strict instead: it raises on
an undeclared field, label or context key, so a contract slip fails a test rather than shipping.
"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractContextManager
from enum import Enum
from typing import Protocol

from haso_house.ports.telemetry_events import LogEvent, SpanName
from haso_house.ports.telemetry_metrics import LabelValue, MetricName

type TelemetryValue = str | int | float | bool | Enum | Sequence[str] | None
"""What a log field or span attribute may hold. Never a secret, never what a person said."""


class Span(Protocol):
    """A unit of work in progress, as handed out by `Telemetry.span`."""

    def set(self, **attributes: TelemetryValue) -> None:
        """Add attributes learned while the work ran (its outcome, a count).

        Only attributes the catalogue declares for this span are allowed.
        """
        ...


class Telemetry(Protocol):
    """Structured logs, traces and metrics behind one small interface.

    All methods are synchronous, cheap and never raise in production. None of them may be given a
    secret, a token, audio, or free text from a person or a third party; see the redaction rules
    in docs/TELEMETRY.md.
    """

    def event(self, event: LogEvent, /, **fields: TelemetryValue) -> None:
        """Write one structured log line. The level is fixed by the catalogue, not by the caller.

        Bound context (see `bound`) is added automatically; do not pass it again.
        """
        ...

    def span(self, name: SpanName, /, **attributes: TelemetryValue) -> AbstractContextManager[Span]:
        """Open a span around a unit of work; it nests under whichever span is current.

        An exception passing through marks the span failed with the exception's type name and is
        re-raised untouched. Cancellation passes through as cancellation, not as a failure.
        """
        ...

    def count(self, metric: MetricName, amount: float = 1.0, /, **labels: LabelValue) -> None:
        """Add `amount` to a counter. Exactly the labels the catalogue declares must be given."""
        ...

    def observe(self, metric: MetricName, value: float, /, **labels: LabelValue) -> None:
        """Record one value (in the metric's base unit, seconds for durations) in a histogram."""
        ...

    def gauge(self, metric: MetricName, value: float, /, **labels: LabelValue) -> None:
        """Set a gauge to `value`."""
        ...

    def bound(self, **context: str) -> AbstractContextManager[None]:
        """Bind context identifiers for the enclosed block, for this task and those it starts.

        Keys are the values of `ContextKey`. Bind each identifier once, where it becomes known
        (the adapter binds `request_id`, `client_id`, `client_kind` and `tool`; the use case binds
        `decision_id`), and never re-pass it to individual calls.
        """
        ...
