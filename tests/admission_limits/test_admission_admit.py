"""Admission: who is let in, in which order the rules apply, and who pays a token."""

from __future__ import annotations

import pytest

from haso_house.domain.clients import Client, ClientKind
from haso_house.domain.entry_points import ENTRY_POINTS, EntryPoint, RateBucket
from haso_house.domain.envelope import EnvelopeStatus, ToolEnvelope
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.scopes import Scope
from haso_house.ports.admission import CallGuard
from haso_house.ratelimit import TokenBucketLimiter
from haso_house.testing.builders import (
    automation_client,
    call_context,
    operator_client,
    voice_client,
)
from haso_house.testing.elm_cottage import kitchen_node
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.memory_stores import InMemoryAuditSink
from haso_house.testing.recording_guard import OpenLimiter
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_house.usecases.admission import Admission


@pytest.fixture
def limiter() -> OpenLimiter:
    return OpenLimiter()


@pytest.fixture
def guard(limiter: OpenLimiter) -> Admission:
    return Admission(limiter, InMemoryAuditSink(), FakeClock(), RecordingTelemetry())


def reason_of(answer: ToolEnvelope | None) -> ReasonCode | None:
    assert answer is not None, "the call should have been refused"
    assert answer.status is EnvelopeStatus.REFUSED
    return answer.reason


def test_admission_is_a_call_guard(guard: Admission) -> None:
    port: CallGuard = guard

    assert port.admit(call_context(kitchen_node(), EntryPoint.ACT)) is None


def test_a_client_with_the_kind_and_the_scope_is_admitted_and_pays_one_token(
    guard: Admission, limiter: OpenLimiter
) -> None:
    assert guard.admit(call_context(kitchen_node(), EntryPoint.ACT)) is None

    assert limiter.acquired == [(kitchen_node().client_id, RateBucket.HOUSE_ACT)]


@pytest.mark.parametrize("tool", list(EntryPoint), ids=lambda tool: tool.value)
def test_a_suspended_client_is_refused_everything_and_pays_nothing(
    guard: Admission, limiter: OpenLimiter, tool: EntryPoint
) -> None:
    suspended = voice_client("retired-node", area="study", suspended=True)

    answer = guard.admit(call_context(suspended, tool))

    # Suspension comes FIRST: also where the kind or the scope would have refused it anyway.
    assert reason_of(answer) is ReasonCode.CLIENT_SUSPENDED
    assert limiter.acquired == []


@pytest.mark.parametrize(
    ("client", "tool"),
    [
        (kitchen_node(), EntryPoint.REGISTRY_LIST),
        (kitchen_node(), EntryPoint.POLICY_EXPLAIN),
        (kitchen_node(), EntryPoint.HOOK_ANNOUNCE),
        (operator_client(), EntryPoint.ACT),
        (operator_client(), EntryPoint.RESOURCE_CONTEXT),
        (operator_client(), EntryPoint.HOOK_ANNOUNCE),
        (automation_client(), EntryPoint.HANDLE_UTTERANCE),
        (automation_client(), EntryPoint.RESOURCE_OUTBOX),
        (automation_client(), EntryPoint.AUDIT_TAIL),
    ],
    ids=lambda value: value.value if isinstance(value, EntryPoint) else value.kind.value,
)
def test_a_client_of_a_kind_the_mount_does_not_serve_is_refused_and_pays_nothing(
    guard: Admission, limiter: OpenLimiter, client: Client, tool: EntryPoint
) -> None:
    assert reason_of(guard.admit(call_context(client, tool))) is ReasonCode.SCOPE_MISSING
    assert limiter.acquired == []


def test_the_kind_is_checked_on_its_own_not_only_through_the_scope(
    guard: Admission, limiter: OpenLimiter
) -> None:
    # The domain refuses to BUILD a voice client that holds hooks:announce, so one is forged here.
    # The guard's kind check must hold even if that validation is ever loosened.
    forged = automation_client("forged-node")
    object.__setattr__(forged, "kind", ClientKind.VOICE)
    assert forged.has_scope(Scope.HOOKS_ANNOUNCE)

    answer = guard.admit(call_context(forged, EntryPoint.HOOK_ANNOUNCE))

    assert reason_of(answer) is ReasonCode.SCOPE_MISSING
    assert limiter.acquired == []


@pytest.mark.parametrize(
    ("missing", "tool"),
    [
        (Scope.HOUSE_ACT, EntryPoint.ACT),
        (Scope.HOUSE_ACT, EntryPoint.RUN_ROUTINE),
        (Scope.HOUSE_READ, EntryPoint.FIND),
        (Scope.HOUSE_READ, EntryPoint.RESOURCE_CONTEXT),
        (Scope.NODE_SELF, EntryPoint.NODE_HELLO),
        (Scope.NODE_SELF, EntryPoint.RESOURCE_OUTBOX),
    ],
    ids=lambda value: value.value,
)
def test_a_key_without_the_scope_is_refused_and_pays_nothing(
    guard: Admission, limiter: OpenLimiter, missing: Scope, tool: EntryPoint
) -> None:
    node = kitchen_node()
    narrowed = Client(node.client_id, node.kind, node.scopes - {missing}, area=node.area)

    assert reason_of(guard.admit(call_context(narrowed, tool))) is ReasonCode.SCOPE_MISSING
    assert limiter.acquired == []


