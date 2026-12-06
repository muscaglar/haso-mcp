"""The catalogue is complete, well-formed, and keeps label cardinality bounded by construction."""

from __future__ import annotations

import re
from collections.abc import Callable
from enum import Enum
from types import FunctionType
from typing import cast

import pytest

from haso_house.domain import EntryPoint, HouseService, InvalidValueError, Tier
from haso_house.ports import (
    CONTEXT_KEYS,
    FIELD_TYPES,
    LOG_EVENTS,
    METRICS,
    SPANS,
    ErrorEvent,
    Flag,
    LabelType,
    LabelValue,
    LogEvent,
    LogLevel,
    MetricKind,
    MetricName,
    MetricSpec,
    Number,
    PolicyLayer,
    SpanName,
    TelemetryContractError,
    Token,
    TokenList,
    Whole,
    check_context,
    check_event,
    check_metric,
    check_span,
    crash_site,
    fits,
    label_text,
)

_DOTTED = re.compile(r"^[a-z][a-z_]*(\.[a-z][a-z_]*)+$")
_PROMETHEUS = re.compile(r"^haso_[a-z][a-z_]*$")
_FORBIDDEN_NAMES = {
    "entity_id",
    "entity_ids",
    "text",
    "transcript",
    "message",
    "say",
    "key",
    "token",
}


def test_every_event_span_and_metric_has_a_catalogue_entry() -> None:
    assert set(LOG_EVENTS) == set(LogEvent)
    assert set(SPANS) == set(SpanName)
    assert set(METRICS) == set(MetricName)


def test_the_error_event_label_names_exactly_the_error_level_events() -> None:
    errors = {event.value for event, spec in LOG_EVENTS.items() if spec.level is LogLevel.ERROR}

    assert {event.value for event in ErrorEvent} == errors


def test_names_follow_the_conventions_dashboards_and_alerts_are_written_against() -> None:
    for name in [*LogEvent, *SpanName]:
        assert _DOTTED.fullmatch(name.value), name
    for metric, spec in METRICS.items():
        assert _PROMETHEUS.fullmatch(metric.value), metric
        assert metric.value.endswith("_total") == (spec.kind is MetricKind.COUNTER), metric
        if spec.kind is MetricKind.HISTOGRAM:
            assert metric.value.endswith("_seconds"), metric
            assert spec.unit == "s"


def test_no_field_attribute_or_label_could_carry_an_entity_id_or_what_someone_said() -> None:
    names: set[str] = set()
    for spec in LOG_EVENTS.values():
        names |= spec.fields
    for attributes in SPANS.values():
        names |= attributes
    for metric in METRICS.values():
        names |= set(metric.labels)

    assert not names & _FORBIDDEN_NAMES


def test_bound_context_is_never_passed_again_as_a_log_field_or_span_attribute() -> None:
    # Metrics are different: they do not inherit log context, so `tool` and friends are labels.
    names: set[str] = set()
    for spec in LOG_EVENTS.values():
        names |= spec.fields
    for attributes in SPANS.values():
        names |= attributes

    assert not names & CONTEXT_KEYS


def test_the_worst_case_series_count_of_any_metric_stays_small() -> None:
    for metric, spec in METRICS.items():
        series = 1
        for kind in spec.labels.values():
            series *= 2 if kind is bool else len(list(kind))  # type: ignore[arg-type]  # an enum class is iterable
        # The widest is refusals by tool and reason (28 entry points by 39 reasons), a product
        # nobody ever sees in full: most tools can meet only a few of the reasons.
        assert series <= 1_100, (metric, series)


def test_no_metric_names_a_client() -> None:
    # /metrics needs no key: a label that says WHO did something would tell it to anyone.
    for metric, spec in METRICS.items():
        assert "client_id" not in spec.labels, metric


@pytest.mark.parametrize(
    "labels",
    [{"entity_id": str}, {"client_id": str}, {"tool": EntryPoint, "count": int}],
)
def test_a_label_that_is_neither_an_enum_nor_a_flag_cannot_be_declared(
    labels: dict[str, LabelType],
) -> None:
    with pytest.raises(InvalidValueError, match="a label must be an enum or a bool"):
        MetricSpec(MetricKind.COUNTER, "1", labels)


