"""What the engine reports: one span, one decision line and one counter per evaluation.

The recording double is strict, so an undeclared field, a wrongly typed value or an entity id in
a field fails every test of this package, not only these.
"""

from __future__ import annotations

from enum import Enum

from haso_house.domain.actions import ActionKind
from haso_house.domain.decisions import DecisionOutcome
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.tiers import Tier
from haso_house.ports.telemetry_events import LogEvent, LogLevel, SpanName
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.testing.builders import clean_claims
from haso_house.testing.elm_cottage import Elm, kitchen_node
from haso_house.testing.fake_clock import FakeClock
from tests.policy_engine.bench import Bench, button_press, propose, routine, unattended

K = ActionKind


def test_an_approval_is_reported_as_a_span_a_decision_line_and_a_counter() -> None:
    bench = Bench.build()
    work = bench.act(K.TURN_ON, Elm.kitchen_ceiling, Elm.hallway_ceiling)

    bench.evaluate(propose(kitchen_node(), work))

    facts = {
        "entity_count": 2,
        "outcome": DecisionOutcome.APPROVED,
        "reason": None,
        "tier": Tier.KEY_ALONE,
    }
    (span,) = bench.telemetry.spans_named(SpanName.POLICY_EVALUATE)
    (line,) = bench.telemetry.events_named(LogEvent.POLICY_DECISION)
    assert (span.attributes, span.finished, span.error_type) == (facts, True, None)
    assert line.level is LogLevel.INFO
    assert line.fields == {**facts, "confirmed": False, "policy_serial": 7}
    assert bench.telemetry.total(MetricName.POLICY_DECISIONS) == 1
    assert (
        bench.telemetry.total(
            MetricName.POLICY_DECISIONS,
            tool=EntryPoint.ACT,
            tier=Tier.KEY_ALONE,
            outcome=DecisionOutcome.APPROVED,
        )
        == 1
    )


def test_a_question_and_its_confirmed_second_evaluation_are_told_apart() -> None:
    bench = Bench.build()
    proposal = propose(kitchen_node(), routine("welcome_home"))

    bench.evaluate(proposal)
    bench.evaluate(proposal, button_press())

    first, second = bench.telemetry.events_named(LogEvent.POLICY_DECISION)
    assert first.fields == {
        "confirmed": False,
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
    for outcome in (DecisionOutcome.NEEDS_CONFIRMATION, DecisionOutcome.APPROVED):
        assert (
            bench.telemetry.total(
                MetricName.POLICY_DECISIONS,
                tool=EntryPoint.RUN_ROUTINE,
                tier=Tier.WITNESS,
                outcome=outcome,
            )
            == 1
        )


def test_a_soft_question_is_reported_with_its_reason() -> None:
    bench = Bench.build()

    bench.evaluate(
        propose(kitchen_node(), bench.act(K.TURN_ON, Elm.kitchen_ceiling), claims=unattended())
    )

    (line,) = bench.telemetry.events_named(LogEvent.POLICY_DECISION)
    assert line.fields["reason"] is ReasonCode.SOFT_CONFIRMATION_REQUIRED
    assert line.fields["tier"] is Tier.KEY_ALONE


def test_a_refusal_before_any_tier_is_counted_under_the_tier_none() -> None:
    bench = Bench.build()

    bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, "light.bedroom_lamp")))

    (span,) = bench.telemetry.spans_named(SpanName.POLICY_EVALUATE)
    (line,) = bench.telemetry.events_named(LogEvent.POLICY_DECISION)
    assert span.attributes == {
        "entity_count": 1,
        "outcome": DecisionOutcome.REFUSED,
        "reason": ReasonCode.OUT_OF_SCOPE,
        "tier": None,
    }
    assert line.fields["reason"] is ReasonCode.OUT_OF_SCOPE
    (counted,) = [m for m in bench.telemetry.metrics if m.metric is MetricName.POLICY_DECISIONS]
    assert counted.labels == {"tool": "act", "tier": "none", "outcome": "refused"}


def test_the_decision_line_is_written_inside_the_span() -> None:
    bench = Bench.build()
    with bench.telemetry.bound(decision_id="decision-1"):
        bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, Elm.kitchen_ceiling)))

    (span,) = bench.telemetry.spans_named(SpanName.POLICY_EVALUATE)
    (line,) = bench.telemetry.events_named(LogEvent.POLICY_DECISION)
    # The use case binds `decision_id` once; the engine inherits it and never passes it again.
    assert span.context == line.context == {"decision_id": "decision-1"}
    assert "decision_id" not in line.fields


class TickingClock(FakeClock):
    """A fake clock on which every reading of elapsed time costs a quarter of a second."""

    def __init__(self) -> None:
        super().__init__()
        self.readings = 0

    def monotonic(self) -> float:
        self.readings += 1
        return super().monotonic() + 0.25 * self.readings


def test_every_evaluation_is_timed_on_the_injected_clock() -> None:
    bench = Bench.build(clock=TickingClock())

    bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, Elm.kitchen_ceiling)))
    bench.evaluate(propose(kitchen_node(), bench.act(K.TURN_ON, Elm.front_door)))

    timings = [
        recorded.value
        for recorded in bench.telemetry.metrics
        if recorded.metric is MetricName.POLICY_EVALUATE_DURATION
    ]
    assert timings == [0.25, 0.25]  # one reading before and one after, and no other clock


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
