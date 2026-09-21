"""The auth journal: ONE classification of every 401 and 403, and an audit trail no flood fills.

`classify` decides which of the five reasons an answer stands for; `AuthJournal` gives every
failure a log line and a count, and coalesces the audit records.
"""

from __future__ import annotations

import pytest

from haso_house.domain import (
    AuditEvent,
    AuditKind,
    AuditRecord,
    Client,
    ClientKind,
    KeyCheck,
    KeyStatus,
    Mount,
)
from haso_house.ports import AuthFailure, LogEvent, LogLevel, MetricName
from haso_house.testing import (
    FakeClock,
    InMemoryAuditSink,
    RecordingTelemetry,
    kitchen_node,
    operator_client,
    voice_client,
)
from haso_mcp.auth_journal import AuthJournal, classify

UNKNOWN = KeyCheck(KeyStatus.UNKNOWN)
EXPIRED = KeyCheck(KeyStatus.EXPIRED, voice_client("retired-node", area="study"))
VALID = KeyCheck(KeyStatus.VALID, kitchen_node())
VALID_OPERATOR = KeyCheck(KeyStatus.VALID, operator_client("laptop"))
SUSPENDED = KeyCheck(KeyStatus.VALID, voice_client("lounge-node", area="lounge", suspended=True))
EXPIRED_AND_SUSPENDED = KeyCheck(
    KeyStatus.EXPIRED, voice_client("lounge-node", area="lounge", suspended=True)
)


@pytest.mark.parametrize("status", [200, 307, 400, 429, 500])
def test_only_a_401_or_a_403_is_an_authentication_failure(status: int) -> None:
    assert classify(status, True, EXPIRED) is None, "whatever the key: this is no refusal of it"


@pytest.mark.parametrize("status", [401, 403])
def test_no_bearer_key_is_missing(status: int) -> None:
    assert classify(status, False, None) is AuthFailure.MISSING


@pytest.mark.parametrize("status", [401, 403])
def test_a_key_no_client_has_is_unknown_key(status: int) -> None:
    assert classify(status, True, UNKNOWN) is AuthFailure.UNKNOWN_KEY


def test_a_presented_key_nothing_vouches_for_is_unknown_key() -> None:
    assert classify(401, True, None) is AuthFailure.UNKNOWN_KEY


@pytest.mark.parametrize("status", [401, 403])
@pytest.mark.parametrize("check", [EXPIRED, EXPIRED_AND_SUSPENDED])
def test_a_key_past_its_lifetime_is_expired_key_whatever_else_is_true(
    status: int, check: KeyCheck
) -> None:
    assert classify(status, True, check) is AuthFailure.EXPIRED_KEY


def test_a_valid_key_of_a_suspended_client_with_a_403_is_suspended() -> None:
    assert classify(403, True, SUSPENDED) is AuthFailure.SUSPENDED


@pytest.mark.parametrize("check", [VALID, VALID_OPERATOR])
def test_any_other_403_is_wrong_mount(check: KeyCheck) -> None:
    assert classify(403, True, check) is AuthFailure.WRONG_MOUNT


@pytest.mark.parametrize("check", [VALID, SUSPENDED])
def test_a_401_for_a_key_the_gate_found_valid_is_what_the_verifier_saw_an_unknown_key(
    check: KeyCheck,
) -> None:
    assert classify(401, True, check) is AuthFailure.UNKNOWN_KEY


RETIRED = voice_client("retired-node", area="study")
WINDOW_S = 60.0


def counts(audit: InMemoryAuditSink) -> list[int | None]:
    return [record.count for record in audit.records]


async def fail(journal: AuthJournal, times: int, client: Client | None = None) -> None:
    for _ in range(times):
        await journal.report(Mount.VOICE, AuthFailure.UNKNOWN_KEY, client)


