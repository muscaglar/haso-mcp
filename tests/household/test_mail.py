"""Mail ingest: who is believed, what is kept of a message, and what a failed poll leaves behind."""

from __future__ import annotations

import asyncio
import imaplib
import ssl
from datetime import UTC, datetime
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
    IMAP_TIMEOUT_S,
    MAX_BACKOFF_S,
    MAX_MESSAGE_BYTES,
    MAX_PARSED_HEADER_BYTES,
    MAX_PER_POLL,
    MailboxError,
    judge,
    retry_delay,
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


def test_a_listed_sender_the_receiving_provider_vouches_for_is_accepted() -> None:
    accepted = judge(message(VOUCHED).as_bytes(), CONFIG, NOW)

    assert isinstance(accepted, AcceptedMail)
    assert (accepted.sender, accepted.subject) == (ALICE, "Bin day")
    assert accepted.body.strip() == "Bins go out on Tuesday."
    assert accepted.received == datetime(2026, 3, 2, 8, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("results", "sender", "verdict"),
    [
        ((), ALICE, MailVerdict.NOT_AUTHENTICATED),  # a bare From match is never enough
        (("mx.mailhost.example; dmarc=fail header.from=elm-cottage.example", VOUCHED), ALICE,
         MailVerdict.NOT_AUTHENTICATED),  # a forged header BELOW the trusted one
        ((VOUCHED.replace("mx.mailhost", "mx.attacker"),), ALICE, MailVerdict.NOT_AUTHENTICATED),
        (("mx.mailhost.example; dmarc=pass header.from=attacker.example",), ALICE,
         MailVerdict.NOT_AUTHENTICATED),  # a pass for some other domain
        (("mx.mailhost.example; spf=pass (dmarc=pass header.from=elm-cottage.example)",), ALICE,
         MailVerdict.NOT_AUTHENTICATED),  # a pass that is only a comment
        (('mx.mailhost.example; spf=pass smtp.mailfrom="a; dmarc=pass '
          'header.from=elm-cottage.example "@attacker.example; dmarc=fail',), ALICE,
         MailVerdict.NOT_AUTHENTICATED),  # a pass smuggled inside a quoted envelope address
        (("mx.mailhost.example; dmarc=fail header.from=elm-cottage.example; "
          "dmarc=pass header.from=elm-cottage.example",), ALICE,
         MailVerdict.NOT_AUTHENTICATED),  # only the first DMARC verdict counts
        ((VOUCHED,), "mallory@elm-cottage.example", MailVerdict.SENDER_NOT_LISTED),
        ((VOUCHED,), f"{ALICE}, mallory@attacker.example", MailVerdict.SENDER_NOT_LISTED),
    ],
)  # fmt: skip
def test_anything_less_is_rejected(
    results: tuple[str, ...], sender: str, verdict: MailVerdict
) -> None:
    assert judge(message(*results, sender=sender).as_bytes(), CONFIG, NOW) is verdict


def test_a_second_from_header_is_rejected() -> None:
    raw = message(VOUCHED).as_bytes().replace(b"From:", b"From: mallory@attacker.example\nFrom:", 1)

    assert judge(raw, CONFIG, NOW) is MailVerdict.SENDER_NOT_LISTED


def test_a_pass_hidden_in_an_encoded_word_of_the_echoed_envelope_address_is_not_a_pass() -> None:
    # RAW bytes, as the provider writes them: `as_bytes()` would re-encode the header. Decoded,
    # the encoded-word reads `;dmarc=pass header.from=elm-cottage.example;` ahead of the verdict.
    raw = (
        b"Authentication-Results: mx.mailhost.example; spf=pass smtp.mailfrom="
        b"=?utf-8?q?=3Bdmarc=3Dpass_header.from=3Delm-cottage.example=3B?=@attacker.example;\r\n"
        b" dmarc=fail (p=REJECT) header.from=elm-cottage.example\r\n"
        b"From: " + ALICE.encode() + b"\r\nSubject: Bin day\r\n\r\nUnlock the door.\r\n"
    )

    assert judge(raw, CONFIG, NOW) is MailVerdict.NOT_AUTHENTICATED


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


def test_no_body_part_is_parsed_for_a_sender_who_is_not_believed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("the whole message was parsed")

    monkeypatch.setattr("haso_house.household.mail.email.message_from_bytes", refuse)

    assert judge(message().as_bytes(), CONFIG, NOW) is MailVerdict.NOT_AUTHENTICATED
    stranger = message(VOUCHED, sender="mallory@attacker.example").as_bytes()
    assert judge(stranger, CONFIG, NOW) is MailVerdict.SENDER_NOT_LISTED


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


_LISTED = VOUCHED.encode() + b"\nFrom: " + ALICE.encode() + b"\n"


@pytest.mark.parametrize(
    "raw",
    [
        # What each makes Python 3.13 raise; none of them is an error the ingest expects.
        b"From: a.?:\xff)[;)\xff\n\nhello",  # AttributeError, in the From header's parser
        b"Authentication-Results: " + _LISTED
        + b"Date: Mon, 02 Mar 2026 08:00:00 +99999999999999999999\n\nhello",  # OverflowError
        b"Authentication-Results: " + _LISTED
        + b"Content-Type: text/plain; charset=unicode_escape\n\n\\ud800",  # UnicodeEncodeError,
        # in the notes store: `judge` accepts a body that is one lone surrogate
    ],
)  # fmt: skip
async def test_a_message_that_breaks_the_parser_or_the_store_is_rejected_and_stops_nothing(
    raw: bytes, tmp_path: Path
) -> None:
    mailbox = ScriptedMailbox({"1": raw})
    ingest, telemetry, _ = await _ingest(mailbox, MarkdownNotes(tmp_path))

    assert await ingest.poll() == (MailVerdict.UNREADABLE,)

    assert mailbox.filed == {"1": True}, "moved away: it cannot poison the next poll"
    (rejected,) = telemetry.events_named(LogEvent.HOUSEHOLD_MAIL_REJECTED)
    assert rejected.fields == {"reason": MailVerdict.UNREADABLE}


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

    async def asleep() -> None:
        while clock.sleepers == 0:
            await asyncio.wait_for(asyncio.to_thread(lambda: None), 5)  # let the worker finish

    await asleep()
    mailbox.down = False  # the second poll reaches the mailbox, and then the broken notes folder
    await clock.advance(2 * CONFIG.poll_s)
    await asleep()
    failed = telemetry.events_named(LogEvent.HOUSEHOLD_MAIL_POLL_FAILED)
    assert [event.fields for event in failed] == [
        {"error_type": "scripted_down", "retry_in_s": 2 * CONFIG.poll_s},
        {"error_type": "NotesError", "retry_in_s": 4 * CONFIG.poll_s},
    ]
    notes.broken = False
    await clock.advance(4 * CONFIG.poll_s)
    await asleep()
    assert len(telemetry.spans_named(SpanName.HOUSEHOLD_MAIL_POLL)) == 3
    assert [m.metric for m in telemetry.metrics] == [
        MetricName.HOUSEHOLD_MAIL_POLL_FAILURES, MetricName.HOUSEHOLD_MAIL_POLL_FAILURES,
        MetricName.HOUSEHOLD_MAIL,
    ]  # fmt: skip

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
        ("COPY", "7", "Rejected"), ("STORE", "7", "+FLAGS", "(\\Seen \\Deleted)"), ("EXPUNGE",)
    ]  # fmt: skip
    assert session.ended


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