def test_a_key_without_the_scope_keeps_its_other_tools(guard: Admission) -> None:
    node = kitchen_node()
    read_only = Client(node.client_id, node.kind, frozenset({Scope.HOUSE_READ}), area=node.area)

    assert guard.admit(call_context(read_only, EntryPoint.QUERY)) is None


@pytest.mark.parametrize("tool", list(EntryPoint), ids=lambda tool: tool.value)
def test_every_entry_point_is_admitted_through_the_same_table(
    guard: Admission, limiter: OpenLimiter, tool: EntryPoint
) -> None:
    # Tools, the two resources and the announce hook: one table, one bucket each.
    spec = ENTRY_POINTS[tool]
    served = {
        ClientKind.VOICE: kitchen_node(),
        ClientKind.OPERATOR: operator_client(),
        ClientKind.AUTOMATION: automation_client(),
    }
    (rightful,) = [client for client in served.values() if client.has_scope(spec.scope)]

    assert guard.admit(call_context(rightful, tool)) is None

    assert limiter.acquired == [(rightful.client_id, spec.bucket)]


def test_an_empty_bucket_is_answered_rate_limited_with_the_retry_after(
    guard: Admission, limiter: OpenLimiter
) -> None:
    limiter.empty.add(RateBucket.HOUSE_READ)
    limiter.retry_after_s = 1.5

    answer = guard.admit(call_context(kitchen_node(), EntryPoint.FIND))

    assert reason_of(answer) is ReasonCode.RATE_LIMITED
    assert answer is not None
    assert answer.detail == {"retry_after_s": 1.5}
    assert answer.say, "a voice client is told to slow down"
    assert guard.admit(call_context(kitchen_node(), EntryPoint.ACT)) is None, "another bucket"


def test_the_retry_of_a_pending_challenge_is_admitted_without_taking_a_token(
    guard: Admission, limiter: OpenLimiter
) -> None:
    limiter.empty.add(RateBucket.HOUSE_ACT)

    assert guard.admit(call_context(kitchen_node(), EntryPoint.ACT), charge=False) is None

    assert limiter.acquired == []


def test_an_uncharged_admission_still_checks_suspension_kind_and_scope(guard: Admission) -> None:
    suspended = voice_client("retired-node", suspended=True)

    uncharged = [
        guard.admit(call_context(suspended, EntryPoint.ACT), charge=False),
        guard.admit(call_context(operator_client(), EntryPoint.ACT), charge=False),
    ]

    assert [reason_of(answer) for answer in uncharged] == [
        ReasonCode.CLIENT_SUSPENDED,
        ReasonCode.SCOPE_MISSING,
    ]


def test_charge_takes_the_token_the_uncharged_admission_skipped(
    guard: Admission, limiter: OpenLimiter
) -> None:
    ctx = call_context(kitchen_node(), EntryPoint.RUN_ROUTINE)
    guard.admit(ctx, charge=False)

    assert guard.charge(ctx) is None

    assert limiter.acquired == [(kitchen_node().client_id, RateBucket.HOUSE_ACT)]


def test_charge_answers_rate_limited_when_the_bucket_is_empty(
    guard: Admission, limiter: OpenLimiter
) -> None:
    limiter.empty.add(RateBucket.HOUSE_ACT)

    answer = guard.charge(call_context(kitchen_node(), EntryPoint.ACT))

    assert reason_of(answer) is ReasonCode.RATE_LIMITED
    assert answer is not None
    assert answer.detail == {"retry_after_s": limiter.retry_after_s}


async def test_a_stale_confirmation_state_is_no_way_around_the_real_limiter() -> None:
    clock = FakeClock()
    guard = Admission(
        TokenBucketLimiter(clock, RecordingTelemetry()),
        InMemoryAuditSink(),
        clock,
        RecordingTelemetry(),
    )
    ctx = call_context(kitchen_node(), EntryPoint.ACT)

    # Forty supposed retries, each let off at first and charged once the ledger refused its id.
    answers = [guard.admit(ctx, charge=False) or guard.charge(ctx) for _ in range(40)]

    assert answers[:30] == [None] * 30
    assert [reason_of(answer) for answer in answers[30:]] == [ReasonCode.RATE_LIMITED] * 10
    assert guard.admit(ctx, charge=False) is None, "a REAL retry stays free while the bucket is dry"
    await clock.advance(2)
    assert guard.admit(ctx) is None, "and two seconds refill one act token"
