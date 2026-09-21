"""The Prometheus registry holds the whole catalogue, exactly as declared, and nothing else."""

from __future__ import annotations

import math
from enum import Enum
from typing import Any

import pytest
from prometheus_client import CollectorRegistry
from prometheus_client.parser import text_string_to_metric_families

from haso_house.domain.clients import ClientKind
from haso_house.domain.entry_points import EntryPoint, Mount
from haso_house.domain.envelope import EnvelopeStatus
from haso_house.domain.execution import CallStatus
from haso_house.domain.services import HouseService
from haso_house.ports.telemetry_labels import StatusClass
from haso_house.ports.telemetry_metrics import (
    METRICS,
    LabelType,
    LabelValue,
    MetricKind,
    MetricName,
)
from haso_house.telemetry.metrics import (
    CHALLENGE_WAIT_BUCKETS,
    DURATION_BUCKETS,
    MetricUsageError,
    PrometheusMetrics,
)
from tests.telemetry.wiring import scrape, value_of

_HISTOGRAM_SUFFIXES = ("_bucket", "_count", "_sum")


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


def _series_names(metric: MetricName) -> set[str]:
    if METRICS[metric].kind is MetricKind.HISTOGRAM:
        return {metric.value + suffix for suffix in _HISTOGRAM_SUFFIXES}
    return {metric.value}


@pytest.mark.parametrize("metric", list(MetricName))
def test_every_catalogue_metric_is_scraped_with_exactly_its_declared_labels(
    metric: MetricName,
) -> None:
    metrics = PrometheusMetrics()

    _touch(metrics, metric)

    samples = [sample for sample in scrape(metrics) if sample.name in _series_names(metric)]
    assert samples, f"{metric.value} is missing from the scrape"
    for sample in samples:
        assert set(sample.labels) - {"le"} == set(METRICS[metric].labels), sample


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


def test_an_untouched_registry_already_describes_every_metric() -> None:
    text = PrometheusMetrics().render().decode()

    for metric, spec in METRICS.items():
        assert f"# TYPE {metric.value} {spec.kind.value}" in text


@pytest.mark.parametrize(
    ("metric", "buckets"),
    [
        (
            metric,
            CHALLENGE_WAIT_BUCKETS if metric is MetricName.CHALLENGE_WAIT else DURATION_BUCKETS,
        )
        for metric, spec in METRICS.items()
        if spec.kind is MetricKind.HISTOGRAM
    ],
)
def test_histograms_use_the_documented_buckets(
    metric: MetricName, buckets: tuple[float, ...]
) -> None:
    metrics = PrometheusMetrics()

    _touch(metrics, metric)

    edges = [s.labels["le"] for s in scrape(metrics) if s.name == metric.value + "_bucket"]
    assert [float(edge) for edge in edges] == [*buckets, float("inf")]


def test_the_documented_bucket_edges() -> None:
    assert DURATION_BUCKETS == (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)
    assert CHALLENGE_WAIT_BUCKETS == (1, 2, 5, 10, 20, 30, 45, 60)


def test_counters_add_up_histograms_count_and_gauges_keep_the_last_value() -> None:
    metrics = PrometheusMetrics()
    labels = {"mount": Mount.VOICE, "status_class": StatusClass.SUCCESS}

    metrics.count(MetricName.HTTP_REQUESTS, 1.0, labels)
    metrics.count(MetricName.HTTP_REQUESTS, 2.0, labels)
    metrics.observe(MetricName.TOOL_CALL_DURATION, 0.03, {"tool": EntryPoint.ACT})
    metrics.observe(MetricName.TOOL_CALL_DURATION, 7.0, {"tool": EntryPoint.ACT})
    metrics.gauge(MetricName.HOUSE_ENTITIES, 41.0, {})
    metrics.gauge(MetricName.HOUSE_ENTITIES, 42.0, {})

    assert value_of(metrics, "haso_http_requests_total", mount="voice", status_class="2xx") == 3.0
    assert value_of(metrics, "haso_tool_call_duration_seconds_count", tool="act") == 2.0
    assert value_of(metrics, "haso_tool_call_duration_seconds_bucket", tool="act", le="0.05") == 1.0
    assert value_of(metrics, "haso_house_entities") == 42.0


