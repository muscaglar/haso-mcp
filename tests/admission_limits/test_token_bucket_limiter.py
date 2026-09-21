"""Token buckets per client and the challenge-mint cap, on virtual time.

Times are written as the literals docs/CONTRACTS.md gives (a minute, ten minutes) and never
computed from the module's own constants: a test that scales with the figure cannot notice it
change.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain.clients import Client, ClientKind, ClientLimits
from haso_house.domain.entry_points import RateBucket
from haso_house.ports.client_state import RateLimiter
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.ports.telemetry_metrics import MetricName
from haso_house.ratelimit import CALL_WINDOW_S, MINT_WINDOW_S, TokenBucketLimiter
from haso_house.testing.builders import automation_client, operator_client
from haso_house.testing.elm_cottage import kitchen_node, lounge_node
from haso_house.testing.fake_clock import FakeClock
from haso_house.testing.recording_telemetry import RecordingTelemetry

ACT = RateBucket.HOUSE_ACT
READ = RateBucket.HOUSE_READ


@pytest.fixture
def limiter(clock: FakeClock, telemetry: RecordingTelemetry) -> TokenBucketLimiter:
    return TokenBucketLimiter(clock, telemetry)


def drain(limiter: TokenBucketLimiter, client: Client, bucket: RateBucket, calls: int) -> None:
    for number in range(calls):
        assert limiter.try_acquire(client, bucket) == 0.0, f"call {number + 1} should have a token"


def with_limits(client: Client, **figures: int) -> Client:
    return replace(client, limits=replace(client.limits, **figures))


def test_the_limiter_is_a_rate_limiter(limiter: TokenBucketLimiter) -> None:
    port: RateLimiter = limiter

    assert port.try_acquire(kitchen_node(), ACT) == 0.0
    assert port.try_mint(kitchen_node())


def test_the_31st_act_call_in_a_minute_gets_a_positive_retry_after(
    limiter: TokenBucketLimiter,
) -> None:
    drain(limiter, kitchen_node(), ACT, 30)

    # Thirty a minute is one token every two seconds.
    assert limiter.try_acquire(kitchen_node(), ACT) == 2.0


async def test_one_second_after_the_refusal_a_token_is_back(
    clock: FakeClock, limiter: TokenBucketLimiter
) -> None:
    drain(limiter, kitchen_node(), ACT, 30)
    await clock.advance(1)
    assert limiter.try_acquire(kitchen_node(), ACT) == 1.0, "the 31st call, half a token short"

    await clock.advance(1)

    assert limiter.try_acquire(kitchen_node(), ACT) == 0.0
    assert limiter.try_acquire(kitchen_node(), ACT) == 2.0, "and that was the only one"


async def test_waiting_exactly_the_reported_time_always_finds_a_token(
    clock: FakeClock, limiter: TokenBucketLimiter
) -> None:
    client = with_limits(kitchen_node(), act_per_minute=7)  # a rate floats cannot hold exactly
    drain(limiter, client, ACT, 7)

    for _ in range(50):
        retry_after_s = limiter.try_acquire(client, ACT)
        assert retry_after_s > 0.0
        await clock.advance(retry_after_s)
        assert limiter.try_acquire(client, ACT) == 0.0


async def test_a_refusal_takes_nothing_so_asking_again_does_not_push_the_token_away(
    clock: FakeClock, limiter: TokenBucketLimiter
) -> None:
    drain(limiter, kitchen_node(), ACT, 30)
    for _ in range(100):
        assert limiter.try_acquire(kitchen_node(), ACT) == 2.0

    await clock.advance(2)

    assert limiter.try_acquire(kitchen_node(), ACT) == 0.0


async def test_buckets_refill_continuously_and_never_above_their_figure(
    clock: FakeClock, limiter: TokenBucketLimiter
) -> None:
    drain(limiter, kitchen_node(), ACT, 30)

    await clock.advance(10)
    drain(limiter, kitchen_node(), ACT, 5)
    assert limiter.try_acquire(kitchen_node(), ACT) > 0.0, "ten seconds are five tokens, no more"

    await clock.advance(600)
    drain(limiter, kitchen_node(), ACT, 30)
    assert limiter.try_acquire(kitchen_node(), ACT) > 0.0, "a long rest fills it to thirty only"


def test_buckets_are_per_client_and_per_rate_bucket(limiter: TokenBucketLimiter) -> None:
    drain(limiter, kitchen_node(), ACT, 30)
    assert limiter.try_acquire(kitchen_node(), ACT) > 0.0

    assert limiter.try_acquire(lounge_node(), ACT) == 0.0, "another client has its own bucket"
    assert limiter.try_acquire(kitchen_node(), READ) == 0.0, "and so has another rate bucket"


@pytest.mark.parametrize(
    ("client", "bucket", "per_minute"),
    [
        (kitchen_node(), RateBucket.HOUSE_ACT, 30),
        (kitchen_node(), RateBucket.HOUSE_READ, 60),
        (kitchen_node(), RateBucket.NODE_SELF, 12),
        (operator_client(), RateBucket.OPERATOR, 60),
        (automation_client(), RateBucket.HOOKS, 12),
    ],
    ids=lambda value: value.value if isinstance(value, RateBucket) else "",
)
def test_each_rate_bucket_holds_the_per_minute_figure_of_the_clients_limits(
    limiter: TokenBucketLimiter, client: Client, bucket: RateBucket, per_minute: int
) -> None:
    assert ClientLimits() == client.limits, "the documented defaults"

    drain(limiter, client, bucket, per_minute)

    assert limiter.try_acquire(client, bucket) == 60.0 / per_minute


def test_the_windows_are_the_documented_minute_and_ten_minutes() -> None:
    assert (CALL_WINDOW_S, MINT_WINDOW_S) == (60.0, 600.0)


def test_the_mint_cap_is_six_per_ten_minutes(limiter: TokenBucketLimiter) -> None:
    assert [limiter.try_mint(kitchen_node()) for _ in range(7)] == [True] * 6 + [False]
    assert limiter.try_mint(lounge_node()), "per client"


async def test_a_mint_is_allowed_again_ten_minutes_after_the_oldest_one_and_not_a_second_sooner(
    clock: FakeClock, limiter: TokenBucketLimiter
) -> None:
    for _ in range(5):
        assert limiter.try_mint(kitchen_node())
        await clock.advance(100)
    assert limiter.try_mint(kitchen_node()), "the sixth, 500 s after the first"

    await clock.advance(99)
    assert not limiter.try_mint(kitchen_node()), "599 s after the first: still six in ten minutes"
    await clock.advance(1)
    assert limiter.try_mint(kitchen_node()), "600 s after the first, its place is free"
    assert not limiter.try_mint(kitchen_node()), "and only its place"

    await clock.advance(99)
    assert not limiter.try_mint(kitchen_node())
    await clock.advance(1)
    assert limiter.try_mint(kitchen_node()), "700 s: the place of the second"


async def test_a_burst_of_six_is_not_topped_up_before_the_ten_minutes_are_over(
    clock: FakeClock, limiter: TokenBucketLimiter
) -> None:
    for _ in range(6):
        limiter.try_mint(kitchen_node())

    for _ in range(5):  # a refilling bucket would hand out one more every 100 s
        await clock.advance(100)
        assert not limiter.try_mint(kitchen_node())
    await clock.advance(99)
    assert not limiter.try_mint(kitchen_node())

    await clock.advance(1)
    assert [limiter.try_mint(kitchen_node()) for _ in range(7)] == [True] * 6 + [False]


async def test_no_ten_minutes_wherever_they_start_hold_more_than_six_mints(
    clock: FakeClock, limiter: TokenBucketLimiter
) -> None:
    granted: list[float] = []
    for _ in range(720):  # a node that asks every ten seconds, for two hours
        if limiter.try_mint(kitchen_node()):
            granted.append(clock.monotonic())
        await clock.advance(10)

    assert len(granted) == 72, "six per ten minutes, all of them used"
    for seventh, first in zip(granted[6:], granted, strict=False):
        assert seventh - first >= 600, "seven mints never fit into ten minutes"


async def test_a_lowered_mint_figure_applies_to_the_very_next_mint(
    clock: FakeClock, limiter: TokenBucketLimiter
) -> None:
    for _ in range(4):
        limiter.try_mint(kitchen_node())
    tightened = with_limits(kitchen_node(), challenge_mints_per_10_min=3)

    assert not limiter.try_mint(tightened), "four in the last ten minutes are more than three"

    await clock.advance(600)
    assert [limiter.try_mint(tightened) for _ in range(4)] == [True] * 3 + [False]


def test_the_mint_cap_and_the_act_bucket_are_independent(limiter: TokenBucketLimiter) -> None:
    drain(limiter, kitchen_node(), ACT, 30)
    assert limiter.try_acquire(kitchen_node(), ACT) > 0.0

    assert [limiter.try_mint(kitchen_node()) for _ in range(6)] == [True] * 6, (
        "an empty act bucket does not stop a mint"
    )
    assert not limiter.try_mint(kitchen_node())
    assert limiter.try_acquire(kitchen_node(), READ) == 0.0, "and spent mints stop no call"


def test_mints_cost_no_call_token(limiter: TokenBucketLimiter) -> None:
    for _ in range(6):
        limiter.try_mint(kitchen_node())

    drain(limiter, kitchen_node(), ACT, 30)


async def test_a_reloaded_limit_takes_effect_on_the_next_call(
    clock: FakeClock, limiter: TokenBucketLimiter
) -> None:
    drain(limiter, kitchen_node(), ACT, 10)

    tightened = with_limits(kitchen_node(), act_per_minute=5)
    drain(limiter, tightened, ACT, 5)
    assert limiter.try_acquire(tightened, ACT) == 12.0, "twenty tokens were left; five may be held"

    await clock.advance(60)
    drain(limiter, kitchen_node(), ACT, 30)


async def test_a_figure_of_zero_closes_the_bucket_without_breaking_anything(
    clock: FakeClock, limiter: TokenBucketLimiter, telemetry: RecordingTelemetry
) -> None:
    closed = with_limits(kitchen_node(), act_per_minute=0, challenge_mints_per_10_min=0)

    assert limiter.try_acquire(closed, ACT) == 60.0, "come back in a minute"
    await clock.advance(600)
    assert limiter.try_acquire(closed, ACT) == 60.0, "time never opens a closed bucket"
    assert not limiter.try_mint(closed), "nor a closed mint cap"
    assert telemetry.total(MetricName.RATE_LIMITED, bucket=ACT) == 2

    assert limiter.try_acquire(kitchen_node(), ACT) == 0.0, "an edited limit does"


def test_running_out_is_logged_and_counted_with_the_bucket_and_the_client_kind(
    limiter: TokenBucketLimiter, telemetry: RecordingTelemetry
) -> None:
    drain(limiter, kitchen_node(), RateBucket.NODE_SELF, 12)
    assert telemetry.events == [], "a token that was there is not an event"
    assert telemetry.metrics == []

    limiter.try_acquire(kitchen_node(), RateBucket.NODE_SELF)
    limiter.try_acquire(kitchen_node(), RateBucket.NODE_SELF)

    limited = telemetry.events_named(LogEvent.RATELIMIT_LIMITED)
    assert [event.fields for event in limited] == [{"bucket": RateBucket.NODE_SELF}] * 2
    assert limited[0].level is LogLevel.WARNING
    assert (
        telemetry.total(
            MetricName.RATE_LIMITED, bucket=RateBucket.NODE_SELF, client_kind=ClientKind.VOICE
        )
        == 2
    )


def test_a_refused_mint_is_not_a_rate_limited_call(
    limiter: TokenBucketLimiter, telemetry: RecordingTelemetry
) -> None:
    for _ in range(7):
        limiter.try_mint(kitchen_node())

    # The use case answers challenge_mint_limited and the call guard counts that refusal.
    assert telemetry.events == []
    assert telemetry.metrics == []
