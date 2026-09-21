"""Ports that keep per-client state: who the clients are, session taint, rate limits.

In-process state on one event loop, so every synchronous method is atomic.
"""

from __future__ import annotations

from typing import Protocol

from haso_house.domain.client_keys import KeyCheck
from haso_house.domain.clients import Client
from haso_house.domain.entry_points import RateBucket
from haso_house.domain.ids import ClientId
from haso_house.domain.turn import TaintCause, TurnClaims


class ClientDirectory(Protocol):
    """Who the clients are (`haso_house.keys.KeyRegistry`). Never exposes key material."""

    @property
    def serial(self) -> int:
        """The serial of the clients document in force."""
        ...

    def authenticate(self, presented_key: str) -> KeyCheck:
        """Check a presented key. Constant-time across ALL stored hashes; never raises.

        The result tells a valid key from an expired and an unknown one, so that the refusal can
        be attributed and counted correctly; only `KeyCheck.principal` may be served. A SUSPENDED
        client's key is VALID, with `client.suspended` set: the adapter turns it away with 403.
        """
        ...

    def get(self, client_id: ClientId) -> Client | None:
        """Return the client with this id as the CURRENT document has it, or None.

        Use cases call it again after a long wait (a witness long-poll), because a reload may
        have removed or suspended the client in the meantime.
        """
        ...

    def everyone(self) -> tuple[Client, ...]:
        """Return every client, in document order."""
        ...


class TaintLedger(Protocol):
    """The server's own view of which sessions are tainted (`haso_house.taint.SessionTaint`).

    Monotone per (client, session): once tainted, a session stays tainted until it has not been
    seen for the retention time. A fresh session, which a wake word starts, is clean; that is the
    cheap way back. Forgetting never CLEANS: a client whose tainted session had to be dropped
    early, because it keeps too many sessions, has every unknown session counted as tainted
    until the retention time has passed.
    """

    def observe(self, client_id: ClientId, claims: TurnClaims) -> bool:
        """Fold this turn's claims in and return whether the session counts as tainted.

        A claim can only RAISE: `tainted=True` or an unusable claim taints the session, while
        `tainted=False` never cleans one the server already considers tainted. A clean claim for
        a session the server holds as tainted is logged as `taint.claim.contradicted`.

        Asked by the ACTUATING use cases only. `node_hello`, `outbox_ack` and resource reads are
        made outside a turn and carry no claim by design; they never call this, so an absent
        claim there is neither logged nor counted.
        """
        ...

    def taint_sessions_of(self, client_id: ClientId, cause: TaintCause) -> None:
        """Taint every session of `client_id` the ledger currently knows.

        Used when the server itself hands the client untrusted text (a templated announcement)
        and cannot know which session will hear it.
        """
        ...


class RateLimiter(Protocol):
    """Token buckets per client (`haso_house.ratelimit`). Driven by the injected clock."""

    def try_acquire(self, client: Client, bucket: RateBucket) -> float:
        """Take one token from the client's bucket.

        Returns 0.0 when a token was taken. Otherwise nothing was taken and the result is the
        number of seconds until a token will be there: answer `rate_limited` and report it as
        `retry_after_s`.
        """
        ...

    def try_mint(self, client: Client) -> bool:
        """Take one challenge-mint token; False means answer `challenge_mint_limited`."""
        ...
