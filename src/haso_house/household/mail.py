"""Mail ingest: one dedicated mailbox is polled, and accepted messages become untrusted notes.

The `Mailbox` port, its IMAPS adapter, the acceptance rules and the background service. The
service never sends mail, never follows a link and never acts on what a message says. To add
another mailbox kind, implement `Mailbox` in a copy of this file and register it in `_wired` in
src/haso_mcp/app/household.py.
"""

from __future__ import annotations

import asyncio
import email
import email.policy
import imaplib
import re
import ssl
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.parser import BytesHeaderParser
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Protocol, cast

from haso_house.domain import HasoError
from haso_house.household.config import MailConfig, MailCredentials
from haso_house.household.notes import AcceptedMail, NotesError, NotesStore
from haso_house.ports import Clock, LogEvent, MailVerdict, MetricName, SpanName, Telemetry

MAX_MESSAGE_BYTES = 256 * 1024
MAX_PARSED_HEADER_BYTES = 2048  # a real `From` or `Content-*` header is a tenth of this
MAX_PER_POLL = 50
MAX_BACKOFF_S = 3600.0
_MAX_DOUBLINGS = 12  # an hour is reached long before; an unbounded 2**n overflows a float
IMAP_TIMEOUT_S = 30.0
EARLIEST_SENT = datetime(1970, 1, 1, tzinfo=UTC)
MAX_SENT_AHEAD = timedelta(days=1)  # a sender's clock may run ahead of ours; its calendar may not

_COMMENT = re.compile(r"\([^()]*\)")
_SIZE = re.compile(rb"RFC822\.SIZE (\d+)")


class MailboxError(HasoError):
    """The mailbox could not be reached or refused a command.

    `cause` is what a log line may say: the library error's class name (`gaierror`, `error`), or
    `refused_<COMMAND>`. Never the server's words, which may quote an address or a password.
    """

    def __init__(self, cause: str) -> None:
        super().__init__(f"the mailbox failed ({cause})")
        self.cause = cause


@dataclass(frozen=True, slots=True)
class UnseenMail:
    """One unseen message: the mailbox's id for it, and its size before anything is fetched."""

    uid: str
    size: int


class Mailbox(Protocol):
    """One mailbox, read-only but for filing. Blocking; every method may raise `MailboxError`."""

    def unseen(self) -> Sequence[UnseenMail]:
        """Connect when needed and list the oldest unseen messages, `MAX_PER_POLL` at most."""
        ...

    def fetch(self, uid: str) -> bytes:
        """Return one whole message without marking it seen."""
        ...

    def file(self, uid: str, *, rejected: bool) -> None:
        """Mark a message handled; a rejected one is moved to the rejected folder."""
        ...

    def close(self) -> None:
        """End the connection, if any. Never raises."""
        ...


# ------------------------------------------------------------------------------------------------
# The acceptance rules: pure, and the only judge of what may become a note.
# ------------------------------------------------------------------------------------------------


def judge(raw: bytes, config: MailConfig, received: datetime) -> AcceptedMail | MailVerdict:
    """Accept a message only from a listed sender whose domain the RECEIVING provider vouches for.

    A bare From match is never enough: the topmost `Authentication-Results` header must carry the
    configured authserv-id and `dmarc=pass` for the From address's own domain. The standard
    library's parser may raise ANYTHING on a crafted message: the caller reads that as unreadable.
    """
    if len(raw) > MAX_MESSAGE_BYTES:  # whatever size the mailbox announced
        return MailVerdict.TOO_LARGE
    if _stalls_the_parser(raw):
        return MailVerdict.UNREADABLE
    # The headers alone at first: no body part is parsed for a sender who is not believed.
    head = BytesHeaderParser(policy=email.policy.default).parsebytes(raw)
    sender = _one_sender(head)
    if sender is None or sender[0] not in {allowed.lower() for allowed in config.allowed_senders}:
        return MailVerdict.SENDER_NOT_LISTED
    # As WRITTEN, never decoded: the parser would decode an RFC 2047 encoded-word the provider
    # copied from the envelope address, and that can decode to `;dmarc=pass header.from=...;`.
    results = [str(v) for k, v in head.raw_items() if k.lower() == "authentication-results"]
    if not _vouches((results or [""])[0], config.authserv_id, sender[1]):
        return MailVerdict.NOT_AUTHENTICATED
    message = email.message_from_bytes(raw, policy=email.policy.default)
    body = _plain_text(message)
    if not body.strip():
        return MailVerdict.UNREADABLE
    sent = sent_at(_written_date(message), received)
    return AcceptedMail(sender[0], sent, str(message["Subject"] or ""), body)


