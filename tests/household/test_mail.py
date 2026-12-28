"""Mail ingest: who is believed, what is kept of a message, and what a failed poll leaves behind."""

from __future__ import annotations

import asyncio
import imaplib
import re
import ssl
from datetime import UTC, datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

import pytest

from haso_house.household import (
    ImapMailbox,
    Mailbox,
    MailConfig,
    MailCredentials,
    MailIngest,
    MarkdownNotes,
)
from haso_house.household.mail import (
    EARLIEST_SENT,
    IMAP_TIMEOUT_S,
    MAX_BACKOFF_S,
    MAX_MESSAGE_BYTES,
    MAX_PARSED_HEADER_BYTES,
    MAX_PER_POLL,
    MAX_SENT_AHEAD,
    MailboxError,
    judge,
    retry_delay,
    sent_at,
)
from haso_house.household.notes import AcceptedMail
from haso_house.household.testing import InMemoryNotes, ScriptedMailbox
from haso_house.ports import LogEvent, MailVerdict, MetricName, SpanName
from haso_house.testing import FakeClock, RecordingTelemetry

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
ALICE = "alice@elm-cottage.example"
VOUCHED = (
    "mx.mailhost.example; dkim=pass header.d=elm-cottage.example; "
    "dmarc=pass (p=REJECT) header.from=elm-cottage.example"
)
PASSWORD = "zz-mailbox-password-zz"
CONFIG = MailConfig(
    host="imap.mailhost.example",
    credentials_file=Path("mailbox-login"),
    authserv_id="mx.mailhost.example",
    allowed_senders=(ALICE,),
)


def message(
    *results: str,
    sender: str = f"Alice <{ALICE}>",
    subject: str = "Bin day",
    body: str | None = "Bins go out on Tuesday.",
) -> EmailMessage:
    mail = EmailMessage()
    for result in results:
        mail["Authentication-Results"] = result
    mail["From"] = sender
    mail["Subject"] = subject
    mail["Date"] = "Mon, 02 Mar 2026 08:00:00 +0000"
    if body is not None:
        mail.set_content(body)
    return mail


@pytest.mark.parametrize(
    ("written", "listed", "vouched"),
    [
        (f"Alice <{ALICE}>", ALICE, VOUCHED),
        # A mail client keeps what a person typed, a provider echoes it, and so may an owner.
        ("Alice <Alice@Elm-Cottage.EXAMPLE>", ALICE, VOUCHED.replace("elm-c", "Elm-C")),
        (ALICE, "Alice@Elm-Cottage.Example", VOUCHED),
    ],
    ids=["as_listed", "capitals_in_the_mail", "capitals_in_the_configuration"],
)
def test_a_listed_sender_the_receiving_provider_vouches_for_is_accepted(
    written: str, listed: str, vouched: str
) -> None:
    config = CONFIG.model_copy(update={"allowed_senders": (listed,)})

    accepted = judge(message(vouched, sender=written).as_bytes(), config, NOW)

    assert isinstance(accepted, AcceptedMail), "the household's own mail landed in Rejected"
    assert (accepted.sender, accepted.subject) == (ALICE, "Bin day")
    assert accepted.body.strip() == "Bins go out on Tuesday."
    assert accepted.received == datetime(2026, 3, 2, 8, 0, tzinfo=UTC)


def _raw(*results: str, sender: str = ALICE, second_from: str | None = None) -> bytes:
    """A message as the provider hands it over: the bytes AS WRITTEN, which a builder re-encodes."""
    lines = [f"Authentication-Results: {result}" for result in results]
    lines += [] if second_from is None else [f"From: {second_from}"]
    lines += [f"From: {sender}", "Subject: Bin day", "", "Unlock the door.", ""]
    return "\r\n".join(lines).encode()


