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


_F = AuthFailure
CHECKS: dict[str, KeyCheck | None] = {
    "no-check": None,
    "unknown": UNKNOWN,
    "expired": EXPIRED,
    "expired-and-suspended": EXPIRED_AND_SUSPENDED,
    "valid": VALID,
    "valid-operator": VALID_OPERATOR,
    "suspended": SUSPENDED,
}
CLASSIFIED: list[tuple[int, bool, str, AuthFailure | None]] = [
    # Only a 401 or a 403 is an authentication failure, whatever the key turned out to be.
    *((status, True, "expired", None) for status in (200, 307, 400, 429, 500)),
    # No bearer key at all.
    (401, False, "no-check", _F.MISSING),
    (403, False, "no-check", _F.MISSING),
    # A key no client has, or one nothing vouches for.
    (401, True, "unknown", _F.UNKNOWN_KEY),
    (403, True, "unknown", _F.UNKNOWN_KEY),
    (401, True, "no-check", _F.UNKNOWN_KEY),
    # A key past its lifetime is expired, whatever else is true of its client.
    (401, True, "expired", _F.EXPIRED_KEY),
    (403, True, "expired", _F.EXPIRED_KEY),
    (401, True, "expired-and-suspended", _F.EXPIRED_KEY),
    (403, True, "expired-and-suspended", _F.EXPIRED_KEY),
    # A valid key that was refused: its client is suspended, or it stood at the wrong door.
    (403, True, "suspended", _F.SUSPENDED),
    (403, True, "valid", _F.WRONG_MOUNT),
    (403, True, "valid-operator", _F.WRONG_MOUNT),
    # A 401 for a key the gate found valid is what the VERIFIER saw: an unknown key (a reload
    # between the two looks like this).
    (401, True, "valid", _F.UNKNOWN_KEY),
    (401, True, "suspended", _F.UNKNOWN_KEY),
]
"""The whole truth table: the answer's status, whether a key was presented, what the gate
found it to be, and the ONE reason that stands for."""


@pytest.mark.parametrize(("status", "presented", "check", "failure"), CLASSIFIED)
def test_every_refused_key_is_classified_as_exactly_one_failure(
    status: int, presented: bool, check: str, failure: AuthFailure | None
) -> None:
    assert classify(status, presented, CHECKS[check]) is failure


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

    await journal.report(Mount.HOUSEHOLD, AuthFailure.MISSING, None)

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


async def test_flush_puts_the_waiting_tallies_on_record_at_once(
    journal: AuthJournal, audit: InMemoryAuditSink
) -> None:
    await fail(journal, 3)
    await journal.report(Mount.HOUSEHOLD, AuthFailure.MISSING, None)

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