def _one_sender(head: EmailMessage) -> tuple[str, str] | None:
    """The address in lower case, and its domain; None unless ONE From header holds ONE address."""
    if [name.lower() for name in head].count("from") != 1:  # counted before any is parsed
        return None
    addresses = head["From"].addresses
    if len(addresses) != 1:
        return None
    return f"{addresses[0].username}@{addresses[0].domain}".lower(), addresses[0].domain


def _stalls_the_parser(raw: bytes) -> bool:
    """Whether a header the standard library would PARSE is long enough to stall it.

    Its address and parameter parsers take quadratic time, in a body part's headers as well, and
    anyone can send this mailbox a message. A header nobody parses may be of any length.
    """
    size, parsed = 0, False
    for line in raw.splitlines():
        if line[:1] in (b" ", b"\t"):  # a folded header goes on
            size += len(line)
        else:
            name, colon, _ = line.partition(b":")
            parsed = bool(colon) and (name.lower() == b"from" or name.lower()[:8] == b"content-")
            size = len(line)
        if parsed and size > MAX_PARSED_HEADER_BYTES:
            return True
    return False


def _vouches(header: str, authserv_id: str, sender_domain: str) -> bool:
    """Whether ONE header, AS WRITTEN, says: I am `authserv_id`, DMARC passed for `sender_domain`.

    A header holding a quoted string is refused unread: a sender can put `; dmarc=pass ...` inside
    a quoted envelope address, which a provider would copy here.
    """
    clauses = [clause.lower().split() for clause in _COMMENT.sub(" ", header).split(";")]
    if '"' in header or not clauses[0] or clauses[0][0] != authserv_id.lower():
        return False
    dmarc = next(
        (c for c in clauses[1:] if c and c[0].startswith("dmarc=")), None
    )  # the first only
    aligned = f"header.from={sender_domain}".lower()
    return dmarc is not None and dmarc[0] == "dmarc=pass" and aligned in dmarc


def sent_at(written: object, received: datetime) -> datetime:
    """The date a message is stored under: its own when that is usable, else the time of ingest.

    `written` is whatever the parser made of the `Date` header, which a sender writes freely. It
    counts only as a `datetime` with a zone, from 1970 to a day after the ingest: the note's file
    name and the newest-first order of stored mail are built from it.
    """
    if not isinstance(written, datetime) or written.utcoffset() is None:
        return received
    return written if EARLIEST_SENT <= written <= received + MAX_SENT_AHEAD else received


def _written_date(message: EmailMessage) -> object:
    """What the standard library makes of the `Date` header; None when it makes nothing of it."""
    try:
        return parsedate_to_datetime(str(message["Date"]))
    except Exception:
        # Which dates make the standard library raise, and what, differs from one interpreter
        # release to the next. A believed sender's message is not lost over its date, and what
        # becomes of it must not depend on the interpreter: it is dated by its arrival.
        return None


class _TextOnly(HTMLParser):
    """Keeps the text of an HTML body. Nothing is rendered and nothing remote is fetched."""

    def __init__(self) -> None:
        super().__init__()
        self.kept: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._skipping += tag in {"script", "style"}

    def handle_endtag(self, tag: str) -> None:
        self._skipping -= tag in {"script", "style"} and self._skipping > 0

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self.kept.append(data)