async def test_a_failure_is_logged_counted_and_audited(
    journal: AuthJournal,
    audit: InMemoryAuditSink,
    telemetry: RecordingTelemetry,
    clock: FakeClock,
) -> None:
    await journal.report(Mount.VOICE, AuthFailure.EXPIRED_KEY, RETIRED)

    (line,) = telemetry.events_named(LogEvent.AUTH_FAILED)
    assert line.fields == {"mount": Mount.VOICE, "failure": AuthFailure.EXPIRED_KEY}
    assert line.level is LogLevel.WARNING
    counted = telemetry.total(
        MetricName.AUTH_FAILURES, mount=Mount.VOICE, failure=AuthFailure.EXPIRED_KEY
    )
    assert counted == 1
    assert audit.records == [
        AuditRecord(
            at=clock.now(),
            kind=AuditKind.AUTH,
            event=AuditEvent.EXPIRED_KEY,
            count=1,
            mount=Mount.VOICE,
            client_id=RETIRED.client_id,
            client_kind=ClientKind.VOICE,
        )
    ]


@pytest.mark.parametrize(
    ("failure", "event"),
    [
        (AuthFailure.MISSING, AuditEvent.MISSING_KEY),
        (AuthFailure.UNKNOWN_KEY, AuditEvent.UNKNOWN_KEY),
        (AuthFailure.EXPIRED_KEY, AuditEvent.EXPIRED_KEY),
        (AuthFailure.SUSPENDED, AuditEvent.SUSPENDED),
        (AuthFailure.WRONG_MOUNT, AuditEvent.WRONG_MOUNT),
    ],
)
async def test_every_failure_has_its_word_in_the_audit_trail(
    journal: AuthJournal, audit: InMemoryAuditSink, failure: AuthFailure, event: AuditEvent
) -> None:
    await journal.report(Mount.HOOKS, failure, None)

    (record,) = audit.of_kind(AuditKind.AUTH)
    assert record.event is event
    assert record.client_id is None and record.client_kind is None


def test_the_five_failures_above_are_all_there_are() -> None:
    assert len(AuthFailure) == 5


async def test_identical_failures_inside_a_minute_are_one_record_and_the_count_is_carried(
    journal: AuthJournal, audit: InMemoryAuditSink, telemetry: RecordingTelemetry, clock: FakeClock
) -> None:
    for _ in range(5):
        await fail(journal, 1)
        await clock.advance(10.0)
    assert counts(audit) == [1], "fifty seconds, five failures, ONE record"

    await clock.advance(WINDOW_S - 50.0)
    await fail(journal, 1)

    assert counts(audit) == [1, 5], "the four that were only tallied, and this one"
    assert len(telemetry.events_named(LogEvent.AUTH_FAILED)) == 6, "every failure is logged"
    assert telemetry.total(MetricName.AUTH_FAILURES) == 6


async def test_a_burst_that_stops_is_put_on_record_by_the_next_answer_the_gate_observes(
    journal: AuthJournal, audit: InMemoryAuditSink, clock: FakeClock
) -> None:
    await fail(journal, 5)

    await clock.advance(WINDOW_S - 1.0)
    assert await journal.observe(Mount.VOICE, 200, True, None) is None
    assert counts(audit) == [1], "the window is still open"

    await clock.advance(1.0)
    await journal.observe(None, 200, False, None)
    assert counts(audit) == [1, 4]
    assert sum(count or 0 for count in counts(audit)) == 5, "every failure is in exactly one count"

    await journal.observe(Mount.VOICE, 200, True, None)
    assert counts(audit) == [1, 4], "and only once"


async def test_a_failure_of_another_kind_puts_an_overdue_tally_on_record_too(
    journal: AuthJournal, audit: InMemoryAuditSink, clock: FakeClock
) -> None:
    await fail(journal, 3)
    await clock.advance(WINDOW_S)

    await journal.report(Mount.HOOKS, AuthFailure.MISSING, None)

    assert [(record.event, record.count) for record in audit.records] == [
        (AuditEvent.UNKNOWN_KEY, 1),
        (AuditEvent.MISSING_KEY, 1),
        (AuditEvent.UNKNOWN_KEY, 2),
    ], "the new failure's own record first, then the burst that had stopped"


