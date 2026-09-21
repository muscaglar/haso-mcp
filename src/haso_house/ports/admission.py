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
    RateBucket,
    TaintCause,
    ToolEnvelope,
    TurnClaims,
)

# ------------------------------------------------------------------------------------------------
# Ports that keep per-client state: who the clients are, session taint, rate limits.
# ------------------------------------------------------------------------------------------------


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


# ------------------------------------------------------------------------------------------------
# The call guard port: the one place where a call is admitted and where it is accounted for.
#
# Every use case begins with `admit` and ends with `conclude`, on EVERY path: a refusal from
# `admit` is concluded too, and then nothing else happens. Keeping both behind one port means the
# kind, scope and suspension checks, the rate limit, the call's audit record and its metrics exist
# exactly once (`haso_house.usecases.admission`), instead of once per use case.
# ------------------------------------------------------------------------------------------------


class CallGuard(Protocol):
    """Admission before a use case does any work, and accounting once it has an answer."""

    def admit(self, ctx: CallContext, *, charge: bool = True) -> ToolEnvelope | None:
        """Return None to proceed, or the refusal to answer with.

        Checked in this order, against `ENTRY_POINTS[ctx.tool]`: the client is not suspended
        (`client_suspended`); its kind is one the entry point's mount serves and its key opens
        the scope (`scope_missing`); and, when `charge` is True, its rate bucket has a token
        (`rate_limited`, with `detail.retry_after_s`). An adapter has normally checked all of
        this already; this check is the one that counts.

        Pass `charge=False` ONLY for a call that carries a challenge id, and then call `charge`
        the moment the challenge ledger refuses that id: a retry is free only while it really is
        the retry of a pending challenge.
        """
        ...

    def charge(self, ctx: CallContext) -> ToolEnvelope | None:
        """Take the token `admit(charge=False)` let the call off. Returns like `admit`.

        Called when a supposed retry turned out not to be one (unknown, expired, mismatched or
        exhausted challenge), so that replaying a stale confirmation state is never a way around
        the rate limit. None means the token was taken and the caller answers with the challenge
        error; an envelope means the bucket is empty and IT is the answer.
        """
        ...

    async def conclude(
        self,
        ctx: CallContext,
        envelope: ToolEnvelope,
        started: float,
        *,
        tainted: bool | None = None,
        text: str | None = None,
    ) -> ToolEnvelope:
        """Account for a finished call and return `envelope` unchanged.

        Writes the TOOL_CALL audit record, the `tool.call.finished` log line and the call metrics.
        `started` is the `Clock.monotonic()` reading taken when the use case began. `tainted` is
        what the taint ledger answered for this turn (the SERVER's view), when the use case asked
        it. `text` is what the person said, when the tool carries it; it is stored under the
        retention rule of `audit_text` and is never logged.

        A resource read has no envelope of its own: it is concluded with `ToolEnvelope.ok()`, or
        with the refusal its `ResourceRefusedError` carries. That envelope is accounting only and
        is never sent.

        Two things keep the audit log from being flooded. An entry point whose spec says
        `audited=False` (the 30-second polls) writes no record for an `ok` answer. And repeated
        `rate_limited` refusals of one client and bucket are coalesced into one record a minute,
        carrying `count`. Metrics always count every call.

        Never raises: a failed audit write here is logged at `error` and counted, and the answer
        stands.
        """
        ...