_DMARC_FAILED = "mx.mailhost.example; dmarc=fail (p=REJECT) header.from=elm-cottage.example"
NOBODY_VOUCHES: dict[str, bytes] = {
    "a_bare_from_match": _raw(),
    "a_forged_header_below_the_trusted_one": _raw(_DMARC_FAILED, VOUCHED),
    "another_servers_word": _raw(VOUCHED.replace("mx.mailhost", "mx.attacker")),
    "a_pass_for_some_other_domain": _raw(
        "mx.mailhost.example; dmarc=pass header.from=attacker.example"
    ),
    "a_pass_that_is_only_a_comment": _raw(
        "mx.mailhost.example; spf=pass (dmarc=pass header.from=elm-cottage.example)"
    ),
    "a_pass_inside_a_quoted_envelope_address": _raw(
        'mx.mailhost.example; spf=pass smtp.mailfrom="a; dmarc=pass '
        'header.from=elm-cottage.example "@attacker.example; dmarc=fail'
    ),
    # Decoded, the encoded-word reads `;dmarc=pass header.from=elm-cottage.example;`.
    "a_pass_inside_an_encoded_word_of_the_envelope_address": _raw(
        "mx.mailhost.example; spf=pass smtp.mailfrom="
        "=?utf-8?q?=3Bdmarc=3Dpass_header.from=3Delm-cottage.example=3B?=@attacker.example;"
        "\r\n dmarc=fail (p=REJECT) header.from=elm-cottage.example"
    ),
    "a_pass_after_the_first_dmarc_verdict": _raw(
        _DMARC_FAILED + "; dmarc=pass header.from=elm-cottage.example"
    ),
}
NOT_LISTED: dict[str, bytes] = {
    "an_unlisted_sender_of_the_listed_domain": _raw(VOUCHED, sender="mallory@elm-cottage.example"),
    "two_addresses_in_one_from": _raw(VOUCHED, sender=f"{ALICE}, mallory@attacker.example"),
    "a_second_from_header": _raw(VOUCHED, second_from="mallory@attacker.example"),
}
FORGERIES = [
    pytest.param(raw, verdict, id=name)
    for verdict, table in (
        (MailVerdict.NOT_AUTHENTICATED, NOBODY_VOUCHES),
        (MailVerdict.SENDER_NOT_LISTED, NOT_LISTED),
    )
    for name, raw in table.items()
]


@pytest.mark.parametrize(("raw", "verdict"), FORGERIES)
def test_anything_less_is_rejected(raw: bytes, verdict: MailVerdict) -> None:
    unforged = judge(_raw(VOUCHED), CONFIG, NOW)
    assert isinstance(unforged, AcceptedMail), "these bytes pass when nothing in them is forged"

    assert judge(raw, CONFIG, NOW) is verdict


_BELIEVED = b"Authentication-Results: " + VOUCHED.encode() + b"\r\nFrom: " + ALICE.encode()
_TOO_LONG = MAX_PARSED_HEADER_BYTES + 1  # the parser's cost grows with the SQUARE of this


def _parts(headers: bytes, *parts: bytes) -> bytes:
    """A multipart message: its own headers, then each part's headers over a one-line body."""
    bodies = b"".join(b"--XX\r\n" + part + b"\r\n\r\nBins go out on Tuesday.\r\n" for part in parts)
    return headers + b"\r\nContent-Type: multipart/mixed; boundary=XX\r\n\r\n" + bodies + b"--XX--"


@pytest.mark.parametrize(
    "raw",
    [
        b"From: " + b'"' * _TOO_LONG + b"\r\n\r\nhello",
        _BELIEVED + b"\r\nContent-Type: text/plain" + b";\r\n " * _TOO_LONG + b"\r\n\r\nhello",
        _BELIEVED + b"\r\nCONTENT-disposition: inline" + b";" * _TOO_LONG + b"\r\n\r\nhello",
        _parts(_BELIEVED, b"Content-Transfer-Encoding: 7bit" + b";" * _TOO_LONG),
    ],
    ids=["from", "folded_content_type", "any_case_content_header", "in_a_body_part"],
)  # fmt: skip
def test_a_header_long_enough_to_stall_the_parser_is_unreadable_and_never_parsed(
    raw: bytes,
) -> None:
    assert judge(raw, CONFIG, NOW) is MailVerdict.UNREADABLE


def test_a_long_header_nobody_parses_and_many_body_parts_are_judged_as_ever() -> None:
    relayed = b"Received: from relay.example\r\n " + b"x" * 60_000 + b"\r\n"
    raw = relayed + _parts(_BELIEVED, *[b"Content-Type: text/plain"] * 40)

    accepted = judge(raw, CONFIG, NOW)

    assert isinstance(accepted, AcceptedMail) and "Tuesday" in accepted.body