def test_label_values_are_exported_as_the_catalogue_says() -> None:
    metrics = PrometheusMetrics()

    metrics.count(
        MetricName.EXECUTOR_CALLS,
        1.0,
        {"service": HouseService.LIGHT_TURN_ON, "status": CallStatus.EXECUTED},
    )
    metrics.count(
        MetricName.POLICY_DECISIONS, 1.0, {"tool": EntryPoint.ACT, "tier": None, "outcome": None}
    )
    metrics.count(MetricName.NODE_HELLOS, 1.0, {"client_id": "kitchen-node", "compatible": False})

    assert value_of(
        metrics, "haso_executor_calls_total", service="light_turn_on", status="executed"
    )
    assert value_of(metrics, "haso_policy_decisions_total", tool="act", tier="none", outcome="none")
    assert value_of(metrics, "haso_node_hellos_total", client_id="kitchen-node", compatible="false")


def test_a_metric_used_as_the_wrong_instrument_is_refused() -> None:
    metrics = PrometheusMetrics()

    with pytest.raises(MetricUsageError, match="not a counter"):
        metrics.count(MetricName.HOUSE_ENTITIES, 1.0, {})
    with pytest.raises(MetricUsageError, match="not a histogram"):
        metrics.observe(MetricName.IDEMPOTENT_REPLAYS, 1.0, {})
    with pytest.raises(MetricUsageError, match="not a gauge"):
        metrics.gauge(MetricName.RESOLVER_DURATION, 1.0, {})


def test_labels_must_be_exactly_the_declared_ones() -> None:
    metrics = PrometheusMetrics()

    with pytest.raises(MetricUsageError, match="status_class"):
        metrics.count(MetricName.HTTP_REQUESTS, 1.0, {"mount": Mount.VOICE})
    with pytest.raises(MetricUsageError, match="entity_id"):
        metrics.count(MetricName.IDEMPOTENT_REPLAYS, 1.0, {"entity_id": "light.kitchen_ceiling"})
    with pytest.raises(MetricUsageError, match="client_kind"):
        metrics.count(
            MetricName.TOOL_CALLS,
            1.0,
            {
                "tool": EntryPoint.ACT,
                "status": EnvelopeStatus.OK,
                "client_kind": ClientKind.VOICE,
                "client_id": "kitchen-node",
            },
        )


@pytest.mark.parametrize(
    ("metric", "labels"),
    [
        (MetricName.TOOL_DENIALS, {"mount": "light.kitchen_ceiling"}),
        (MetricName.TOOL_DENIALS, {"mount": StatusClass.SUCCESS}),
        (MetricName.NODE_HELLOS, {"client_id": "kitchen-node", "compatible": "true"}),
        (MetricName.NODE_HELLOS, {"client_id": "kitchen-node", "compatible": 1}),
        (MetricName.OUTBOX_ITEMS, {"event": "the announcement somebody else wrote"}),
    ],
)
def test_a_label_value_of_another_type_than_the_catalogue_declares_never_becomes_a_series(
    metric: MetricName, labels: dict[str, Any]
) -> None:
    metrics = PrometheusMetrics()
    untouched = metrics.render()

    with pytest.raises(MetricUsageError, match="must be") as refused:
        metrics.count(metric, 1.0, labels)

    assert metrics.render() == untouched, "no series was created"
    for value in labels.values():
        assert str(value) not in str(refused.value), "the refusal never quotes the value"


def test_any_string_can_not_grow_the_scrape_without_bound() -> None:
    metrics = PrometheusMetrics()
    entity_ids: list[Any] = [f"light.kitchen_ceiling_{number}" for number in range(50)]

    for entity_id in entity_ids:
        with pytest.raises(MetricUsageError):
            metrics.observe(MetricName.TOOL_CALL_DURATION, 0.1, {"tool": entity_id})

    assert "kitchen_ceiling" not in metrics.render().decode()


@pytest.mark.parametrize("amount", [-1.0, math.nan, math.inf])
def test_a_counter_takes_a_finite_amount_and_never_goes_down(amount: float) -> None:
    metrics = PrometheusMetrics()

    with pytest.raises(MetricUsageError, match="finite amount, never below zero"):
        metrics.count(MetricName.IDEMPOTENT_REPLAYS, amount, {})
    metrics.count(MetricName.IDEMPOTENT_REPLAYS, 1.0, {})

    assert value_of(metrics, "haso_idempotent_replays_total") == 1.0, "one bad call poisons nothing"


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


def test_a_registry_can_be_handed_in_and_two_instances_do_not_share_one() -> None:
    registry = CollectorRegistry()
    shared = PrometheusMetrics(registry)
    other = PrometheusMetrics()

    shared.count(MetricName.IDEMPOTENT_REPLAYS, 1.0, {})

    assert registry.get_sample_value("haso_idempotent_replays_total") == 1.0
    assert value_of(other, "haso_idempotent_replays_total") == 0.0
