"""The catalogue is complete, well-formed, and keeps label cardinality bounded by construction."""

from __future__ import annotations

import re
from collections.abc import Callable
from enum import Enum
from types import FunctionType

import pytest

from haso_house.domain import EntryPoint, HouseService, InvalidValueError, Tier
from haso_house.ports import (
    CONTEXT_KEYS,
    FIELD_TYPES,
    LOG_EVENTS,
    METRICS,
    SPANS,
    AuthFailure,
    ContextKey,
    ErrorEvent,
    Flag,
    LogEvent,
    LogLevel,
    MetricKind,
    MetricName,
    MetricSpec,
    Number,
    PolicyLayer,
    SpanName,
    StatusClass,
    TelemetryContractError,
    Token,
    TokenList,
    Whole,
    check_context,
    check_event,
    check_metric,
    check_span,
    check_values,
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


def test_names_are_stable_dotted_lower_case_identifiers() -> None:
    for name in [*LogEvent, *SpanName]:
        assert _DOTTED.fullmatch(name.value), name
    for metric in MetricName:
        assert _PROMETHEUS.fullmatch(metric.value), metric


def test_counters_end_in_total_and_durations_in_seconds() -> None:
    for metric, spec in METRICS.items():
        assert metric.value.endswith("_total") == (spec.kind is MetricKind.COUNTER), metric
        if spec.kind is MetricKind.HISTOGRAM:
            assert metric.value.endswith("_seconds"), metric
            assert spec.unit == "s"


def test_the_context_identifiers_are_exactly_the_seven_documented_ones() -> None:
    assert (
        frozenset(
            {
                "request_id",
                "client_id",
                "client_kind",
                "tool",
                "decision_id",
                "challenge_id",
                "ha_connection_id",
            }
        )
        == CONTEXT_KEYS
    )
    assert {key.value for key in ContextKey} == CONTEXT_KEYS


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


def test_every_label_is_an_enum_a_bool_or_the_client_id() -> None:
    for metric, spec in METRICS.items():
        for name, kind in spec.labels.items():
            if kind is str:
                assert name == "client_id", metric
            else:
                assert kind is bool or issubclass(kind, Enum), (metric, name)


def test_the_worst_case_series_count_of_any_metric_stays_small() -> None:
    clients = 16

    for metric, spec in METRICS.items():
        series = 1
        for kind in spec.labels.values():
            series *= clients if kind is str else 2 if kind is bool else len(list(kind))  # type: ignore[arg-type]  # an enum class is iterable
        # The widest is refusals by tool and reason, a product nobody ever sees in full.
        assert series <= 900, (metric, series)


def test_a_free_string_label_other_than_client_id_cannot_be_declared() -> None:
    with pytest.raises(InvalidValueError):
        MetricSpec(MetricKind.COUNTER, "1", {"entity_id": str})
    with pytest.raises(InvalidValueError):
        MetricSpec(MetricKind.COUNTER, "1", {"client_id": str, "room": str})


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (None, "none"),
        (True, "true"),
        (False, "false"),
        (EntryPoint.ACT, "act"),
        (HouseService.COVER_SET_POSITION, "cover.set_cover_position"),
        ("kitchen-node", "kitchen-node"),
    ],
)
def test_label_values_are_rendered_predictably(value: Enum | bool | str | None, text: str) -> None:
    assert label_text(value) == text


def test_every_field_and_attribute_name_declares_what_it_may_hold() -> None:
    used: set[str] = set()
    for spec in LOG_EVENTS.values():
        used |= spec.fields
    for attributes in SPANS.values():
        used |= attributes

    assert used == set(FIELD_TYPES), "declare the type of every name, and of no other"


def test_every_field_type_is_an_enum_or_one_of_the_five_markers() -> None:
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


def test_none_is_always_allowed_and_unknown_names_are_left_to_the_name_check() -> None:
    check_values("test", {"tier": None, "reason": None, "not_a_field": "anything at all"})


def test_the_status_class_has_room_for_a_redirect() -> None:
    assert StatusClass.REDIRECT.value == "3xx"


def test_every_way_of_being_turned_away_has_a_name() -> None:
    assert {failure.value for failure in AuthFailure} == {
        "missing", "unknown_key", "expired_key", "suspended", "wrong_mount",
    }  # fmt: skip


def test_checks_accept_what_is_declared() -> None:
    check_event(LogEvent.POLICY_DECISION, {"tier": Tier.WITNESS, "entity_count": 2})
    check_span(SpanName.EXECUTOR_CALL, {"service": HouseService.LIGHT_TURN_ON})
    check_context({"request_id": "request-1"})
    check_metric(MetricName.NEVER_BLOCKS, MetricKind.COUNTER, {"layer": PolicyLayer.FACADE})
    check_metric(
        MetricName.POLICY_DECISIONS,
        MetricKind.COUNTER,
        {"tool": EntryPoint.ACT, "tier": None, "outcome": None, "dry_run": False},
    )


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
        check_metric(MetricName.NEVER_BLOCKS, MetricKind.COUNTER, {"layer": "facade"})
    with pytest.raises(TelemetryContractError):
        check_metric(MetricName.NEVER_BLOCKS, MetricKind.COUNTER, {})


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
