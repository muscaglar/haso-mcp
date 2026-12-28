"""What one evaluation reports: a span, a decision line, a counter and a duration.

The recording double is strict, so an undeclared field, a wrongly typed value or an entity id in a
field fails every test of this package, not only these.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from enum import Enum

import pytest

from haso_house.domain import (
    ActionKind,
    DecisionOutcome,
    ReasonCode,
    Tier,
)
from haso_house.ports import LogEvent, LogLevel, MetricName, SpanName, TelemetryValue
from haso_house.testing import (
    Elm,
    FakeClock,
    RecordingTelemetry,
    clean_claims,
    kitchen_node,
    make_entity,
)
from tests.policy_engine.bench import Bench, button_press, propose, routine, unattended

K = ActionKind

LAMPS = tuple(f"light.kitchen_spot_{n}" for n in range(40))
"""More of the kitchen's own lights than any request may move."""


REPORTED = {
    "an approval": (
        (Elm.kitchen_ceiling, Elm.hallway_ceiling),
        None,
        (DecisionOutcome.APPROVED, Tier.KEY_ALONE, None),
        ("approved", "none"),
    ),
    "a soft question, with its reason, counted like an approval": (
        (Elm.kitchen_ceiling,),
        unattended(),
        (DecisionOutcome.NEEDS_CONFIRMATION, Tier.KEY_ALONE, ReasonCode.SOFT_CONFIRMATION_REQUIRED),
        ("approved", "none"),
    ),
    "a refusal before any tier, counted under the tier `none`": (
        LAMPS,
        None,
        (DecisionOutcome.REFUSED, None, ReasonCode.TOO_MANY_TARGETS),
        ("refused", "none"),
    ),
    "a refusal, counted under the tier it reached": (
        (Elm.front_door,),
        None,
        (DecisionOutcome.REFUSED, Tier.NEVER, ReasonCode.NEVER_TIER),
        ("refused", "never"),
    ),
}
"""targets, claims -> (outcome, tier, reason) as logged, and the (outcome, tier) as COUNTED."""


@pytest.mark.parametrize("case", REPORTED)
def test_every_evaluation_is_reported_as_one_span_one_decision_line_and_one_counter(
    case: str,
) -> None:
    targets, claims, (outcome, tier, reason), told = REPORTED[case]
    crowd = [make_entity(lamp, area="kitchen", platform="hue") for lamp in LAMPS]
    bench = Bench.build(extra=crowd)

    bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, *targets), claims=claims))

    facts = {"entity_count": len(targets), "outcome": outcome, "reason": reason, "tier": tier}
    (span,) = bench.telemetry.spans_named(SpanName.POLICY_EVALUATE)
    (line,) = bench.telemetry.events_named(LogEvent.POLICY_DECISION)
    assert (span.attributes, span.finished, span.error_type) == (facts, True, None)
    assert line.level is LogLevel.INFO
    assert line.fields == {**facts, "confirmed": False, "dry_run": False, "policy_serial": 7}
    (counted,) = [m for m in bench.telemetry.metrics if m.metric is MetricName.POLICY_DECISIONS]
    assert counted.labels == dict(zip(("outcome", "tier"), told, strict=True)) | {
        "tool": "act",
        "dry_run": "false",
    }


def test_what_the_caller_hears_as_absent_is_logged_and_neither_counted_nor_timed() -> None:
    # `/metrics` takes no key. A light of another room is answered like one that does not exist, and
    # the one that does not exist never comes here: a count of the first would tell the two apart.
    bench = Bench.build()

    bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, "light.bedroom_lamp")))
    bench.evaluate(propose(kitchen_node(), routine("no_such_routine")))

    lines = bench.telemetry.events_named(LogEvent.POLICY_DECISION)
    assert [line.fields["reason"] for line in lines] == [
        ReasonCode.OUT_OF_SCOPE,
        ReasonCode.UNKNOWN_ROUTINE,
    ]
    assert bench.telemetry.metrics == []


