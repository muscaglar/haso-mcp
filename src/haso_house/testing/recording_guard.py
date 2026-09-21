"""Test doubles for admission and per-client state: call guard, rate limiter, taint ledger."""

from __future__ import annotations

from dataclasses import dataclass

from haso_house.domain.clients import Client
from haso_house.domain.context import CallContext
from haso_house.domain.entry_points import RateBucket
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.ids import ClientId, SessionId
from haso_house.domain.turn import TaintCause, TurnClaims


@dataclass(frozen=True, slots=True)
class Conclusion:
    """One `conclude` call, as the guard received it."""

    ctx: CallContext
    envelope: ToolEnvelope
    tainted: bool | None
    text: str | None


class RecordingCallGuard:
    """A `CallGuard` that admits everything unless told otherwise, and remembers every call.

    Attributes:
        refusal: When set, `admit` answers with it instead of None.
        charge_refusal: When set, `charge` answers with it instead of None.
        admitted: Every `admit`, with the `charge` flag it was given.
        charged: Every `charge`.
        concluded: Every `conclude`, in order. A use case is correct only when each of its paths
            ends here exactly once.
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
    ) -> ToolEnvelope:
        """Remember the conclusion and return the envelope unchanged."""
        del started
        self.concluded.append(Conclusion(ctx, envelope, tainted, text))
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
        if claims.session_id is None:
            return True
        key = (client_id, claims.session_id)
        self._seen.add(key)
        if claims.tainted:
            self.tainted.add(key)
        return key in self.tainted

    def taint_sessions_of(self, client_id: ClientId, cause: TaintCause) -> None:
        """Taint every session of the client seen so far."""
        self.swept.append((client_id, cause))
        self.tainted |= {key for key in self._seen if key[0] == client_id}