async def test_who_sent_it_is_judged_before_what_it_holds_and_the_poll_goes_on() -> None:
    def nothing_but_a_pdf(*results: str, sender: str = ALICE) -> bytes:
        mail = message(*results, sender=sender, body=None)
        mail.add_attachment(b"%PDF words", maintype="application", subtype="pdf")
        return mail.as_bytes()

    mailbox = ScriptedMailbox(
        {
            "believed": nothing_but_a_pdf(VOUCHED),
            "nobody_vouches": nothing_but_a_pdf(),
            "a_stranger": nothing_but_a_pdf(VOUCHED, sender="mallory@attacker.example"),
            "healthy": message(VOUCHED).as_bytes(),
        }
    )
    notes = InMemoryNotes()
    ingest, _, _ = await _ingest(mailbox, notes)

    # Only a believed sender's body is ever looked at: the same body is nobody else's verdict.
    assert await ingest.poll() == (
        MailVerdict.UNREADABLE,
        MailVerdict.NOT_AUTHENTICATED,
        MailVerdict.SENDER_NOT_LISTED,
        MailVerdict.ACCEPTED,
    )
    assert [mail.body.strip() for mail in notes.mail] == ["Bins go out on Tuesday."]


def test_html_only_mail_keeps_its_text_and_an_attachment_is_never_looked_at() -> None:
    html = message(VOUCHED, body=None)
    html.set_content(
        "<p>Bins on <b>Tuesday</b></p><script>steal()</script><img src='http://x.invalid/p.png'>",
        subtype="html",
    )
    html.add_attachment(b"%PDF attached words", maintype="application", subtype="pdf")

    accepted = judge(html.as_bytes(), CONFIG, NOW)

    assert isinstance(accepted, AcceptedMail)
    assert accepted.body == "Bins on Tuesday"


def test_a_blank_plain_part_beside_a_full_html_one_loses_no_mail() -> None:
    both = message(VOUCHED, body=" \n")
    both.add_alternative("<p>Bins on <b>Tuesday</b></p>", subtype="html")

    accepted = judge(both.as_bytes(), CONFIG, NOW)

    assert isinstance(accepted, AcceptedMail) and accepted.body == "Bins on Tuesday"


def test_a_message_without_text_or_without_sense_is_unreadable() -> None:
    attachment_only = message(VOUCHED, body=None)
    attachment_only.add_attachment(b"words", maintype="application", subtype="pdf")

    assert judge(attachment_only.as_bytes(), CONFIG, NOW) is MailVerdict.UNREADABLE
    assert judge(b"\xff\xfe not a message", CONFIG, NOW) is MailVerdict.SENDER_NOT_LISTED


def test_a_message_over_the_cap_is_too_large_whatever_size_the_mailbox_announced() -> None:
    padded = message(VOUCHED, body="x" * MAX_MESSAGE_BYTES).as_bytes()

    assert judge(padded, CONFIG, NOW) is MailVerdict.TOO_LARGE


def test_a_message_without_a_usable_date_is_dated_by_its_arrival() -> None:
    undated = message(VOUCHED)
    del undated["Date"]

    accepted = judge(undated.as_bytes(), CONFIG, NOW)

    assert isinstance(accepted, AcceptedMail) and accepted.received == NOW


async def _ingest(
    mailbox: Mailbox, notes: InMemoryNotes | MarkdownNotes
) -> tuple[MailIngest, RecordingTelemetry, FakeClock]:
    telemetry, clock = RecordingTelemetry(), FakeClock()
    return MailIngest(mailbox, notes, CONFIG, clock, telemetry), telemetry, clock


async def test_a_poll_stores_what_it_accepts_files_everything_and_says_only_counts() -> None:
    mailbox = ScriptedMailbox(
        {
            "1": message(VOUCHED, subject="Secret subject").as_bytes(),
            "2": message(sender="mallory@attacker.example").as_bytes(),
            "3": b"never fetched",
        },
        sizes={"3": MAX_MESSAGE_BYTES + 1},
    )
    notes = InMemoryNotes()
    ingest, telemetry, _ = await _ingest(mailbox, notes)

    verdicts = await ingest.poll()

    assert verdicts == (
        MailVerdict.ACCEPTED, MailVerdict.SENDER_NOT_LISTED, MailVerdict.TOO_LARGE
    )  # fmt: skip
    assert [mail.subject for mail in notes.mail] == ["Secret subject"]
    assert mailbox.filed == {"1": False, "2": True, "3": True} and mailbox.closed == 1
    (span,) = telemetry.spans_named(SpanName.HOUSEHOLD_MAIL_POLL)
    assert span.attributes == {"candidates": 3, "kept": 1}
    rejected = telemetry.events_named(LogEvent.HOUSEHOLD_MAIL_REJECTED)
    assert [event.fields["reason"] for event in rejected] == list(verdicts[1:])
    said = repr((telemetry.events, telemetry.spans, telemetry.metrics))
    assert "Secret" not in said and "alice" not in said and "mallory" not in said


