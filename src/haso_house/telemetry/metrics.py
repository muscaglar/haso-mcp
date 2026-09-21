"""The Prometheus side of telemetry: one instrument per catalogue metric, and the scrape text.

Every metric of `haso_house.ports.METRICS` is registered up front with exactly its declared label
names, so `/metrics` shows the whole catalogue from the first scrape and nothing else. Every
label VALUE is checked against its declared type by the catalogue's own `check_metric`: a closed
enum, a boolean or a client id can become a series, an entity id or an error message cannot.
That check bounds the number of series, so it runs in production and not only in tests.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from prometheus_client.metrics import MetricWrapperBase
from prometheus_client.metrics_core import Metric

from haso_house.domain import HasoError
from haso_house.ports import (
    METRICS,
    LabelValue,
    MetricKind,
    MetricName,
    MetricSpec,
    TelemetryContractError,
    check_metric,
    label_text,
)

# Histogram buckets in seconds, as docs/TELEMETRY.md section 5 lists them.
_DURATION_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
_OTHER_BUCKETS: Mapping[MetricName, tuple[float, ...]] = {
    # A person walking to a button is slower than any request.
    MetricName.CHALLENGE_WAIT: (1.0, 2.0, 5.0, 10.0, 20.0, 30.0, 45.0, 60.0),
}


class MetricUsageError(HasoError):
    """A metric was used against its catalogue entry: wrong instrument, labels or number."""


class PrometheusMetrics:
    """Counters, histograms and gauges for the whole catalogue, in one Prometheus registry.

    It raises `MetricUsageError` on misuse; the facade in front of it is what fails open.
    """

    def __init__(self, registry: CollectorRegistry | None = None) -> None:
        """Register every catalogue metric in `registry` (a private registry when None).

        Never the process-wide default one: it carries collectors the catalogue does not list.
        """
        self._registry = registry if registry is not None else CollectorRegistry()
        self._counters: dict[MetricName, Counter] = {}
        self._histograms: dict[MetricName, Histogram] = {}
        self._gauges: dict[MetricName, Gauge] = {}
        for metric, spec in METRICS.items():
            self._register(metric, spec)

    def count(self, metric: MetricName, amount: float, labels: Mapping[str, LabelValue]) -> None:
        """Add `amount` to the counter `metric`.

        A NaN or infinite amount is refused like a negative one: it would be the counter's value
        for the life of the process.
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
        """Set the gauge `metric`. Infinity is a value (a key that never expires); NaN is not."""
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
                buckets=_OTHER_BUCKETS.get(metric, _DURATION_BUCKETS),
                registry=self._registry,
            )
        else:
            self._gauges[metric] = Gauge(metric.value, text, names, registry=self._registry)


class _CatalogueOnly:
    """A view of a registry without the client library's `*_created` series.

    The catalogue does not list them. They are dropped here, not with the library's process-wide
    switch, to keep this module free of global state.
    """

    def __init__(self, registry: CollectorRegistry) -> None:
        self._registry = registry

    def collect(self) -> Iterable[Metric]:
        """Yield every metric family, without its creation-time samples."""
        for family in self._registry.collect():
            family.samples = [
                sample for sample in family.samples if not sample.name.endswith("_created")
            ]
            yield family


def _child[Instrument: MetricWrapperBase](
    registered: Mapping[MetricName, Instrument],
    metric: MetricName,
    kind: MetricKind,
    labels: Mapping[str, LabelValue],
) -> Instrument:
    """Return the series of `metric` for `labels`, which must fit the catalogue entry.

    The refusal never quotes a value: what was wrongly offered as a label must not reach a log
    line either.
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