def _plain_text(message: EmailMessage) -> str:
    """The text/plain body; tags stripped from an HTML-only one; attachments never looked at.

    A blank text/plain beside a full HTML one, as some mail programs send, counts as HTML only.
    """
    plain = message.get_body(preferencelist=("plain",))
    if plain is not None and (written := str(plain.get_content())).strip():
        return written
    html = message.get_body(preferencelist=("html",))
    if html is None:
        return ""
    stripper = _TextOnly()
    stripper.feed(str(html.get_content()))
    return " ".join(" ".join(stripper.kept).split())


# ------------------------------------------------------------------------------------------------
# The background service.
# ------------------------------------------------------------------------------------------------


def retry_delay(poll_s: float, failures: int) -> float:
    """The wait after `failures` failed polls in a row: doubling, one hour at most."""
    return min(poll_s * 2 ** min(failures, _MAX_DOUBLINGS), MAX_BACKOFF_S)


class MailIngest:
    """Polls the mailbox, files every unseen message, and stores the accepted ones as notes."""

    def __init__(
        self,
        mailbox: Mailbox,
        notes: NotesStore,
        config: MailConfig,
        clock: Clock,
        telemetry: Telemetry,
    ) -> None:
        self._mailbox = mailbox
        self._notes = notes
        self._config = config
        self._clock = clock
        self._telemetry = telemetry

    async def run(self) -> None:
        """Poll until cancelled. A failed poll is reported and retried with a doubling delay."""
        failures = 0
        while True:
            try:
                await self.poll()
                failures = 0
            except (MailboxError, NotesError) as error:
                failures += 1
                delay = retry_delay(self._config.poll_s, failures)
                cause = error.cause if isinstance(error, MailboxError) else type(error).__name__
                self._telemetry.event(
                    LogEvent.HOUSEHOLD_MAIL_POLL_FAILED, error_type=cause, retry_in_s=delay
                )
                self._telemetry.count(MetricName.HOUSEHOLD_MAIL_POLL_FAILURES)
            else:
                delay = self._config.poll_s
            await self._clock.sleep(delay)

    async def poll(self) -> tuple[MailVerdict, ...]:
        """One poll, in a worker thread; what it decided is reported from the event loop."""
        verdicts: list[MailVerdict] = []
        with self._telemetry.span(SpanName.HOUSEHOLD_MAIL_POLL) as span:
            try:
                await asyncio.to_thread(self._sweep, self._clock.now(), verdicts)
            finally:  # a poll that fails midway still reports what it stored and filed before
                for verdict in verdicts:
                    self._telemetry.count(MetricName.HOUSEHOLD_MAIL, verdict=verdict)
                    if verdict is MailVerdict.ACCEPTED:
                        self._telemetry.event(LogEvent.HOUSEHOLD_MAIL_INGESTED)
                    else:
                        self._telemetry.event(LogEvent.HOUSEHOLD_MAIL_REJECTED, reason=verdict)
                kept = sum(verdict is MailVerdict.ACCEPTED for verdict in verdicts)
                span.set(candidates=len(verdicts), kept=kept)
        return tuple(verdicts)

    def _sweep(self, now: datetime, verdicts: list[MailVerdict]) -> None:
        """Judge, store and file each unseen message, adding its verdict once it is filed."""
        try:
            for item in self._mailbox.unseen():
                verdict = MailVerdict.TOO_LARGE
                if item.size <= MAX_MESSAGE_BYTES:
                    verdict = self._keep(self._mailbox.fetch(item.uid), now)
                self._mailbox.file(item.uid, rejected=verdict is not MailVerdict.ACCEPTED)
                verdicts.append(verdict)
        finally:
            self._mailbox.close()

    def _keep(self, raw: bytes, now: datetime) -> MailVerdict:
        """Judge one message and store it when accepted, BEFORE it is marked seen."""
        try:
            judged = judge(raw, self._config, now)
            if isinstance(judged, MailVerdict):
                return judged
            self._notes.add_mail(judged)
        except NotesError:
            raise  # the store's trouble, not the message's: it stays unseen for the next poll
        except Exception:
            # Anyone can send this mailbox a message, so a message must never be able to stop the
            # server: whatever it made the parser or the store raise, it is rejected and moved.
            return MailVerdict.UNREADABLE
        return MailVerdict.ACCEPTED


