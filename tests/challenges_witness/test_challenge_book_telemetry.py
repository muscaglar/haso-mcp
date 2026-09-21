"""What the challenge book tells operators: every step, every refusal, and never an id."""

from __future__ import annotations

from enum import Enum

import pytest

from haso_house.domain import (
    MAX_CHALLENGE_ROUNDS,
    ChallengeId,
    ConfirmationKind,
    EntryPoint,
    EvidenceKind,
    ReasonCode,
)
from haso_house.ports import (
    ChallengeError,
    ChallengeEvent,
    EvidenceVerdict,
    LabelValue,
    LogEvent,
    LogLevel,
    MetricName,
)
from haso_house.testing import Elm
from tests.challenges_witness.rig import (
    DIGEST,
    KITCHEN,
    LOUNGE,
    PROMPT,
    Desk,
    answer_at_once,
    binding,
    open_book,
    press_seen,
)

SOFT = ConfirmationKind.SOFT
WITNESS = ConfirmationKind.WITNESS


def _counted(desk: Desk, event: ChallengeEvent, **labels: LabelValue) -> float:
    """How often `event` was counted; without a `kind` label, for every kind together."""
    return desk.telemetry.total(MetricName.CHALLENGES, event=event, **labels)


def _only(desk: Desk, event: LogEvent) -> dict[str, object]:
    (line,) = desk.telemetry.events_named(event)
    return dict(line.fields)


def test_a_mint_is_logged_with_what_it_is_bound_to_in_numbers_only() -> None:
    desk = open_book(ttl_s=30)

    minted = desk.book.issue(binding(WITNESS), PROMPT)

    assert _only(desk, LogEvent.CHALLENGE_MINTED) == {
        "kind": WITNESS,
        "entity_count": 1,
        "ttl_s": 30,
    }
    (line,) = desk.telemetry.events_named(LogEvent.CHALLENGE_MINTED)
    assert line.context["challenge_id"] == minted.challenge_id, "nobody else could bind it yet"
    assert _counted(desk, ChallengeEvent.MINTED, kind=WITNESS) == 1


def test_a_superseded_challenge_is_logged_as_such() -> None:
    desk = open_book()
    desk.book.issue(binding(SOFT), PROMPT)

    desk.book.issue(binding(WITNESS), PROMPT)

    assert _only(desk, LogEvent.CHALLENGE_SUPERSEDED) == {"kind": SOFT}
    assert _counted(desk, ChallengeEvent.SUPERSEDED, kind=SOFT) == 1
    assert _counted(desk, ChallengeEvent.MINTED) == 2


async def test_a_confirmation_is_logged_with_its_rounds_and_how_long_it_took() -> None:
    desk = open_book()
    challenge_id = desk.book.issue(binding(SOFT), PROMPT).challenge_id
    await desk.clock.advance(3)
    desk.book.retry(challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)

    desk.book.consume(challenge_id)

    assert _only(desk, LogEvent.CHALLENGE_CONSUMED) == {
        "kind": SOFT,
        "rounds": 1,
        "waited_ms": 3000.0,
    }
    assert _counted(desk, ChallengeEvent.CONSUMED, kind=SOFT) == 1


def test_a_cancelled_challenge_is_logged_as_declined_and_an_unknown_id_is_not() -> None:
    desk = open_book()
    challenge_id = desk.book.issue(binding(SOFT), PROMPT).challenge_id

    desk.book.cancel(challenge_id)
    desk.book.cancel(challenge_id)

    assert _only(desk, LogEvent.CHALLENGE_DECLINED) == {"kind": SOFT}
    assert _counted(desk, ChallengeEvent.DECLINED) == 1


async def test_an_expiry_is_logged_under_its_own_challenge_not_under_whoever_found_it() -> None:
    desk = open_book(ttl_s=30)
    expired = desk.book.issue(binding(WITNESS), PROMPT).challenge_id
    await desk.clock.advance(31)

    found_by = {"client_id": LOUNGE, "request_id": "req-lounge", "challenge_id": "challenge-9"}
    with desk.telemetry.bound(**found_by):
        desk.book.issue(binding(SOFT, LOUNGE), PROMPT)

    (line,) = desk.telemetry.events_named(LogEvent.CHALLENGE_EXPIRED)
    assert dict(line.context) == {"challenge_id": expired}
    assert dict(line.fields) == {"kind": WITNESS, "rounds": 0}


