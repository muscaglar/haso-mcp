"""Per-client state and admission.

The client directory, the session taint ledger, the rate limiter, and the call guard that admits
and concludes every call.
"""

from __future__ import annotations

from typing import Protocol

from haso_house.domain import (
    CallContext,
    Client,
    ClientId,
    KeyCheck,
    KeyHash,
    RateBucket,
    SessionId,
    TaintCause,
    ToolEnvelope,
    TurnClaims,
)


class ClientDirectory(Protocol):
    """Who the clients are (`haso_house.keys.KeyRegistry`). Never exposes key material."""

    @property
    def serial(self) -> int:
        """The serial of the clients document in force."""
        ...

    def authenticate(self, presented_key: str) -> KeyCheck:
        """Check a presented key, in constant time across ALL stored hashes. Never raises.

        A suspended client's key checks as valid, with `client.suspended` set.
        """
        ...

    def get(self, client_id: ClientId) -> Client | None:
        """Return the client with this id as the CURRENT document has it, or None."""
        ...

    def still_opens(self, client_id: ClientId, key: KeyHash) -> bool:
        """Whether the key with this stored hash is this client's NOW: listed, and not expired.

        For a call that waited: `get` alone cannot tell, since a `Client` does not hold its keys.
        """
        ...

    def everyone(self) -> tuple[Client, ...]:
        """Return every client, in document order."""
        ...


class TaintLedger(Protocol):
    """The server's own view of which sessions are tainted (`haso_house.taint.SessionTaint`).

    Monotone per (client, session): a session stays tainted until the retention time has passed.
    """

    def observe(self, client_id: ClientId, claims: TurnClaims) -> bool:
        """Fold this turn's claims in and return whether the session counts as tainted.

        A claim can only raise taint. Only the actuating use cases ask: a call made outside a turn
        carries no claim.
        """
        ...

    def peek(self, client_id: ClientId, claims: TurnClaims) -> bool:
        """What `observe` would answer, leaving the ledger untouched: all a dry run may do."""
        ...

    def taint_sessions_of(self, client_id: ClientId, cause: TaintCause) -> None:
        """Taint every known session of `client_id`, after the server handed it untrusted text."""
        ...

    def taint_session(self, client_id: ClientId, session_id: SessionId, cause: TaintCause) -> None:
        """Taint ONE session, known or not, after the server answered it with untrusted text."""
        ...


class RateLimiter(Protocol):
    """Token buckets per client (`haso_house.ratelimit`). Driven by the injected clock."""

    def try_acquire(self, client: Client, bucket: RateBucket) -> float:
        """Take one token from the client's bucket.

        Returns 0.0 when a token was taken, else the seconds until one is there (none was taken).
        """
        ...

    def try_mint(self, client: Client) -> bool:
        """Take one challenge-mint token; False means answer `challenge_mint_limited`.

        The cap counts challenges nobody confirmed: `refund_mint` gives a confirmed one's back.
        """
        ...

    def refund_mint(self, client: Client) -> None:
        """Give the newest mint back: its challenge was confirmed, so it does not count."""
        ...


class CallGuard(Protocol):
    """Admits a call before a use case does any work, and accounts for it once it has an answer.

    Every use case begins with `admit` and ends with `conclude`, on every path, refusals included.
    """

    def admit(self, ctx: CallContext, *, charge: bool = True) -> ToolEnvelope | None:
        """Return None to proceed, or the refusal: suspension, then kind and scope, then rate limit.

        Pass `charge=False` ONLY for a call that carries a challenge id, and call `charge` the
        moment the challenge ledger refuses that id.
        """
        ...

    def charge(self, ctx: CallContext) -> ToolEnvelope | None:
        """Take the token `admit(charge=False)` let the call off. Returns like `admit`."""
        ...

    async def conclude(
        self,
        ctx: CallContext,
        envelope: ToolEnvelope,
        started: float,
        *,
        tainted: bool | None = None,
        text: str | None = None,
        dry_run: bool = False,
    ) -> ToolEnvelope:
        """Audit and measure a finished call, and return `envelope` unchanged. Never raises.

        `started` is the `Clock.monotonic()` reading from when the use case began, `tainted` the
        taint ledger's answer for this turn, `text` what the person said (stored, never logged),
        `dry_run` whether the call was one: the record and the log line then say so.
        """
        ...