async def test_the_tally_written_late_opens_a_new_window(
    journal: AuthJournal, audit: InMemoryAuditSink, clock: FakeClock
) -> None:
    await fail(journal, 3)
    await clock.advance(WINDOW_S)
    await journal.observe(None, 200, False, None)

    await fail(journal, 2)

    assert counts(audit) == [1, 2], "at most one record a minute, still"


async def test_a_record_that_stands_for_several_failures_describes_the_latest(
    journal: AuthJournal, audit: InMemoryAuditSink, clock: FakeClock
) -> None:
    await fail(journal, 1)
    await clock.advance(30.0)
    await fail(journal, 1)
    latest = clock.now()
    await clock.advance(30.0)

    await journal.flush()

    assert audit.records[-1].at == latest


async def test_failures_that_differ_in_mount_reason_or_client_are_not_coalesced(
    journal: AuthJournal, audit: InMemoryAuditSink
) -> None:
    await journal.report(Mount.VOICE, AuthFailure.UNKNOWN_KEY, None)
    await journal.report(Mount.OPERATOR, AuthFailure.UNKNOWN_KEY, None)
    await journal.report(Mount.VOICE, AuthFailure.MISSING, None)
    await journal.report(Mount.VOICE, AuthFailure.SUSPENDED, RETIRED)
    await journal.report(Mount.VOICE, AuthFailure.SUSPENDED, kitchen_node())

    assert counts(audit) == [1, 1, 1, 1, 1]
    assert [record.client_id for record in audit.records[3:]] == ["retired-node", "kitchen-node"]


async def test_a_quiet_window_is_forgotten_and_the_next_failure_starts_afresh(
    journal: AuthJournal, audit: InMemoryAuditSink, clock: FakeClock
) -> None:
    await fail(journal, 1)
    await clock.advance(WINDOW_S)
    await journal.observe(None, 200, False, None)

    await fail(journal, 1)

    assert counts(audit) == [1, 1]


async def test_the_window_is_configurable(
    audit: InMemoryAuditSink, clock: FakeClock, telemetry: RecordingTelemetry
) -> None:
    journal = AuthJournal(audit, clock, telemetry, coalesce_s=5.0)

    await fail(journal, 2)
    await clock.advance(5.0)
    await fail(journal, 1)

    assert counts(audit) == [1, 2]


async def test_flush_puts_the_waiting_tallies_on_record_at_once(
    journal: AuthJournal, audit: InMemoryAuditSink
) -> None:
    await fail(journal, 3)
    await journal.report(Mount.HOOKS, AuthFailure.MISSING, None)

    await journal.flush()
    await journal.flush()

    assert counts(audit) == [1, 1, 2]


async def test_observe_classifies_and_reports_in_one_step(
    journal: AuthJournal, audit: InMemoryAuditSink, telemetry: RecordingTelemetry
) -> None:
    expired = KeyCheck(KeyStatus.EXPIRED, RETIRED)

    assert await journal.observe(Mount.VOICE, 401, True, expired) is AuthFailure.EXPIRED_KEY
    assert await journal.observe(Mount.VOICE, 401, False, None) is AuthFailure.MISSING

    assert [record.event for record in audit.records] == [
        AuditEvent.EXPIRED_KEY,
        AuditEvent.MISSING_KEY,
    ]
    assert audit.records[0].client_id == "retired-node"
    assert len(telemetry.events_named(LogEvent.AUTH_FAILED)) == 2


async def test_a_401_outside_the_mounts_is_nobodys_authentication_failure(
    journal: AuthJournal, audit: InMemoryAuditSink, telemetry: RecordingTelemetry
) -> None:
    assert await journal.observe(None, 401, False, None) is None

    assert audit.records == [] and telemetry.events == []