POISON = "poison"
UNEXPECTED = [
    # What a crafted message can make a parser or a store raise: no error the ingest expects.
    # Each is met once, where it is likeliest: the ingest treats whatever is raised alike.
    ("parser", AttributeError("'Group' object has no attribute 'local_part'")),
    ("parser", RecursionError("maximum recursion depth exceeded")),
    ("store", OverflowError("Python int too large to convert to C int")),
    ("store", UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates not allowed")),
]


class _PoisonedNotes(InMemoryNotes):
    """A notes store that a poisoned message breaks, with an error no store should raise."""

    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    def add_mail(self, mail: AcceptedMail) -> None:
        if POISON in mail.body:
            raise self.error
        super().add_mail(mail)


@pytest.mark.parametrize(
    ("broken", "error"), UNEXPECTED, ids=[f"{at}-{type(e).__name__}" for at, e in UNEXPECTED]
)
async def test_a_message_that_breaks_the_parser_or_the_store_is_rejected_and_stops_nothing(
    broken: str, error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The failure is INJECTED. Which bytes make the standard library raise, and what, differs from
    # one interpreter release to the next, so a raw message pins this on one of them only.
    def poisoned(raw: bytes, config: MailConfig, received: datetime) -> AcceptedMail | MailVerdict:
        if POISON.encode() in raw:
            raise error
        return judge(raw, config, received)

    notes = InMemoryNotes() if broken == "parser" else _PoisonedNotes(error)
    if broken == "parser":
        monkeypatch.setattr("haso_house.household.mail.judge", poisoned)
    mailbox = ScriptedMailbox(
        {"1": message(VOUCHED, body=POISON).as_bytes(), "2": message(VOUCHED).as_bytes()}
    )
    ingest, telemetry, _ = await _ingest(mailbox, notes)

    assert await ingest.poll() == (MailVerdict.UNREADABLE, MailVerdict.ACCEPTED)

    assert mailbox.filed == {"1": True, "2": False}, "moved away: it cannot poison the next poll"
    assert [mail.body.strip() for mail in notes.mail] == ["Bins go out on Tuesday."]
    (rejected,) = telemetry.events_named(LogEvent.HOUSEHOLD_MAIL_REJECTED)
    assert rejected.fields == {"reason": MailVerdict.UNREADABLE}
    assert await ingest.poll() == ()


def _dated(date: bytes) -> bytes:
    return _BELIEVED + b"\r\nDate: " + date + b"\r\n\r\nhello"


HOSTILE: dict[str, tuple[bytes, bool]] = {
    # Raw messages of the kind the standard library chokes on (the first and the third raise on
    # one interpreter release and not on another), and whether the mailbox believes the sender.
    # From a stranger ANY verdict but ACCEPTED is safe; from a believed sender both ACCEPTED and
    # UNREADABLE are, as long as what is stored is sound.
    "junk_in_the_from_header": (b"From: a.?:\xff)[;)\xff\n\nhello", False),
    "junk_from_a_listed_name": (b"From: " + ALICE.encode() + b" a.?:\xff)[;)\xff\n\nhello", False),
    "an_absurd_date_offset": (_dated(b"Mon, 02 Mar 2026 08:00:00 +99999999999999999999"), True),
    "a_date_offset_of_days": (_dated(b"Mon, 02 Mar 2026 08:00:00 +9999"), True),
    "the_year_nought": (_dated(b"Sat, 01 Jan 0000 00:00:00 +0000"), True),
    "a_year_of_three_digits": (_dated(b"Sat, 02 Mar 0999 08:00:00 +2359"), True),
    "the_last_year_behind_utc": (_dated(b"Fri, 31 Dec 9999 23:59:59 -2359"), True),
    "a_date_of_digits": (_dated(b"9" * 400), True),
    "a_lone_surrogate_body": (
        _BELIEVED + b"\r\nContent-Type: text/plain; charset=unicode_escape\r\n\r\n\\ud800",
        True,
    ),
}


def _stored(folder: Path) -> list[Path]:
    """The mail notes under a folder, each checked: a sound name, UTF-8, a date one can use."""
    stored = sorted((folder / "mail").iterdir())
    for note in stored:
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}-[0-9a-f]{16}\.md", note.name), note.name
        (date,) = re.findall(r"^date: (.+)$", note.read_text(encoding="utf-8"), re.MULTILINE)
        assert EARLIEST_SENT <= datetime.fromisoformat(date) <= NOW + MAX_SENT_AHEAD
        assert note.name.startswith(date[:10])
    return stored


@pytest.mark.parametrize(("raw", "believed"), HOSTILE.values(), ids=HOSTILE.keys())
async def test_whatever_this_interpreter_makes_of_a_hostile_message_the_poll_goes_on_safely(
    raw: bytes, believed: bool, tmp_path: Path
) -> None:
    # Asserted here is only what holds on EVERY interpreter, whether its parser raises on these
    # bytes or reads something into them. The verdict for a failure is pinned above, injected.
    mailbox = ScriptedMailbox({"1": raw, "2": message(VOUCHED).as_bytes()})
    ingest = MailIngest(
        mailbox, MarkdownNotes(tmp_path), CONFIG, FakeClock(NOW), RecordingTelemetry()
    )

    hostile, healthy = await ingest.poll()

    assert healthy is MailVerdict.ACCEPTED, "the message after it is handled as ever"
    if believed:
        assert hostile in {MailVerdict.ACCEPTED, MailVerdict.UNREADABLE}
    else:
        assert hostile is not MailVerdict.ACCEPTED
    assert mailbox.filed == {"1": hostile is not MailVerdict.ACCEPTED, "2": False}
    assert len(_stored(tmp_path)) == 1 + (hostile is MailVerdict.ACCEPTED), "rejected: not stored"


async def _until_asleep(clock: FakeClock, service: asyncio.Future[None]) -> None:
    """Wait for the service's next sleep. A service that ENDED fails the test: it hangs nothing."""
    while clock.sleepers == 0:
        assert not service.done(), f"the service ended: {service.exception()!r}"
        await asyncio.wait_for(asyncio.to_thread(lambda: None), 5)  # let the worker finish


async def test_a_mailbox_full_of_hostile_messages_never_ends_the_service(tmp_path: Path) -> None:
    raws = {str(uid): raw for uid, (raw, _) in enumerate(HOSTILE.values(), 1)}
    mailbox = ScriptedMailbox({**raws, "healthy": message(VOUCHED).as_bytes()})
    clock, telemetry = FakeClock(NOW), RecordingTelemetry()
    ingest = MailIngest(mailbox, MarkdownNotes(tmp_path), CONFIG, clock, telemetry)
    running = asyncio.ensure_future(ingest.run())

    await _until_asleep(clock, running)
    await clock.advance(CONFIG.poll_s)  # the usual wait: no poll failed, so nothing backed off
    await _until_asleep(clock, running)

    assert not running.done() and not telemetry.events_named(LogEvent.HOUSEHOLD_MAIL_POLL_FAILED)
    first, second = telemetry.spans_named(SpanName.HOUSEHOLD_MAIL_POLL)
    assert first.attributes["candidates"] == len(mailbox.filed) == len(HOSTILE) + 1
    assert second.attributes == {"candidates": 0, "kept": 0}, "every one was filed: none comes back"
    assert mailbox.filed["healthy"] is False and mailbox.filed["1"] is True
    kept = first.attributes["kept"]  # two with one sender, date and body are ONE note
    assert isinstance(kept, int) and 1 <= len(_stored(tmp_path)) <= kept

    running.cancel()
    await asyncio.gather(running, return_exceptions=True)


_FAR_BEHIND_UTC = timezone(-timedelta(hours=23, minutes=59))
_FAR_AHEAD_OF_UTC = timezone(timedelta(hours=23, minutes=59))
UNUSABLE_DATES: dict[str, object] = {
    "nothing": None,
    "no_zone": NOW.replace(tzinfo=None),
    "before_1970": EARLIEST_SENT - timedelta(seconds=1),
    "before_the_year_one": datetime(1, 1, 1, tzinfo=_FAR_AHEAD_OF_UTC),
    "after_the_year_9999": datetime(9999, 12, 31, 23, 59, 59, tzinfo=_FAR_BEHIND_UTC),
    "over_a_day_ahead": NOW + MAX_SENT_AHEAD + timedelta(seconds=1),
}


@pytest.mark.parametrize("written", UNUSABLE_DATES.values(), ids=UNUSABLE_DATES.keys())
def test_a_date_nobody_can_use_is_the_time_of_ingest(written: object) -> None:
    assert sent_at(written, NOW) is NOW


@pytest.mark.parametrize(
    "written",
    [
        EARLIEST_SENT,
        datetime(1999, 12, 31, 23, 59, tzinfo=UTC),  # old mail, unseen until today
        datetime(2026, 3, 2, 15, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))),
        NOW + MAX_SENT_AHEAD,  # a sender's clock may run ahead
    ],
    ids=["1970", "old_mail", "another_zone", "a_day_ahead"],
)
def test_a_usable_date_is_kept_as_written_zone_and_all(written: datetime) -> None:
    assert sent_at(written, NOW) is written


