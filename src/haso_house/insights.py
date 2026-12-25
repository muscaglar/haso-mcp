"""Insights: what a stretch of the audit log says about how the house is used.

`summarise` turns audit records into one `Insights` report; `render_text` and `render_json` print
it. Pure: no file, no clock, no Home Assistant. To report something new, add a field to
`Insights`, fill it in `summarise` and give it a paragraph in `render_text`.
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, astuple, dataclass
from datetime import datetime

from haso_house.domain import (
    AuditEvent,
    AuditKind,
    AuditRecord,
    DecisionOutcome,
    EntryPoint,
    EnvelopeStatus,
    ReasonCode,
    Tier,
)

_SENTENCES_SHOWN = 20
_DIGEST_SHOWN = 12
_CALLS_HEADING = (
    "client", "tool", "calls", "ok", "partial", "refused", "asked to confirm", "unavailable", "miss"
)  # fmt: skip
"""The fields of `CallTally`, in its order, as the owner reads them."""
_NARROWING_HEADING = ("client", "asked first", "said yes", "asked for, not on its list")
_HINT = (
    "To teach the house a sentence it keeps missing, add an alias to the entity in Home "
    "Assistant, or a routine to policy.yaml."
)


@dataclass(frozen=True, slots=True)
class CallTally:
    """How the calls of one client through one tool ended ON THE WIRE, a field per status.

    The fields are the values of `EnvelopeStatus`, so a row always adds up to `calls`.
    """

    client: str
    tool: str
    calls: int
    ok: int
    partial: int
    refused: int
    needs_confirmation: int
    unavailable: int
    miss: int


@dataclass(frozen=True, slots=True)
class MissedSentence:
    """A sentence the fast path did not recognise; `text` is None when only its digest was kept."""

    times: int
    text: str | None
    digest: str


@dataclass(frozen=True, slots=True)
class Spread:
    """The median and the 95th percentile of some measurements, in the unit of its holder."""

    samples: int
    p50: float
    p95: float

    @classmethod
    def of(cls, values: Iterable[float]) -> Spread | None:
        """Nearest rank, so both are values that were measured; None when nothing was."""
        ordered = sorted(values)
        if not ordered:
            return None
        p50, p95 = (ordered[math.ceil(part * len(ordered)) - 1] for part in (0.5, 0.95))
        return cls(len(ordered), p50, p95)


@dataclass(frozen=True, slots=True)
class WitnessUse:
    """The witness tier: what asked for a press, how often one came, and how long it took."""

    asked: Mapping[str, int]
    given: int
    press_s: Spread | None


@dataclass(frozen=True, slots=True)
class Narrowing:
    """What one client's own `confirm` and `routines` did: too strict, or not strict enough?

    `confirm_asked` counts the questions its `confirm` had somebody asked, `confirm_yes` those that
    got a yes, and `routines_left_out` how often it asked for each routine its list leaves out. A
    dry run asks nobody and is in none of them.
    """

    client: str
    confirm_asked: int
    confirm_yes: int
    routines_left_out: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class Insights:
    """The report. Counts honour `count`, so a coalesced record weighs what it stands for."""

    since: datetime
    until: datetime
    records: int
    first: datetime | None
    """The earliest record read: later than `since` when the log does not reach back that far."""
    unreadable: int
    """Lines of the files read that are no record: torn, damaged, or written by a newer build."""
    calls: tuple[CallTally, ...]
    refusals: Mapping[str, int]
    missed: tuple[MissedSentence, ...]
    witness: WitnessUse
    narrowing: tuple[Narrowing, ...]
    actions: int
    undos: int
    failed: int
    """Actions of which nothing is known to have changed: a dead bulb, a hub that never answered."""
    dry_runs: int
    durations_ms: Mapping[str, Spread]


def summarise(
    records: Iterable[AuditRecord], *, since: datetime, until: datetime, unreadable: int = 0
) -> Insights:
    """Sum up `records`, which the caller has already cut to the stretch from `since` to `until`.

    A dry run is counted as one and nowhere else: nobody met it, so it is no use, no refusal, no
    sentence to teach and no wait.
    """
    every = tuple(records)
    of_kind: defaultdict[AuditKind, list[AuditRecord]] = defaultdict(list)
    for record in every:
        of_kind[record.kind].append(record)
    executions = of_kind[AuditKind.EXECUTION]
    calls = [call for call in of_kind[AuditKind.TOOL_CALL] if not call.dry_run]
    rehearsed = [call for call in of_kind[AuditKind.TOOL_CALL] if call.dry_run]
    ran = [execution for execution in executions if execution.entity_ids]  # that changed something
    hidden = _hidden_refusals(calls, of_kind[AuditKind.DECISION])
    return Insights(
        since=since,
        until=until,
        records=len(every),
        first=min((record.at for record in every), default=None),
        unreadable=unreadable,
        calls=_tallies(calls),
        refusals=_most_common(
            (_name(hidden.get(id(call), call.reason)), _weight(call))
            for call in calls
            if call.status is EnvelopeStatus.REFUSED or id(call) in hidden
        ),
        missed=_missed([call for call in calls if id(call) not in hidden]),
        witness=_witness(of_kind[AuditKind.DECISION], of_kind[AuditKind.CHALLENGE]),
        narrowing=_narrowing(of_kind[AuditKind.DECISION], of_kind[AuditKind.CHALLENGE]),
        actions=len(ran),
        undos=sum(1 for execution in ran if execution.undo_of is not None),
        failed=len(executions) - len(ran),
        dry_runs=sum(map(_weight, rehearsed)),
        durations_ms=_durations(calls),
    )


def _weight(record: AuditRecord) -> int:
    return record.count or 1


def _name(value: object | None) -> str:
    return "-" if value is None else str(value)


def _most_common(weighted: Iterable[tuple[str, int]]) -> dict[str, int]:
    """The total of each name, the largest first."""
    totals: Counter[str] = Counter()
    for name, weight in weighted:
        totals[name] += weight
    return dict(totals.most_common())


def _hidden_refusals(
    calls: Sequence[AuditRecord], decisions: Sequence[AuditRecord]
) -> dict[int, ReasonCode | None]:
    """The TRUE reason of each call that was answered as "not there" although policy REFUSED it.

    `out_of_scope` is never told to a client (no oracle): it is answered a miss, and of a routine
    `unknown_routine`. Only the DECISION record of the same request says it. Keyed by `id(call)`.
    A `no_match` there IS a miss: the actuation path writes a refused decision for a thing the
    house does not have as well, so that timing tells nothing.
    """
    refused = {
        decision.request_id: decision.reason
        for decision in decisions
        if decision.outcome is DecisionOutcome.REFUSED
        and decision.reason is not ReasonCode.NO_MATCH
        and decision.request_id is not None
    }
    return {
        id(call): refused[call.request_id]
        for call in calls
        if (call.status is EnvelopeStatus.MISS or call.reason is ReasonCode.UNKNOWN_ROUTINE)
        and call.request_id is not None
        and call.request_id in refused
    }


def _tallies(calls: Sequence[AuditRecord]) -> tuple[CallTally, ...]:
    ended: defaultdict[tuple[str, str], Counter[EnvelopeStatus | None]] = defaultdict(Counter)
    for call in calls:
        ended[(_name(call.client_id), _name(call.tool))][call.status] += _weight(call)
    return tuple(  # a status with no field of `CallTally` is a TypeError, never a silent gap
        CallTally(
            client, tool, how.total(), **{status.value: how[status] for status in EnvelopeStatus}
        )
        for (client, tool), how in sorted(ended.items())
    )


def _missed(calls: Sequence[AuditRecord]) -> tuple[MissedSentence, ...]:
    """Fast-path misses by sentence. By its retention rule the log keeps a miss's digest only."""
    misses = [
        call
        for call in calls
        if call.tool is EntryPoint.HANDLE_UTTERANCE and call.status is EnvelopeStatus.MISS
    ]
    times = _most_common((call.text_digest or "", _weight(call)) for call in misses)
    words = {call.text_digest or "": call.text for call in misses if call.text is not None}
    return tuple(
        MissedSentence(count, words.get(digest), digest) for digest, count in times.items()
    )