# ------------------------------------------------------------------------------------------------
# The IMAPS adapter.
# ------------------------------------------------------------------------------------------------


class ImapMailbox:
    """`Mailbox` over IMAPS with the standard library. TLS verification cannot be switched off."""

    def __init__(
        self,
        config: MailConfig,
        credentials: MailCredentials,
        connect: Callable[[MailConfig], imaplib.IMAP4] | None = None,
    ) -> None:
        self._config = config
        self._credentials = credentials
        self._connect = connect or _connect_verified
        self._session: imaplib.IMAP4 | None = None

    def unseen(self) -> Sequence[UnseenMail]:
        """Log in, open the inbox and list the oldest `MAX_PER_POLL` unseen, with each size."""
        found: list[UnseenMail] = []
        for uid in self._ask("SEARCH", "UNSEEN").split()[:MAX_PER_POLL]:
            sized = _SIZE.search(self._ask("FETCH", uid.decode(), "(RFC822.SIZE)"))
            # An answer without a size is read as too large: the cap fails closed.
            size = int(sized.group(1)) if sized else MAX_MESSAGE_BYTES + 1
            found.append(UnseenMail(uid.decode(), size))
        return found

    def fetch(self, uid: str) -> bytes:
        """Fetch with PEEK, so that a crash before filing leaves the message unseen."""
        status, parts = self._guarded(lambda session: session.uid("FETCH", uid, "(BODY.PEEK[])"))
        for part in cast("list[object]", parts or []) if status == "OK" else []:
            if isinstance(part, tuple) and isinstance(part[-1], bytes):
                return part[-1]
        raise MailboxError("refused_FETCH")  # no body: the message stays unseen and is retried

    def file(self, uid: str, *, rejected: bool) -> None:
        """Mark seen; a rejected message is copied to the rejected folder and removed."""
        if rejected:
            self._ask("COPY", uid, _quoted(self._config.rejected_folder))
        self._ask("STORE", uid, "+FLAGS", "(\\Seen \\Deleted)" if rejected else "(\\Seen)")
        if rejected:
            self._guarded(lambda session: session.expunge())

    def close(self) -> None:
        """Log out; a connection that is already gone is not an error."""
        session, self._session = self._session, None
        if session is not None:
            try:
                session.logout()
            except (OSError, imaplib.IMAP4.error):
                session.shutdown()

    def _ask(self, command: str, *arguments: str) -> bytes:
        """Run one UID command and return the first line of its answer."""
        status, data = self._guarded(lambda session: session.uid(command, *arguments))
        if status != "OK":
            raise MailboxError(f"refused_{command}")
        return next((part for part in data or () if isinstance(part, bytes)), b"")

    def _guarded[ReplyT](self, work: Callable[[imaplib.IMAP4], ReplyT]) -> ReplyT:
        """Run one command, connected. An error keeps its class and loses its text."""
        try:
            if self._session is None:  # kept at once, so that `close` ends a failed log-in too
                self._session = self._connect(self._config)
                self._session.login(self._credentials.username, self._credentials.password)
                self._session.select("INBOX")
            return work(self._session)
        # ValueError: imaplib encodes every argument as ASCII (`UnicodeEncodeError`), and an IDNA
        # host fails the same way. Left to rise, it would end the ingest and with it the server.
        except (OSError, imaplib.IMAP4.error, ValueError) as error:
            failure = MailboxError(type(error).__name__)
        raise failure  # out here: the library's error may quote the server, so it is not chained


def _quoted(folder: str) -> str:
    """A mailbox name as ONE argument: some versions of imaplib send "Junk Email" as two words.

    A name household.yaml already quotes, which was the way round that, is left as it is.
    """
    if len(folder) > 1 and folder.startswith('"') and folder.endswith('"'):
        return folder
    escaped = folder.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _connect_verified(config: MailConfig) -> imaplib.IMAP4:
    context = ssl.create_default_context()  # certificate and host name are always verified
    return imaplib.IMAP4_SSL(config.host, config.port, ssl_context=context, timeout=IMAP_TIMEOUT_S)
