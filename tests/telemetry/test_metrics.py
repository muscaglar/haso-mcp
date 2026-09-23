"""The Prometheus registry holds the whole catalogue, exactly as declared, and nothing else."""

from __future__ import annotations

import math
from enum import Enum

import pytest
from prometheus_client.parser import text_string_to_metric_families

from haso_house.ports import METRICS, ErrorEvent, LabelType, LabelValue, MetricKind, MetricName
from haso_house.telemetry import PrometheusMetrics
from haso_house.telemetry.metrics import MetricUsageError
from tests.telemetry.wiring import scrape, value_of

# docs/TELEMETRY.md section 5, in seconds
_DURATIONS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)
_DOCUMENTED_BUCKETS = {MetricName.CHALLENGE_WAIT: (1, 2, 5, 10, 20, 30, 45, 60)}


def _some_value(kind: LabelType) -> LabelValue:
    if issubclass(kind, Enum):
        return next(iter(kind))
    return True if kind is bool else "kitchen-node"


def _touch(metrics: PrometheusMetrics, metric: MetricName) -> None:
    spec = METRICS[metric]
    labels = {name: _some_value(kind) for name, kind in spec.labels.items()}
    if spec.kind is MetricKind.COUNTER:
        metrics.count(metric, 1.0, labels)
    elif spec.kind is MetricKind.HISTOGRAM:
        metrics.observe(metric, 0.2, labels)
    else:
        metrics.gauge(metric, 3.0, labels)


def test_the_scrape_lists_the_whole_catalogue_with_its_types_and_nothing_else() -> None:
    metrics = PrometheusMetrics()
    for metric in MetricName:
        _touch(metrics, metric)

    families = list(text_string_to_metric_families(metrics.render().decode()))

    scraped = {
        family.name + "_total" if family.type == "counter" else family.name: family.type
        for family in families
    }
    assert scraped == {metric.value: spec.kind.value for metric, spec in METRICS.items()}
    assert not [s.name for s in scrape(metrics) if s.name.endswith("_created")]


def test_every_error_event_is_scraped_at_zero_before_it_first_happens() -> None:
    # An alert on increase() cannot see a series that is born at 1.
    samples = [s for s in scrape(PrometheusMetrics()) if s.name == "haso_error_events_total"]

    assert {sample.labels["event"]: sample.value for sample in samples} == dict.fromkeys(
        (event.value for event in ErrorEvent), 0.0
    )


def test_histograms_use_the_documented_buckets() -> None:
    metrics = PrometheusMetrics()
    histograms = [metric for metric, spec in METRICS.items() if spec.kind is MetricKind.HISTOGRAM]
    for metric in histograms:
        _touch(metrics, metric)

    scraped = scrape(metrics)

    assert MetricName.CHALLENGE_WAIT in histograms, "the one histogram with buckets of its own"
    for metric in histograms:
        edges = [s.labels["le"] for s in scraped if s.name == metric.value + "_bucket"]
        documented = [*_DOCUMENTED_BUCKETS.get(metric, _DURATIONS), math.inf]
        assert [float(edge) for edge in edges] == documented, metric


@pytest.mark.parametrize("amount", [-1.0, math.nan, math.inf])
def test_a_counter_takes_a_finite_amount_and_never_goes_down(amount: float) -> None:
    metrics = PrometheusMetrics()

    with pytest.raises(MetricUsageError, match="finite amount, never below zero"):
        metrics.count(MetricName.IDEMPOTENT_REPLAYS, amount, {})
    metrics.count(MetricName.IDEMPOTENT_REPLAYS, 1.0, {})

    assert value_of(metrics, "haso_idempotent_replays_total") == 1.0, "one bad call poisons nothing"


# Unlike a counter a histogram has no floor, so minus infinity is an edge of its own.
@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_a_histogram_takes_finite_values_only(value: float) -> None:
    metrics = PrometheusMetrics()

    with pytest.raises(MetricUsageError, match="finite values only"):
        metrics.observe(MetricName.RESOLVER_DURATION, value, {})
    metrics.observe(MetricName.RESOLVER_DURATION, 0.25, {})

    assert value_of(metrics, "haso_resolver_duration_seconds_sum") == 0.25
    assert value_of(metrics, "haso_resolver_duration_seconds_count") == 1.0


def test_a_gauge_may_be_infinite_but_never_nan() -> None:
    metrics = PrometheusMetrics()
    never_expires = {"client_id": "kitchen-node"}

    metrics.gauge(MetricName.KEY_DAYS_UNTIL_EXPIRY, math.inf, never_expires)
    with pytest.raises(MetricUsageError, match="NaN"):
        metrics.gauge(MetricName.KEY_DAYS_UNTIL_EXPIRY, math.nan, never_expires)

    assert value_of(metrics, "haso_key_days_until_expiry", client_id="kitchen-node") == math.inf