def _witness(decisions: Sequence[AuditRecord], challenges: Sequence[AuditRecord]) -> WitnessUse:
    """A press is a CONSUMED challenge with evidence; its wait runs from that challenge's mint."""
    asked = _most_common(
        (_asked_for(decision), 1)
        for decision in decisions
        if decision.outcome is DecisionOutcome.NEEDS_CONFIRMATION
        and decision.tier is Tier.WITNESS
        and not decision.dry_run
    )
    minted = {c.challenge_id: c.at for c in challenges if c.event is AuditEvent.MINTED}
    pressed = [
        c for c in challenges if c.event is AuditEvent.CONSUMED and c.evidence_kind is not None
    ]
    waits = [
        (press.at - minted[press.challenge_id]).total_seconds()
        for press in pressed
        if press.challenge_id in minted
    ]
    return WitnessUse(asked, len(pressed), Spread.of(waits))


def _narrowing(
    decisions: Sequence[AuditRecord], challenges: Sequence[AuditRecord]
) -> tuple[Narrowing, ...]:
    """What the clients' own rules asked and left out, by client; only clients with any.

    A question is counted by its challenge: a decision that wanted one, and could ask nobody (too
    many questions already, a client that cannot be asked), left nobody waiting for an answer.
    """
    asked = [each for each in challenges if each.confirm is not None]
    withheld = [each for each in decisions if each.routine is not None and not each.dry_run]

    def times(client: str, event: AuditEvent) -> int:
        return sum(1 for each in asked if (_name(each.client_id), each.event) == (client, event))

    return tuple(
        Narrowing(
            client,
            confirm_asked=times(client, AuditEvent.MINTED),
            confirm_yes=times(client, AuditEvent.CONSUMED),
            routines_left_out=_most_common(
                (str(each.routine), 1) for each in withheld if _name(each.client_id) == client
            ),
        )
        for client in sorted({_name(each.client_id) for each in (*asked, *withheld)})
    )


