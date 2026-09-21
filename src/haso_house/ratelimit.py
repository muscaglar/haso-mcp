"""Per-client rate limits: token buckets, and the cap on new confirmation challenges.

Every call is charged to one bucket of its client (`RateBucket`, from the entry-point catalogue).
A bucket starts full, holds at most the client's per-minute figure and refills CONTINUOUSLY on the
injected clock: thirty a minute is one token every two seconds, not thirty at the top of the
minute. A key that was stolen, or a client that loops, is therefore slowed down without an honest
burst being punished.

Opening a confirmation challenge has a cap of its own (six in ten minutes by default), because
each one asks a person in the room to do something. That cap is EXACT, a sliding window and not a
bucket: no ten minutes, wherever they start, hold more mints than the figure. It is independent
of the call buckets.

The figures come from the `Client` handed in with each call, so a reloaded clients.yaml takes
effect on the next call. State is in-process and bounded: clients times buckets, plus one mint
time per client and allowed mint.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

from haso_house.domain.clients import Client, ClientLimits
from haso_house.domain.entry_points import RateBucket
from haso_house.domain.ids import ClientId
from haso_house.ports.clock import Clock
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_metrics import MetricName

CALL_WINDOW_S = 60.0
"""The time in which a call bucket refills completely: its figure is "per minute"."""

MINT_WINDOW_S = 600.0
"""The length of the sliding window the challenge-mint cap is counted in: "per ten minutes"."""

_ALMOST_ONE = 1.0 - 1e-9
"""A whole token, less float rounding: waiting exactly the reported time must find a token."""

_MILLISECOND = 1000.0


@dataclass(slots=True)
class _Bucket:
    """The state of one token bucket.

    Attributes:
        tokens: Tokens held at `updated`.
        updated: The `Clock.monotonic()` reading `tokens` was computed for.
    """

    tokens: float
    updated: float


class TokenBucketLimiter:
    """The rate limiter: one bucket per client and `RateBucket`, plus one mint window per client.

    In-process state on one event loop; every method is synchronous and therefore atomic.
    """

    def __init__(self, clock: Clock, telemetry: Telemetry) -> None:
        """Create a limiter whose buckets are all full.

        Args:
            clock: Source of the monotonic time buckets refill on.
            telemetry: Where `ratelimit.limited` is reported.
        """
        self._clock = clock
        self._telemetry = telemetry
        self._calls: dict[tuple[ClientId, RateBucket], _Bucket] = {}
        self._mints: dict[ClientId, deque[float]] = {}

    def try_acquire(self, client: Client, bucket: RateBucket) -> float:
        """Take one token from the client's bucket.

        Returns 0.0 when a token was taken. Otherwise nothing was taken and the result is the
        number of seconds, rounded up to a millisecond, until a token will be there.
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

        A mint is allowed while fewer than the client's figure were allowed in the last
        `MINT_WINDOW_S`; a refused mint is not noted, and a figure below one allows none. The use
        case that asked answers with that reason, and the call guard counts it under
        `haso_tool_refusals_total`; `ratelimit.limited` is about call buckets only.
        """
        now = self._clock.monotonic()
        minted = self._mints.setdefault(client.client_id, deque())
        while minted and now - minted[0] >= MINT_WINDOW_S:
            minted.popleft()
        if len(minted) >= client.limits.challenge_mints_per_10_min:
            return False
        minted.append(now)
        return True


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
        case RateBucket.HOOKS:
            return limits.hooks_per_minute


def _take(state: _Bucket, capacity: int, now: float) -> float:
    """Refill `state` up to `now`, then take one token or say how long until there is one.

    A capacity below one is a closed bucket: it never has a token, and the caller is told to come
    back after a whole window (by when an edited clients.yaml may have opened it).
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
