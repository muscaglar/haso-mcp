"""docs/TELEMETRY.md and the code catalogue must say the same thing, in both directions."""

from __future__ import annotations

import re
from pathlib import Path

from haso_house.ports.telemetry_events import LOG_EVENTS, SPANS, LogEvent, SpanName
from haso_house.ports.telemetry_fields import FIELD_TYPES
from haso_house.ports.telemetry_labels import ContextKey
from haso_house.ports.telemetry_metrics import METRICS, MetricName

DOC = Path(__file__).resolve().parents[2] / "docs" / "TELEMETRY.md"
_NAME = re.compile(r"`([^`]+)`")
_COLUMNS = 5


def _catalogue_rows(section: str) -> dict[str, list[str]]:
    """The five-column table rows of one `## ` section, keyed by the back-quoted name in cell one.

    An event and a span may share a name (`hook.announce`), so rows are read per section.
    """
    text = DOC.read_text(encoding="utf-8")
    body = text.split(f"\n## {section}\n", 1)[1].split("\n## ", 1)[0]
    rows: dict[str, list[str]] = {}
    for line in body.split("\n### ", 1)[0].splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        name = _NAME.fullmatch(cells[0])
        if name and len(cells) == _COLUMNS:
            assert name.group(1) not in rows, f"{name.group(1)} is documented twice"
            rows[name.group(1)] = cells
    return rows


def _names(cell: str) -> set[str]:
    return set(_NAME.findall(cell))


def test_the_documented_log_events_are_exactly_the_ones_in_the_code() -> None:
    rows = _catalogue_rows("3. Log events")

    assert set(rows) == {event.value for event in LogEvent}
    for event, spec in LOG_EVENTS.items():
        _, level, fields, emitter, meaning = rows[event.value]
        assert level == spec.level.value, event
        assert _names(fields) == set(spec.fields), event
        assert emitter, event
        assert meaning, event


def test_the_documented_spans_are_exactly_the_ones_in_the_code() -> None:
    rows = _catalogue_rows("4. Spans")

    assert set(rows) == {span.value for span in SpanName}
    for span, attributes in SPANS.items():
        _, documented, parent, emitter, _ = rows[span.value]
        assert _names(documented) == set(attributes), span
        assert parent, span
        assert emitter, span


def test_the_documented_metrics_are_exactly_the_ones_in_the_code() -> None:
    rows = _catalogue_rows("5. Metrics")

    assert set(rows) == {metric.value for metric in MetricName}
    for metric, spec in METRICS.items():
        _, kind, unit, labels, emitter = rows[metric.value]
        assert kind == spec.kind.value, metric
        assert unit == spec.unit, metric
        assert _names(labels) == set(spec.labels), metric
        for label, label_type in spec.labels.items():
            expected = "client id" if label_type is str else label_type.__name__
            assert f"`{label}` ({expected})" in labels, (metric, label)
        assert emitter, metric


def test_the_seven_context_identifiers_are_documented() -> None:
    text = DOC.read_text(encoding="utf-8")
    section = text.split("\n## 2. Context identifiers, bound once\n", 1)[1].split("\n## ", 1)[0]
    documented = {
        match.group(1)
        for line in section.splitlines()
        if (match := re.match(r"\| `(\w+)` \|", line))
    }

    assert documented == {key.value for key in ContextKey}


_MARKER_WORDS = {
    "Token": "token",
    "TokenList": "list of tokens",
    "Whole": "integer",
    "Number": "number",
    "Flag": "boolean",
}


def test_the_documented_field_types_are_exactly_the_ones_in_the_code() -> None:
    text = DOC.read_text(encoding="utf-8")
    table = text.split("\n### Field and attribute types\n", 1)[1].split("\n### ", 1)[0]
    documented = {
        match.group(1): match.group(2).strip()
        for line in table.splitlines()
        if (match := re.fullmatch(r"\| `(\w+)` \| (.+) \|", line.strip()))
    }

    assert set(documented) == set(FIELD_TYPES)
    for name, kinds in FIELD_TYPES.items():
        expected = " or ".join(
            _MARKER_WORDS.get(kind.__name__, f"`{kind.__name__}`") for kind in kinds
        )
        assert documented[name] == expected, name