def test_a_question_and_its_confirmed_second_evaluation_are_told_apart() -> None:
    bench = Bench.build()
    proposal = propose(kitchen_node(), routine("welcome_home"))

    bench.evaluate(proposal)
    bench.evaluate(proposal, button_press())

    first, second = bench.telemetry.events_named(LogEvent.POLICY_DECISION)
    assert first.fields == {
        "confirmed": False,
        "dry_run": False,
        "entity_count": 1,
        "outcome": DecisionOutcome.NEEDS_CONFIRMATION,
        "policy_serial": 7,
        "reason": ReasonCode.WITNESS_REQUIRED,
        "tier": Tier.WITNESS,
    }
    assert (second.fields["confirmed"], second.fields["outcome"], second.fields["reason"]) == (
        True,
        DecisionOutcome.APPROVED,
        None,
    )
    # Told apart in the log alone: on the page the two are one series, which names no press.
    assert [m.labels for m in bench.telemetry.metrics if m.labels] == [
        {"tool": "run_routine", "tier": "none", "outcome": "approved", "dry_run": "false"}
    ] * 2


def test_a_dry_run_is_decided_exactly_as_a_real_call_and_only_reported_apart() -> None:
    # No rule may read `dry_run`: a dry run that decided differently would be worthless as a
    # preview, and one that decided MORE leniently would be an oracle.
    bench = Bench.build()
    asked = [
        propose(kitchen_node(), bench.act(K.TURN_ON, Elm.kitchen_ceiling)),
        propose(kitchen_node(), bench.act(K.OPEN, Elm.lounge_blind)),
        propose(kitchen_node(), bench.act(K.TURN_ON, "lock.front_door")),
        propose(kitchen_node(), routine("welcome_home"), session_tainted=True),
    ]

    for proposal in asked:
        dry = dataclasses.replace(proposal, dry_run=True)
        assert bench.evaluate(dry) == bench.evaluate(proposal)

    lines = bench.telemetry.events_named(LogEvent.POLICY_DECISION)
    assert [line.fields["dry_run"] for line in lines] == [True, False] * len(asked)
    assert bench.telemetry.total(MetricName.POLICY_DECISIONS, dry_run=True) == len(asked)


class WorkClock(FakeClock):
    """A fake clock that a caller which never awaits can move on."""

    def work(self, seconds: float) -> None:
        self._elapsed += seconds


@dataclass(slots=True)
class SlowLog(RecordingTelemetry):
    """Recording telemetry on which writing the decision line takes a quarter of a second."""

    clock: WorkClock = field(default_factory=WorkClock)

    def event(self, event: LogEvent, /, **fields: TelemetryValue) -> None:
        if event is LogEvent.POLICY_DECISION:
            self.clock.work(0.25)
        RecordingTelemetry.event(self, event, **fields)


def test_every_evaluation_reports_the_time_it_took_on_the_injected_clock() -> None:
    # Whatever the outcome, and however often the engine reads the clock: one observation per
    # evaluation, of exactly the virtual time that passed while it ran.
    log = SlowLog()
    bench = Bench.build(clock=log.clock, telemetry=log)

    bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, Elm.kitchen_ceiling)))
    bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, Elm.front_door)))

    timings = [
        recorded.value
        for recorded in bench.telemetry.metrics
        if recorded.metric is MetricName.POLICY_EVALUATE_DURATION
    ]
    assert timings == [0.25, 0.25]


def test_no_entity_id_and_nothing_a_person_said_is_ever_reported() -> None:
    bench = Bench.build()
    client = kitchen_node()
    said = clean_claims(transcript="xylophone volume to ninety")
    louder = bench.act(K.SET_VOLUME, Elm.kitchen_speaker, value=90.0)

    bench.evaluate(propose(client, bench.act(K.TURN_ON, Elm.kitchen_ceiling, Elm.front_door)))
    bench.evaluate(propose(client, louder, claims=said))

    reported: list[object] = []
    for event in bench.telemetry.events:
        reported += event.fields.values()
    for span in bench.telemetry.spans:
        reported += span.attributes.values()
    for metric in bench.telemetry.metrics:
        reported += metric.labels.values()
    texts = [str(item.value if isinstance(item, Enum) else item) for item in reported]
    ids = set(bench.snapshot.entities)
    assert not [text for text in texts if text in ids or "xylophone" in text]
    assert "builtin.lock" in texts, "rule ids and clamp ids ARE reported; entity ids never"
    assert "elm.volume" in texts