async def test_every_refusal_is_a_warning_with_its_reason_code() -> None:
    desk = open_book()
    book = desk.book
    unknown = ChallengeId("never-issued")
    mine = book.issue(binding(WITNESS), PROMPT).challenge_id
    theirs = book.issue(binding(SOFT, LOUNGE), PROMPT).challenge_id

    with pytest.raises(ChallengeError):
        book.retry(unknown, KITCHEN, EntryPoint.ACT, DIGEST)
    with pytest.raises(ChallengeError):
        book.retry(mine, LOUNGE, EntryPoint.ACT, DIGEST)
    with pytest.raises(ChallengeError):
        book.consume(mine)
    for _ in range(MAX_CHALLENGE_ROUNDS):
        book.retry(theirs, LOUNGE, EntryPoint.ACT, DIGEST)
    with pytest.raises(ChallengeError):
        book.retry(theirs, LOUNGE, EntryPoint.ACT, DIGEST)
    await desk.clock.advance(60)
    with pytest.raises(ChallengeError):
        book.retry(mine, KITCHEN, EntryPoint.ACT, DIGEST)

    refusals = desk.telemetry.events_named(LogEvent.CHALLENGE_REFUSED)
    assert [line.fields["reason"] for line in refusals] == [
        ReasonCode.CHALLENGE_UNKNOWN,
        ReasonCode.CHALLENGE_MISMATCH,
        ReasonCode.CHALLENGE_MISMATCH,
        ReasonCode.CHALLENGE_ROUNDS_EXCEEDED,
        ReasonCode.CHALLENGE_EXPIRED,
    ]
    assert all(line.level is LogLevel.WARNING for line in refusals)
    assert _counted(desk, ChallengeEvent.REFUSED) == 5
    assert _counted(desk, ChallengeEvent.REFUSED, kind=WITNESS) == 3
    assert _counted(desk, ChallengeEvent.REFUSED, kind=SOFT) == 1
    assert _counted(desk, ChallengeEvent.REFUSED, kind=None) == 1, "an unknown id has no kind"


async def test_every_offer_gets_exactly_one_verdict() -> None:
    desk = open_book()
    early = press_seen(desk.clock.now())
    desk.book.offer(early)
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    desk.book.offer(early)
    await desk.clock.advance(2)
    desk.book.offer(press_seen(desk.clock.now()))

    accepted = _only(desk, LogEvent.WITNESS_EVIDENCE_ACCEPTED)
    rejected = desk.telemetry.events_named(LogEvent.WITNESS_EVIDENCE_REJECTED)

    assert accepted == {"evidence_kind": EvidenceKind.ENTITY_EDGE}
    assert [line.fields["verdict"] for line in rejected] == [
        EvidenceVerdict.NO_PENDING_CHALLENGE,
        EvidenceVerdict.OUTSIDE_WINDOW,
    ]
    assert [line.context.get("challenge_id") for line in rejected] == [None, challenge.challenge_id]
    assert all(line.level is LogLevel.WARNING for line in rejected)
    assert desk.telemetry.total(MetricName.WITNESS_EVIDENCE) == 3
    assert desk.telemetry.total(MetricName.WITNESS_EVIDENCE, verdict=EvidenceVerdict.ACCEPTED) == 1


async def test_nothing_the_book_emits_carries_an_id_an_entity_or_the_prompt() -> None:
    desk = open_book()
    challenge = desk.book.issue(binding(WITNESS), PROMPT)
    await desk.clock.advance(1)
    desk.book.offer(press_seen(desk.clock.now()))
    await answer_at_once(desk.book, desk.clock, challenge.challenge_id)
    desk.book.retry(challenge.challenge_id, KITCHEN, EntryPoint.ACT, DIGEST)
    desk.book.consume(challenge.challenge_id)

    emitted: list[object] = []
    for line in desk.telemetry.events:
        # `challenge_id` is a catalogued CONTEXT key: the id may be bound, never sent as a field.
        unbound = [value for key, value in line.context.items() if key != "challenge_id"]
        emitted += [*line.fields.values(), *unbound]
    for span in desk.telemetry.spans:
        emitted += list(span.attributes.values())
    for metric in desk.telemetry.metrics:
        emitted += list(metric.labels.values())
    words = {value.value if isinstance(value, Enum) else value for value in emitted}

    secrets = {
        challenge.challenge_id,
        PROMPT,
        Elm.lounge_blind,
        Elm.kitchen_button,
        KITCHEN,
        DIGEST,
    }
    assert emitted
    assert not words & secrets
