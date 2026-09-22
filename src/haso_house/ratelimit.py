"""Per-client rate limits: token buckets, and the cap on confirmation challenges left unconfirmed.

Call buckets start full and refill continuously; the mint cap is an exact sliding window. The
figures come from the `Client` handed in, so a reloaded clients.yaml counts from the next call.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

from haso_house.domain import Client, ClientId, ClientLimits, RateBucket
from haso_house.ports import Clock, LogEvent, MetricName, Telemetry

CALL_WINDOW_S = 60.0
"""The time in which a call bucket refills completely: its figure is "per minute"."""

MINT_WINDOW_S = 600.0
"""The length of the sliding window the challenge-mint cap is counted in: "per ten minutes"."""

_ALMOST_ONE = 1.0 - 1e-9
"""A whole token, less float rounding: waiting exactly the reported time must find a token."""

_MILLISECOND = 1000.0


@dataclass(slots=True)
class _Bucket:
    """The state of one token bucket: the tokens held at the monotonic time `updated`."""

    tokens: float
    updated: float


class TokenBucketLimiter:
    """The rate limiter: one bucket per client and `RateBucket`, plus one mint window per client.

    In-process state on one event loop; every method is synchronous and therefore atomic.
    """

    def __init__(self, clock: Clock, telemetry: Telemetry) -> None:
        """Create a limiter whose buckets are all full."""
        self._clock = clock
        self._telemetry = telemetry
        self._calls: dict[tuple[ClientId, RateBucket], _Bucket] = {}
        self._mints: dict[ClientId, deque[float]] = {}

    def try_acquire(self, client: Client, bucket: RateBucket) -> float:
        """Take one token from the client's bucket.

        Returns 0.0 when a token was taken; otherwise none was, and the seconds until one is there.
        """
        now = self._clock.monotonic()
        capacity = _per_minute(client.limits, bucket)
        state = self._calls.setdefault((client.client_id, bucket), _full(capacity, now))
        wait = _take(state, capacity, now)
        if wait > 0.0:
            self._telemetry.event(LogEvent.RATELIMIT_LIMITED, bucket=bucket)
            self._telemetry.count(MetricName.RATE_LIMITED, bucket=bucket, client_kind=client.kind)
        return wait

    def try_mint(self, client: Client) -> bool:
        """Note one challenge mint; False means answer `challenge_mint_limited`.

        A refused mint is not noted, and is not reported here: the caller answers and counts it.
        """
        now = self._clock.monotonic()
        minted = self._mints.setdefault(client.client_id, deque())
        while minted and now - minted[0] >= MINT_WINDOW_S:
            minted.popleft()
        if len(minted) >= client.limits.challenge_mints_per_10_min:
            return False
        minted.append(now)
        return True

    def refund_mint(self, client: Client) -> None:
        """Give the newest mint back: its challenge was confirmed, so it does not count.

        The cap is on questions nobody said yes to. One challenge is pending per client, so the
        one that was confirmed is that client's newest mint.
        """
        minted = self._mints.get(client.client_id)
        if minted:
            minted.pop()


def _full(capacity: int, now: float) -> _Bucket:
    """Return a bucket that holds all the tokens it can: how every bucket starts."""
    return _Bucket(tokens=max(0.0, float(capacity)), updated=now)


def _per_minute(limits: ClientLimits, bucket: RateBucket) -> int:
    """Return the per-minute figure of `bucket` from a client's limits."""
    match bucket:
        case RateBucket.HOUSE_ACT:
            return limits.act_per_minute
        case RateBucket.HOUSE_READ:
            return limits.read_per_minute
        case RateBucket.NODE_SELF:
            return limits.self_per_minute
        case RateBucket.OPERATOR:
            return limits.operator_per_minute
        case RateBucket.ANNOUNCE:
            return limits.announce_per_minute
        case RateBucket.HOUSEHOLD_WRITE:
            return limits.household_write_per_minute


def _take(state: _Bucket, capacity: int, now: float) -> float:
    """Refill `state` up to `now`, then take one token or say how long until there is one.

    A capacity below one is a closed bucket: the wait is a whole window.
    """
    if capacity < 1:
        return CALL_WINDOW_S
    rate = capacity / CALL_WINDOW_S
    elapsed = max(0.0, now - state.updated)
    state.tokens = min(float(capacity), state.tokens + elapsed * rate)
    state.updated = now
    if state.tokens >= _ALMOST_ONE:
        state.tokens = max(0.0, state.tokens - 1.0)
        return 0.0
    wait = (1.0 - state.tokens) / rate
    return max(1.0, math.ceil(wait * _MILLISECOND)) / _MILLISECOND
