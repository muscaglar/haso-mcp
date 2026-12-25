"""Insights: from audit records of Elm Cottage to the owner's weekly report, as text and as JSON."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta
from typing import TypedDict

from haso_house.domain import (
    AuditEvent,
    AuditKind,
    AuditRecord,
    ChallengeId,
    ClientId,
    DecisionId,
    DecisionOutcome,
    EntityId,
    EntryPoint,
    EnvelopeStatus,
    EvidenceKind,
    ReasonCode,
    Tier,
)
from haso_house.insights import (
    CallTally,
    MissedSentence,
    Spread,
    render_json,
    render_text,
    summarise,
)
from haso_house.testing import ELM_EPOCH


class _Stretch(TypedDict):
    since: datetime
    until: datetime


WEEK: _Stretch = {"since": ELM_EPOCH, "until": ELM_EPOCH + timedelta(days=7)}
STATUS, TOOL = EnvelopeStatus, EntryPoint
DIGEST_TELLY, DIGEST_KETTLE = "7e11" * 16, "4e77" * 16
STEERING = 'th\u00e9 "on"\x1b[2J\x9b2J\x7f\u202e\ud800'
"""A sentence with an escape, an 8-bit CSI, DEL, a right-to-left override and a lone surrogate."""


def call(
    tool: EntryPoint, status: EnvelopeStatus, client: str = "kitchen-node", **more: object
) -> AuditRecord:
    base = AuditRecord(at=ELM_EPOCH, kind=AuditKind.TOOL_CALL, client_id=ClientId(client))
    return replace(base, tool=tool, status=status, **more)


def challenge(event: AuditEvent, name: str, after_s: float, **more: object) -> AuditRecord:
    at = ELM_EPOCH + timedelta(seconds=after_s)
    base = AuditRecord(at=at, kind=AuditKind.CHALLENGE, tool=TOOL.ACT)
    return replace(base, event=event, challenge_id=ChallengeId(name), **more)


def decision(tier: Tier, *entity_ids: str, **more: object) -> AuditRecord:
    base = AuditRecord(at=ELM_EPOCH, kind=AuditKind.DECISION, tool=TOOL.ACT, tier=tier)
    asked = DecisionOutcome.NEEDS_CONFIRMATION
    return replace(base, outcome=asked, entity_ids=tuple(map(EntityId, entity_ids)), **more)


def test_calls_are_tallied_per_client_and_tool_and_a_coalesced_record_weighs_its_count() -> None:
    limited = ReasonCode.RATE_LIMITED
    report = summarise(
        [
            call(TOOL.ACT, STATUS.OK),
            call(TOOL.ACT, STATUS.PARTIAL),
            call(TOOL.ACT, STATUS.REFUSED, reason=ReasonCode.TAINTED_SESSION),
            call(TOOL.ACT, STATUS.REFUSED, reason=limited, count=5),
            call(TOOL.ACT, STATUS.MISS, reason=ReasonCode.NO_MATCH),
            call(TOOL.FIND, STATUS.OK, client="study-node"),
            AuditRecord(at=ELM_EPOCH, kind=AuditKind.AUTH, event=AuditEvent.UNKNOWN_KEY),
        ],
        **WEEK,
    )

    assert report.records == 7
    nothing = {"partial": 0, "needs_confirmation": 0, "unavailable": 0}
    assert report.calls == (
        CallTally(
            "kitchen-node", "act", calls=9, ok=1, refused=6, miss=1, **(nothing | {"partial": 1})
        ),
        CallTally("study-node", "find", calls=1, ok=1, refused=0, miss=0, **nothing),
    )
    assert list(report.refusals.items()) == [("rate_limited", 5), ("tainted_session", 1)]
    assert report.missed == (), "a target `act` did not find is no sentence to teach the house"


def test_missed_sentences_come_most_frequent_first_with_words_only_where_the_log_kept_them() -> (
    None
):
    heard = TOOL.HANDLE_UTTERANCE
    report = summarise(
        [
            call(heard, STATUS.MISS, text_digest=DIGEST_KETTLE, text=STEERING),
            *[call(heard, STATUS.MISS, text_digest=DIGEST_TELLY) for _ in range(3)],
            call(heard, STATUS.OK, text_digest="0" * 64, text="kitchen lights on"),
        ],
        **WEEK,
    )

    assert report.missed == (
        MissedSentence(3, None, DIGEST_TELLY),
        MissedSentence(1, STEERING, DIGEST_KETTLE),
    )
    text = render_text(report)
    assert "Fast-path misses: 4; different sentences: 2, the most frequent first\n" in text
    assert f"  3x  (words not kept; sha256 {DIGEST_TELLY[:12]})\n" in text
    shown = r'  1x  "thé \"on\"\u001b[2J\u009b2J\u007f\u202e\ud800"' + "\n"
    assert shown in text, "what somebody said never steers the terminal, and stays readable"
    assert "add an alias to the entity in Home Assistant, or a routine" in text


def test_the_text_shows_the_twenty_most_frequent_missed_sentences_and_counts_them_all() -> None:
    # A television left on is hundreds of different sentences: the owner reads the top of them.
    heard = [
        call(TOOL.HANDLE_UTTERANCE, STATUS.MISS, text_digest=f"{times:064x}", count=times)
        for times in range(1, 26)
    ]
    report = summarise(heard, **WEEK)

    text = render_text(report)

    assert "Fast-path misses: 325; different sentences: 25, the most frequent first\n" in text
    shown = [line.split()[0] for line in text.splitlines() if "(words not kept" in line]
    assert shown == [f"{times}x" for times in range(25, 5, -1)]
    assert len(json.loads(render_json(report))["missed"]) == 25, "the JSON report leaves none out"


def test_a_witness_counts_when_asked_for_and_when_pressed_and_the_wait_runs_from_the_mint() -> None:
    press = {"evidence_kind": EvidenceKind.ENTITY_EDGE}
    report = summarise(
        [
            decision(Tier.WITNESS, "cover.lounge_blind"),
            decision(Tier.WITNESS, "cover.lounge_blind", "cover.study_blind"),
            decision(Tier.WITNESS, "vacuum.downstairs"),
            decision(Tier.WITNESS, "cover.lounge_blind", dry_run=True),
            decision(Tier.KEY_ALONE, "light.kitchen_ceiling"),  # a soft round asks nobody to press
            challenge(AuditEvent.MINTED, "c-1", 0.0),
            challenge(AuditEvent.MINTED, "c-2", 60.0),
            challenge(AuditEvent.MINTED, "c-soft", 90.0),
            challenge(AuditEvent.CONSUMED, "c-1", 7.5, **press),
            challenge(AuditEvent.CONSUMED, "c-2", 81.0, **press),
            challenge(AuditEvent.CONSUMED, "c-before-the-week", 99.0, **press),
            challenge(AuditEvent.CONSUMED, "c-soft", 95.0),  # a spoken yes is no press
            challenge(AuditEvent.REFUSED, "c-3", 99.0, reason=ReasonCode.CHALLENGE_EXPIRED),
        ],
        **WEEK,
    )

    assert list(report.witness.asked.items()) == [("act cover", 2), ("act vacuum", 1)]
    assert (report.witness.given, report.witness.press_s) == (3, Spread(2, p50=7.5, p95=21.0))
    assert (
        "Witness: 3 asked for, 3 given; from the prompt to the press "
        "p50 7.5 s, p95 21 s (2 measured)\n  act cover   2\n  act vacuum  1\n"
    ) in render_text(report)


def test_real_actions_undos_and_dry_runs_are_told_apart() -> None:
    lamp = (EntityId("light.kitchen_ceiling"),)
    ran = AuditRecord(at=ELM_EPOCH, kind=AuditKind.EXECUTION, tool=TOOL.ACT, entity_ids=lamp)
    report = summarise(
        [
            ran,
            ran,
            replace(ran, tool=TOOL.UNDO, undo_of=DecisionId("d-17")),
            replace(ran, entity_ids=(), failed_ids=lamp),  # a dead bulb: nothing changed
            call(TOOL.ACT, STATUS.OK, dry_run=True),
            call(TOOL.ACT, STATUS.OK),
        ],
        **WEEK,
    )

    assert (report.actions, report.undos, report.failed, report.dry_runs) == (3, 1, 1, 1)
    assert "Actions: 3 carried out (1 an undo); failed: 1; dry runs: 1\n" in render_text(report)


def test_a_replay_of_old_sentences_is_counted_as_dry_runs_and_as_nothing_else() -> None:
    missed = call(TOOL.HANDLE_UTTERANCE, STATUS.MISS, text_digest=DIGEST_TELLY, duration_ms=900)
    refused = call(TOOL.ACT, STATUS.REFUSED, reason=ReasonCode.TAINTED_SESSION, duration_ms=900)
    report = summarise(
        [replace(missed, dry_run=True), replace(refused, dry_run=True), call(TOOL.ACT, STATUS.OK)],
        **WEEK,
    )

    assert (report.dry_runs, report.records) == (2, 3)
    assert (report.missed, report.refusals, report.durations_ms) == ((), {}, {})
    assert [(row.tool, row.calls) for row in report.calls] == [("act", 1)]


def test_durations_are_nearest_rank_percentiles_per_tool_of_the_calls_that_carry_one() -> None:
    timed = [call(TOOL.ACT, STATUS.OK, duration_ms=ms) for ms in range(20, 0, -1)]
    report = summarise(
        [*timed, call(TOOL.FIND, STATUS.OK, duration_ms=3), call(TOOL.QUERY, STATUS.OK)], **WEEK
    )

    assert report.durations_ms == {"act": Spread(20, p50=10, p95=19), "find": Spread(1, 3, 3)}
    assert "  act   p50 10 ms, p95 19 ms (20 measured)\n" in render_text(report)


def test_the_header_names_the_first_record_so_that_a_log_that_starts_late_shows() -> None:
    days_in = [
        replace(call(TOOL.ACT, STATUS.OK), at=ELM_EPOCH + timedelta(days=n)) for n in (5, 2, 3)
    ]

    assert render_text(summarise(days_in, **WEEK)).startswith(
        "haso-mcp insights, 2026-03-02 08:00 to 2026-03-09 08:00 UTC: 3 audit records, "
        "the first at 2026-03-04 08:00\n"
    )


def test_the_header_says_how_much_of_the_trail_could_not_be_read() -> None:
    report = summarise([call(TOOL.ACT, STATUS.OK)], **WEEK, unreadable=2)

    assert (
        render_text(report)
        .splitlines()[0]
        .endswith("1 audit records, the first at 2026-03-02 08:00, 2 lines that cannot be read")
    )


def test_a_week_in_which_nothing_happened_is_still_a_whole_report() -> None:
    report = summarise([], **WEEK)

    assert render_text(report).split("\n\n") == [
        "haso-mcp insights, 2026-03-02 08:00 to 2026-03-09 08:00 UTC: 0 audit records",
        "Requests per client and tool\n  none",
        "Refusals by reason\n  none",
        "Fast-path misses: 0; different sentences: 0, the most frequent first\n  none",
        "Witness: 0 asked for, 0 given\n  none",
        "Actions: 0 carried out (0 an undo); failed: 0; dry runs: 0",
        "Request duration per tool\n  none\n",
    ]


def test_the_json_report_is_the_same_report_with_times_in_iso_format() -> None:
    report = summarise(
        [
            call(TOOL.HANDLE_UTTERANCE, STATUS.MISS, text_digest=DIGEST_TELLY, duration_ms=12),
            decision(Tier.WITNESS, "cover.lounge_blind"),
        ],
        **WEEK,
    )

    assert json.loads(render_json(report)) == {
        "since": "2026-03-02T08:00:00+00:00",
        "until": "2026-03-09T08:00:00+00:00",
        "records": 2,
        "first": "2026-03-02T08:00:00+00:00",
        "unreadable": 0,
        "calls": [
            {
                "client": "kitchen-node",
                "tool": "handle_utterance",
                "calls": 1,
                "ok": 0,
                "partial": 0,
                "refused": 0,
                "needs_confirmation": 0,
                "unavailable": 0,
                "miss": 1,
            }
        ],
        "refusals": {},
        "missed": [{"times": 1, "text": None, "digest": DIGEST_TELLY}],
        "witness": {"asked": {"act cover": 1}, "given": 0, "press_s": None},
        "narrowing": [],
        "actions": 0,
        "undos": 0,
        "failed": 0,
        "dry_runs": 0,
        "durations_ms": {"handle_utterance": {"samples": 1, "p50": 12, "p95": 12}},
    }
