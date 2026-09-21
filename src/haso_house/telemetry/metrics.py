"""The Prometheus side of telemetry: one instrument per catalogue metric, and the scrape text.

Every metric of `haso_house.ports.telemetry_metrics.METRICS` is registered up front, with exactly
the label names the catalogue declares, so `/metrics` shows the whole catalogue from the first
scrape and nothing but the catalogue. Every label VALUE is checked against the type the catalogue
declares, by the catalogue's own `check_metric`, before `label_text` renders it: a closed enum, a
boolean or a client id can become a series, and an entity id or an error message cannot. That
check is what bounds the number of series, so it runs in production and not only in tests.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from prometheus_client.metrics import MetricWrapperBase
from prometheus_client.metrics_core import Metric

from haso_house.domain.errors import HasoError
from haso_house.ports.telemetry_fields import TelemetryContractError
from haso_house.ports.telemetry_metrics import (
    METRICS,
    LabelValue,
    MetricKind,
    MetricName,
    MetricSpec,
    check_metric,
    label_text,
)

DURATION_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
"""Seconds. Request, tool and every other duration (docs/TELEMETRY.md section 5)."""

CHALLENGE_WAIT_BUCKETS = (1.0, 2.0, 5.0, 10.0, 20.0, 30.0, 45.0, 60.0)
"""Seconds. A person walking to a button is slower than any request."""

_BUCKETS: Mapping[MetricName, tuple[float, ...]] = {
    MetricName.CHALLENGE_WAIT: CHALLENGE_WAIT_BUCKETS,
}
_CREATED_SUFFIX = "_created"


class MetricUsageError(HasoError):
    """A metric was used against its catalogue entry: wrong instrument, labels or number."""


class PrometheusMetrics:
    """Counters, histograms and gauges for the whole catalogue, in one Prometheus registry.

    It raises `MetricUsageError` on misuse; the facade in front of it is what fails open.
    """

    def __init__(self, registry: CollectorRegistry | None = None) -> None:
        """Register every catalogue metric in `registry` (a private registry when None).

        The process-wide default registry is never used: it is module state, and it carries
        collectors whose metric names are not in the catalogue.
        """
        self._registry = registry if registry is not None else CollectorRegistry()
        self._counters: dict[MetricName, Counter] = {}
        self._histograms: dict[MetricName, Histogram] = {}
        self._gauges: dict[MetricName, Gauge] = {}
        for metric, spec in METRICS.items():
            self._register(metric, spec)

    def count(self, metric: MetricName, amount: float, labels: Mapping[str, LabelValue]) -> None:
        """Add `amount` to the counter `metric`.

        One NaN or infinite amount would be the counter's value for the life of the process, so
        it is refused like a negative one.
        """
        if not 0 <= amount < math.inf:
            raise MetricUsageError(f"{metric}: a counter takes a finite amount, never below zero")
        _child(self._counters, metric, MetricKind.COUNTER, labels).inc(amount)

    def observe(self, metric: MetricName, value: float, labels: Mapping[str, LabelValue]) -> None:
        """Record `value` in the histogram `metric`. It must be finite: the sum never forgets."""
        if not math.isfinite(value):
            raise MetricUsageError(f"{metric}: a histogram takes finite values only")
        _child(self._histograms, metric, MetricKind.HISTOGRAM, labels).observe(value)

    def gauge(self, metric: MetricName, value: float, labels: Mapping[str, LabelValue]) -> None:
        """Set the gauge `metric` to `value`.

        Infinity is a value a gauge may hold (the days left of a key that never expires); NaN
        is not a measurement and is refused.
        """
        if math.isnan(value):
            raise MetricUsageError(f"{metric}: a gauge cannot be set to NaN")
        _child(self._gauges, metric, MetricKind.GAUGE, labels).set(value)

    def render(self) -> bytes:
        """Return every metric in the Prometheus text format, as `/metrics` serves it."""
        return generate_latest(_CatalogueOnly(self._registry))

    def _register(self, metric: MetricName, spec: MetricSpec) -> None:
        text = f"{spec.kind.value}, unit {spec.unit}; see docs/TELEMETRY.md section 5"
        names = tuple(spec.labels)
        if spec.kind is MetricKind.COUNTER:
            self._counters[metric] = Counter(metric.value, text, names, registry=self._registry)
        elif spec.kind is MetricKind.HISTOGRAM:
            self._histograms[metric] = Histogram(
                metric.value,
                text,
                names,
                buckets=_BUCKETS.get(metric, DURATION_BUCKETS),
                registry=self._registry,
            )
        else:
            self._gauges[metric] = Gauge(metric.value, text, names, registry=self._registry)


class _CatalogueOnly:
    """A view of a registry without the client library's `*_created` series.

    Those are names the catalogue does not list, one more series per label set. Dropping them
    here, rather than with the library's process-wide switch, keeps this module free of global
    state.
    """

    def __init__(self, registry: CollectorRegistry) -> None:
        self._registry = registry

    def collect(self) -> Iterable[Metric]:
        """Yield every metric family, without its creation-time samples."""
        for family in self._registry.collect():
            family.samples = [
                sample for sample in family.samples if not sample.name.endswith(_CREATED_SUFFIX)
            ]
            yield family


def _child[Instrument: MetricWrapperBase](
    registered: Mapping[MetricName, Instrument],
    metric: MetricName,
    kind: MetricKind,
    labels: Mapping[str, LabelValue],
) -> Instrument:
    """Return the series of `metric` for `labels`, which must fit the catalogue entry.

    Exactly the declared names, each value None or of the declared type. The refusal never
    quotes a value: whatever was wrongly offered as a label must not reach a log line either.
    """
    instrument = registered.get(metric)
    if instrument is None:
        raise MetricUsageError(f"{metric} is not a {kind.value} of the catalogue")
    try:
        check_metric(metric, kind, labels)
    except TelemetryContractError as error:
        raise MetricUsageError(str(error)) from error
    if not labels:
        return instrument
    return instrument.labels(**{name: label_text(value) for name, value in labels.items()})
