"""Doubles for per-client state and admission.

A client directory over a document held in memory, a recording call guard, a limiter a test can
empty, and a taint ledger that keeps the monotone rule.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass

from haso_house.domain import (
    CallContext,
    Client,
    ClientId,
    ClientsDocument,
    KeyCheck,
    KeyHash,
    KeyStatus,
    RateBucket,
    SessionId,
    TaintCause,
    ToolEnvelope,
    TurnClaims,
    key_hash,
)
from haso_house.ports import Clock


class StaticClientDirectory:
    """The test double for `ClientDirectory`: no file, no reload, the same `KeyCheck` outcomes.

    VALID also for a suspended client, EXPIRED with its owner, UNKNOWN otherwise.
    """

    def __init__(self, document: ClientsDocument, clock: Clock) -> None:
        self._document = document
        self._clock = clock

    @property
    def serial(self) -> int:
        """The serial of the document in force."""
        return self._document.serial

    def authenticate(self, presented_key: str) -> KeyCheck:
        """Check a key against every stored hash."""
        presented = key_hash(presented_key)
        now = self._clock.now()
        result = KeyCheck(KeyStatus.UNKNOWN)
        for entry in self._document.entries:
            for credential in entry.keys:
                if hmac.compare_digest(presented, credential.sha256):
                    live = credential.is_valid_at(now)
                    result = KeyCheck(KeyStatus.VALID if live else KeyStatus.EXPIRED, entry.client)
        return result

    def get(self, client_id: ClientId) -> Client | None:
        """Return the client with this id, or None."""
        found = (e.client for e in self._document.entries if e.client.client_id == client_id)
        return next(found, None)

    def still_opens(self, client_id: ClientId, key: KeyHash) -> bool:
        """Whether this client still has the key with this hash, and it has not expired."""
        now = self._clock.now()
        return any(
            credential.sha256 == key and credential.is_valid_at(now)
            for entry in self._document.entries
            if entry.client.client_id == client_id
            for credential in entry.keys
        )

    def everyone(self) -> tuple[Client, ...]:
        """Return every client, in document order."""
        return tuple(entry.client for entry in self._document.entries)

    def replace(self, document: ClientsDocument) -> None:
        """Swap the document, as a reload after an edit of clients.yaml would."""
        self._document = document


@dataclass(frozen=True, slots=True)
class Conclusion:
    """One `conclude` call, as the guard received it."""

    ctx: CallContext
    envelope: ToolEnvelope
    started: float
    tainted: bool | None
    text: str | None
    dry_run: bool = False


class RecordingCallGuard:
    """A `CallGuard` that admits everything unless told otherwise, and remembers every call.

    Attributes:
        refusal: When set, `admit` answers with it instead of None.
        charge_refusal: When set, `charge` answers with it instead of None.
        admitted: Every `admit`, with the `charge` flag it was given.
        charged: Every `charge`.
        concluded: Every `conclude`, in order; each path of a use case must end here exactly once.
    """

    def __init__(self) -> None:
        self.refusal: ToolEnvelope | None = None
        self.charge_refusal: ToolEnvelope | None = None
        self.admitted: list[tuple[CallContext, bool]] = []
        self.charged: list[CallContext] = []
        self.concluded: list[Conclusion] = []

    def admit(self, ctx: CallContext, *, charge: bool = True) -> ToolEnvelope | None:
        """Remember the call and answer with the scripted refusal, if any."""
        self.admitted.append((ctx, charge))
        return self.refusal

    def charge(self, ctx: CallContext) -> ToolEnvelope | None:
        """Remember the late charge and answer with the scripted refusal, if any."""
        self.charged.append(ctx)
        return self.charge_refusal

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
        """Remember the conclusion and return the envelope unchanged."""
        self.concluded.append(Conclusion(ctx, envelope, started, tainted, text, dry_run))
        return envelope


class OpenLimiter:
    """A `RateLimiter` that always has a token, until a test empties a bucket.

    Attributes:
        empty: Buckets that refuse; `try_acquire` then answers `retry_after_s`.
        retry_after_s: What an empty bucket answers.
        mints_left: How many challenge mints are still allowed; None means no cap.
        acquired: Every (client id, bucket) that was asked for, in order.
    """

    def __init__(self) -> None:
        self.empty: set[RateBucket] = set()
        self.retry_after_s = 2.0
        self.mints_left: int | None = None
        self.acquired: list[tuple[ClientId, RateBucket]] = []

    def try_acquire(self, client: Client, bucket: RateBucket) -> float:
        """Answer 0.0 (a token was taken) unless the bucket was emptied by the test."""
        self.acquired.append((client.client_id, bucket))
        return self.retry_after_s if bucket in self.empty else 0.0

    def try_mint(self, client: Client) -> bool:
        """Allow a mint while `mints_left` permits."""
        del client
        if self.mints_left is None:
            return True
        if self.mints_left <= 0:
            return False
        self.mints_left -= 1
        return True

    def refund_mint(self, client: Client) -> None:
        """Give one mint back, as the real limiter does when a challenge is confirmed."""
        del client
        if self.mints_left is not None:
            self.mints_left += 1


class RecordingTaintLedger:
    """A `TaintLedger` with the port's monotone rule and nothing else (no expiry, no bound).

    Attributes:
        tainted: The (client, session) pairs it considers tainted.
        swept: Every `taint_sessions_of` call, in order.
    """

    def __init__(self) -> None:
        self.tainted: set[tuple[ClientId, SessionId]] = set()
        self.swept: list[tuple[ClientId, TaintCause]] = []
        self._seen: set[tuple[ClientId, SessionId]] = set()

    def observe(self, client_id: ClientId, claims: TurnClaims) -> bool:
        """Fold the claims in; a claim can only raise, and an unusable claim counts as tainted."""
        if claims.session_id is None or not claims.well_formed:
            return True
        key = (client_id, claims.session_id)
        self._seen.add(key)
        if claims.tainted:
            self.tainted.add(key)
        return key in self.tainted

    def peek(self, client_id: ClientId, claims: TurnClaims) -> bool:
        """What `observe` would answer; nothing is folded in and nothing counts as seen."""
        unusable = claims.session_id is None or not claims.well_formed
        return unusable or claims.tainted or (client_id, claims.session_id) in self.tainted

    def taint_sessions_of(self, client_id: ClientId, cause: TaintCause) -> None:
        """Taint every session of the client seen so far."""
        self.swept.append((client_id, cause))
        self.tainted |= {key for key in self._seen if key[0] == client_id}

    def taint_session(self, client_id: ClientId, session_id: SessionId, cause: TaintCause) -> None:
        """Taint one session."""
        self.tainted.add((client_id, session_id))