def test_a_label_may_be_an_enum_or_a_flag() -> None:
    spec = MetricSpec(MetricKind.COUNTER, "1", {"tool": EntryPoint, "dry_run": bool})

    assert dict(spec.labels) == {"tool": EntryPoint, "dry_run": bool}


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (None, "none"),
        (True, "true"),
        (False, "false"),
        (EntryPoint.ACT, "act"),
        (HouseService.COVER_SET_POSITION, "cover.set_cover_position"),
    ],
)
def test_label_values_are_rendered_predictably(value: Enum | bool | None, text: str) -> None:
    assert label_text(value) == text


def test_every_field_and_attribute_name_declares_what_it_may_hold() -> None:
    used: set[str] = set()
    for spec in LOG_EVENTS.values():
        used |= spec.fields
    for attributes in SPANS.values():
        used |= attributes

    assert used == set(FIELD_TYPES), "declare the type of every name, and of no other"
    markers = {Token, TokenList, Whole, Number, Flag}
    for name, kinds in FIELD_TYPES.items():
        assert kinds, name
        for kind in kinds:
            assert kind in markers or issubclass(kind, Enum), (name, kind)


@pytest.mark.parametrize(
    ("value", "kind", "ok"),
    [
        (True, Flag, True),
        (1, Flag, False),
        (7, Whole, True),
        (True, Whole, False),
        (7.5, Whole, False),
        (7.5, Number, True),
        (7, Number, True),
        (False, Number, False),
        ("TimeoutError", Token, True),
        ("builtin.lock", Token, True),
        ("", Token, False),
        ("turn on the kitchen lights", Token, False),
        ("x" * 65, Token, False),
        (Tier.WITNESS, Token, False),
        (5, Token, False),
        (["voice", "operator"], TokenList, True),
        (("light.turn_on",), TokenList, True),
        ("voice", TokenList, False),
        (["two words"], TokenList, False),
        (7, TokenList, False),
        (Tier.WITNESS, Tier, True),
        ("witness", Tier, False),
    ],
)
def test_a_value_fits_its_declared_kind_or_it_does_not(value: object, kind: type, ok: bool) -> None:
    assert fits(value, kind) is ok


def test_checks_refuse_what_is_not() -> None:
    with pytest.raises(TelemetryContractError):
        check_event(LogEvent.POLICY_DECISION, {"entity_id": "lock.front_door"})
    with pytest.raises(TelemetryContractError):
        check_span(SpanName.EXECUTOR_CALL, {"entity_id": "lock.front_door"})
    with pytest.raises(TelemetryContractError, match="tier must be Tier"):
        check_event(LogEvent.POLICY_DECISION, {"tier": "witness"})
    with pytest.raises(TelemetryContractError, match="HouseService"):
        check_span(SpanName.EXECUTOR_CALL, {"service": "lock.unlock"})
    with pytest.raises(TelemetryContractError):
        check_context({"session": "x"})
    with pytest.raises(TelemetryContractError):
        check_metric(MetricName.NEVER_BLOCKS, MetricKind.GAUGE, {"layer": PolicyLayer.FACADE})
    with pytest.raises(TelemetryContractError):
        check_metric(MetricName.NEVER_BLOCKS, MetricKind.COUNTER, _untyped({"layer": "facade"}))
    with pytest.raises(TelemetryContractError):
        check_metric(MetricName.NEVER_BLOCKS, MetricKind.COUNTER, {})


def _untyped(labels: dict[str, object]) -> dict[str, LabelValue]:
    """Labels a typed caller could not write: what a check exists to refuse at run time."""
    return cast("dict[str, LabelValue]", labels)


def _raises() -> None:
    raise KeyError("words a person said")


def _calls(inner: Callable[[], None]) -> None:
    inner()


def test_a_crash_site_is_the_innermost_frame_of_our_own_code_and_always_a_token() -> None:
    library = FunctionType(_raises.__code__, {"__name__": "json.decoder"})
    ours = FunctionType(_calls.__code__, {"__name__": "haso_house." + "m" * 80})
    with pytest.raises(KeyError) as inside:
        ours(library)
    with pytest.raises(KeyError) as outside:
        library()

    site = crash_site(inside.value)

    assert site is not None and site.startswith("haso_house.mmm"), "not the library's deeper frame"
    assert fits(site, Token), "64 characters at most, no white space, never the message"
    assert re.fullmatch(r"json\.decoder:_raises:\d+", crash_site(outside.value) or "")
    assert crash_site(KeyError("never raised")) is None