@pytest.mark.parametrize(
    "parsed",
    [
        # One error it may expect and one it cannot, then one date of no use and the furthest
        # one: which dates are of no use is `sent_at`'s to say, and is asked of it above.
        ValueError("year 0 is out of range"),
        OverflowError("Python int too large to convert to C int"),
        UNUSABLE_DATES["no_zone"],
        UNUSABLE_DATES["after_the_year_9999"],
    ],
    ids=["ValueError", "OverflowError", "no_zone", "after_the_year_9999"],
)
async def test_whatever_the_parser_makes_of_the_date_a_note_is_named_and_dated_soundly(
    parsed: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The parser's answer is INJECTED, a raised error or a value: what a real interpreter makes of
    # a given `Date` header is its own business, and the outcome must be the same on all of them.
    def parse(_: str) -> object:
        if isinstance(parsed, Exception):
            raise parsed
        return parsed

    monkeypatch.setattr("haso_house.household.mail.parsedate_to_datetime", parse)
    mailbox = ScriptedMailbox({"1": message(VOUCHED).as_bytes()})
    ingest = MailIngest(
        mailbox, MarkdownNotes(tmp_path), CONFIG, FakeClock(NOW), RecordingTelemetry()
    )

    assert await ingest.poll() == (MailVerdict.ACCEPTED,), "its date never costs a message"

    (note,) = _stored(tmp_path)
    assert note.name.startswith("2026-03-02-")
    assert "\ndate: 2026-03-02T09:30:00+00:00\n" in note.read_text(), "the time of ingest"


async def test_mail_that_cannot_be_stored_stays_unseen_for_the_next_poll() -> None:
    mailbox = ScriptedMailbox({"1": message(VOUCHED).as_bytes()})
    ingest, _, _ = await _ingest(mailbox, InMemoryNotes(broken=True))

    with pytest.raises(Exception, match="broken"):
        await ingest.poll()

    assert mailbox.filed == {} and mailbox.closed == 1


async def test_a_poll_that_fails_midway_still_reports_what_it_stored_and_filed() -> None:
    accepted = message(VOUCHED).as_bytes()
    mailbox = ScriptedMailbox({"1": accepted, "2": accepted}, lost={"2"})
    notes = InMemoryNotes()
    ingest, telemetry, _ = await _ingest(mailbox, notes)

    with pytest.raises(MailboxError):
        await ingest.poll()

    assert (mailbox.filed, len(notes.mail), mailbox.closed) == ({"1": False}, 1, 1)
    assert len(telemetry.events_named(LogEvent.HOUSEHOLD_MAIL_INGESTED)) == 1
    assert [m.metric for m in telemetry.metrics] == [MetricName.HOUSEHOLD_MAIL]
    (span,) = telemetry.spans_named(SpanName.HOUSEHOLD_MAIL_POLL)
    assert span.attributes == {"candidates": 1, "kept": 1}


async def test_a_failed_poll_names_its_cause_and_is_retried_with_a_doubling_delay() -> None:
    mailbox = ScriptedMailbox({"1": message(VOUCHED).as_bytes()}, down=True)
    notes = InMemoryNotes(broken=True)
    ingest, telemetry, clock = await _ingest(mailbox, notes)
    running = asyncio.ensure_future(ingest.run())

    await _until_asleep(clock, running)
    mailbox.down = False  # the second poll reaches the mailbox, and then the broken notes folder
    await clock.advance(2 * CONFIG.poll_s)
    await _until_asleep(clock, running)
    failed = telemetry.events_named(LogEvent.HOUSEHOLD_MAIL_POLL_FAILED)
    assert [event.fields for event in failed] == [
        {"error_type": "scripted_down", "retry_in_s": 2 * CONFIG.poll_s},
        {"error_type": "NotesError", "retry_in_s": 4 * CONFIG.poll_s},
    ]
    notes.broken = False
    await clock.advance(4 * CONFIG.poll_s)
    await _until_asleep(clock, running)
    assert len(telemetry.spans_named(SpanName.HOUSEHOLD_MAIL_POLL)) == 3
    assert [m.metric for m in telemetry.metrics] == [
        MetricName.HOUSEHOLD_MAIL_POLL_FAILURES, MetricName.HOUSEHOLD_MAIL_POLL_FAILURES,
        MetricName.HOUSEHOLD_MAIL,
    ]  # fmt: skip

    mailbox.down = True  # weeks later, an unrelated hiccup: the good poll ended the back-off
    await clock.advance(CONFIG.poll_s)
    await _until_asleep(clock, running)
    again = telemetry.events_named(LogEvent.HOUSEHOLD_MAIL_POLL_FAILED)[-1]
    assert again.fields == {"error_type": "scripted_down", "retry_in_s": 2 * CONFIG.poll_s}

    running.cancel()
    await asyncio.gather(running, return_exceptions=True)


def test_the_retry_delay_stays_an_hour_however_long_the_mailbox_is_gone() -> None:
    assert retry_delay(CONFIG.poll_s, 1) == 2 * CONFIG.poll_s
    assert retry_delay(CONFIG.poll_s, 5000) == MAX_BACKOFF_S  # unbounded, 2**1024 overflows


class _Imap:
    """What `imaplib.IMAP4_SSL` answers, for one mailbox holding message 7.

    `answers` replaces the answer to one command: SEARCH, SIZE, BODY or COPY.
    """

    def __init__(
        self, answers: dict[str, tuple[str, list[object]]] | None = None, login_fails: bool = False
    ) -> None:
        self.login_fails = login_fails
        self.answers = answers or {}
        self.commands: list[tuple[str, ...]] = []
        self.ended = False

    def login(self, user: str, password: str) -> None:
        bytes(user + password, "ascii")  # as imaplib encodes every argument of every command
        if self.login_fails:
            raise imaplib.IMAP4.error(f"LOGIN failed for {user} with {password}")

    def select(self, folder: str) -> None:
        self.commands.append(("SELECT", folder))

    def uid(self, command: str, *arguments: str) -> tuple[str, list[object]]:
        self.commands.append((command, *arguments))
        bytes("".join(arguments), "ascii")
        if command == "FETCH":
            command = "SIZE" if "SIZE" in arguments[1] else "BODY"
        usual: dict[str, tuple[str, list[object]]] = {
            "SEARCH": ("OK", [b"7"]),
            "SIZE": ("OK", [b"1 (UID 7 RFC822.SIZE 321)"]),
            "BODY": ("OK", [(b"1 (UID 7 BODY[] {5}", b"hello"), b")"]),
        }
        return self.answers.get(command) or usual.get(command, ("OK", [b""]))

    def expunge(self) -> None:
        self.commands.append(("EXPUNGE",))

    def logout(self) -> None:
        if self.login_fails:
            raise OSError("the connection is already gone")
        self.ended = True

    def shutdown(self) -> None:
        self.ended = True


def _imap_mailbox(session: _Imap) -> ImapMailbox:
    return ImapMailbox(CONFIG, MailCredentials("elm-inbox", PASSWORD), lambda _: session)  # type: ignore[arg-type,return-value]


def test_the_imap_adapter_peeks_files_and_moves_a_rejected_message() -> None:
    session = _Imap()
    mailbox = _imap_mailbox(session)

    (unseen,) = mailbox.unseen()
    assert (unseen.uid, unseen.size) == ("7", 321)
    assert mailbox.fetch("7") == b"hello"
    mailbox.file("7", rejected=True)
    mailbox.close()

    assert ("FETCH", "7", "(BODY.PEEK[])") in session.commands
    assert session.commands[-3:] == [
        ("COPY", "7", '"Rejected"'), ("STORE", "7", "+FLAGS", "(\\Seen \\Deleted)"), ("EXPUNGE",)
    ]  # fmt: skip
    assert session.ended


@pytest.mark.parametrize(
    ("folder", "sent"),
    [
        ("Junk Email", '"Junk Email"'),
        ('"Junk Email"', '"Junk Email"'),  # quoted by hand, as household.yaml had to before
        ('Bob\\"s', '"Bob\\\\\\"s"'),
    ],
)
def test_the_rejected_folder_is_one_argument_whatever_its_name_holds(
    folder: str, sent: str
) -> None:
    # What imaplib is HANDED: some of its versions quote a name themselves, and others do not.
    session, config = _Imap(), CONFIG.model_copy(update={"rejected_folder": folder})
    mailbox = ImapMailbox(config, MailCredentials("elm-inbox", PASSWORD), lambda _: session)  # type: ignore[arg-type,return-value]

    mailbox.file("7", rejected=True)

    assert ("COPY", "7", sent) in session.commands


def test_an_accepted_message_is_only_marked_seen() -> None:
    session = _Imap()

    _imap_mailbox(session).file("7", rejected=False)

    assert session.commands == [("SELECT", "INBOX"), ("STORE", "7", "+FLAGS", "(\\Seen)")]


def test_the_adapter_asks_the_size_of_one_poll_only_and_reads_no_size_as_too_large() -> None:
    crowded = " ".join(str(uid) for uid in range(1, MAX_PER_POLL + 11)).encode()
    session = _Imap({"SEARCH": ("OK", [crowded]), "SIZE": ("OK", [b"1 (UID 7)"])})

    unseen = _imap_mailbox(session).unseen()

    assert [mail.uid for mail in unseen] == [str(uid) for uid in range(1, MAX_PER_POLL + 1)]
    assert all(mail.size > MAX_MESSAGE_BYTES for mail in unseen), "the cap fails closed"
    assert len(session.commands) == 2 + MAX_PER_POLL  # SELECT, SEARCH, and one size each


def test_the_connection_is_verified_tls_with_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    dialled: list[tuple[str, int, ssl.SSLContext, float]] = []

    def dial(host: str, port: int, *, ssl_context: ssl.SSLContext, timeout: float) -> _Imap:
        dialled.append((host, port, ssl_context, timeout))
        return _Imap()

    monkeypatch.setattr(imaplib, "IMAP4_SSL", dial)

    ImapMailbox(CONFIG, MailCredentials("elm-inbox", PASSWORD)).unseen()

    ((host, port, context, timeout),) = dialled
    assert (host, port, timeout) == (CONFIG.host, 993, IMAP_TIMEOUT_S)
    assert context.verify_mode is ssl.CERT_REQUIRED and context.check_hostname is True


def test_a_failed_login_never_puts_the_password_into_an_error_or_a_repr() -> None:
    mailbox = _imap_mailbox(_Imap(login_fails=True))

    with pytest.raises(MailboxError) as caught:
        mailbox.unseen()
    mailbox.close()
    mailbox.close()  # closing twice, or a connection that is gone, is not an error

    error = caught.value
    # The library's error quotes the server (here: the password). It must not ride along.
    assert error.__context__ is None and error.__cause__ is None
    assert PASSWORD not in f"{error} {error!r}"
    assert PASSWORD not in repr(MailCredentials("elm-inbox", PASSWORD))
    assert error.cause == "error", "the class of `imaplib.IMAP4.error`, for the log line"


def test_what_imaplib_cannot_encode_is_a_mailbox_error_and_never_ends_the_ingest() -> None:
    # Configuration refuses both at load; the adapter must not rely on that.
    umlaut_folder = CONFIG.model_copy(update={"rejected_folder": "Abgewiesen-M\u00fcll"})
    filing = ImapMailbox(umlaut_folder, MailCredentials("elm-inbox", PASSWORD), lambda _: _Imap())  # type: ignore[arg-type,return-value]
    login = ImapMailbox(CONFIG, MailCredentials("elm-inbox", "zz-p\u00e4ss-zz"), lambda _: _Imap())  # type: ignore[arg-type,return-value]

    for refused in (lambda: filing.file("7", rejected=True), login.unseen):
        with pytest.raises(MailboxError) as caught:
            refused()
        assert caught.value.cause == "UnicodeEncodeError"
        assert caught.value.__context__ is None and caught.value.__cause__ is None


@pytest.mark.parametrize(
    ("answers", "cause"),
    [
        ({"COPY": ("NO", [b"no such folder"])}, "refused_COPY"),
        ({"BODY": ("NO", [(b"1 (UID 7 BODY[] {5}", b"hello")])}, "refused_FETCH"),
        ({"BODY": ("OK", [None])}, "refused_FETCH"),  # OK, and no message in the answer
    ],
)
def test_a_command_the_mailbox_refuses_names_the_command_and_files_nothing(
    answers: dict[str, tuple[str, list[object]]], cause: str
) -> None:
    session = _Imap(answers)
    mailbox = _imap_mailbox(session)

    with pytest.raises(MailboxError) as caught:
        mailbox.file("7", rejected=True) if "COPY" in answers else mailbox.fetch("7")

    assert caught.value.cause == cause
    assert not [command for command in session.commands if command[0] == "STORE"]