def _asked_for(decision: AuditRecord) -> str:
    """The tool and the kinds of thing it was aimed at: `act cover`."""
    domains = sorted({entity_id.partition(".")[0] for entity_id in decision.entity_ids})
    return " ".join([_name(decision.tool), *domains])


def _durations(calls: Sequence[AuditRecord]) -> dict[str, Spread]:
    taken: defaultdict[str, list[float]] = defaultdict(list)
    for call in calls:
        if call.duration_ms is not None:
            taken[_name(call.tool)].append(call.duration_ms)
    spreads = ((tool, Spread.of(values)) for tool, values in sorted(taken.items()))
    return {tool: spread for tool, spread in spreads if spread is not None}


# ----------------------------------------------------------------------------------- rendering


def render_json(report: Insights) -> str:
    """The report as one JSON object, for anyone who wants to graph it."""
    return json.dumps(asdict(report), indent=2, default=datetime.isoformat) + "\n"


def render_text(report: Insights) -> str:
    """The report as plain text for the owner, one paragraph per question."""
    witness, press = report.witness, report.witness.press_s
    pressed = "" if press is None else f"; from the prompt to the press {_spread(press, 's')}"
    first = "" if report.first is None else f", the first at {report.first:%Y-%m-%d %H:%M}"
    lost = f", {report.unreadable} lines that cannot be read" if report.unreadable else ""
    sentences = [
        (f"{missed.times}x", _sentence(missed)) for missed in report.missed[:_SENTENCES_SHOWN]
    ]
    paragraphs: list[list[str]] = [
        [
            f"haso-mcp insights, {report.since:%Y-%m-%d %H:%M} to {report.until:%Y-%m-%d %H:%M} "
            f"UTC: {report.records} audit records{first}{lost}"
        ],
        [
            "Requests per client and tool",
            *_table([astuple(tally) for tally in report.calls], heading=_CALLS_HEADING),
        ],
        ["Refusals by reason", *_table(list(report.refusals.items()))],
        [
            f"Fast-path misses: {sum(missed.times for missed in report.missed)}; "
            f"different sentences: {len(report.missed)}, the most frequent first",
            *_table(sentences),
            *([_HINT] if sentences else []),
        ],
        [
            f"Witness: {sum(witness.asked.values())} asked for, {witness.given} given{pressed}",
            *_table(list(witness.asked.items())),
        ],
        *_narrowed(report.narrowing),
        [
            f"Actions: {report.actions} carried out ({report.undos} an undo); "
            f"failed: {report.failed}; dry runs: {report.dry_runs}"
        ],
        [
            "Request duration per tool",
            *_table([(tool, _spread(took, "ms")) for tool, took in report.durations_ms.items()]),
        ],
    ]
    return "\n\n".join("\n".join(paragraph) for paragraph in paragraphs) + "\n"


def _narrowed(narrowing: Sequence[Narrowing]) -> list[list[str]]:
    """A paragraph on the clients' own rules, and none in a week in which they did nothing."""
    rows = [
        (
            own.client,
            own.confirm_asked,
            own.confirm_yes,
            ", ".join(f"{name} {times}x" for name, times in own.routines_left_out.items()) or "-",
        )
        for own in narrowing
    ]
    title = "Clients asked first (`confirm`), or with a list of `routines` (clients.yaml)"
    return [[title, *_table(rows, heading=_NARROWING_HEADING)]] if rows else []


def _sentence(missed: MissedSentence) -> str:
    if missed.text is None:
        return f"(words not kept; sha256 {missed.digest[:_DIGEST_SHOWN]})"
    # Quoted, and nothing a terminal would obey: C0, C1, DEL, the bidirectional overrides and a
    # lone surrogate are all "not printable". Words of any language stay as they are.
    quoted = json.dumps(missed.text, ensure_ascii=False)
    return "".join(ch if ch.isprintable() else json.dumps(ch)[1:-1] for ch in quoted)


def _spread(spread: Spread, unit: str) -> str:
    return f"p50 {spread.p50:g} {unit}, p95 {spread.p95:g} {unit} ({spread.samples} measured)"


def _table(rows: Sequence[Sequence[object]], *, heading: Sequence[str] = ()) -> list[str]:
    """Rows as indented lines with aligned columns; `  none` when there is no row."""
    if not rows:
        return ["  none"]
    cells = [[str(cell) for cell in row] for row in ([heading] if heading else []) + list(rows)]
    widths = [max(map(len, column)) for column in zip(*cells, strict=True)]
    return [
        "  "
        + "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        for row in cells
    ]
