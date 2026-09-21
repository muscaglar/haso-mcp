"""The Home Assistant credential stays inside the link: no repr, no log, no exception shows it."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ha_requests import FetchStates, FetchSystemLog
from haso_house.ha.link import LinkSettings
from tests.ha_link.harness import ELM_TOKEN, ELM_URL, SUPERVISOR_TOKEN, Harness, settings


def everything_recorded(harness: Harness) -> str:
    telemetry = harness.telemetry
    return repr((telemetry.events, telemetry.spans, telemetry.metrics, harness.events))


def test_the_token_is_not_in_the_repr_of_the_settings() -> None:
    for link_settings, token in (
        (settings(), ELM_TOKEN),
        (settings("supervisor"), SUPERVISOR_TOKEN),
    ):
        assert token not in repr(link_settings)
        assert token not in str(link_settings)
        assert link_settings.token == token


async def test_the_token_goes_into_exactly_one_frame_per_connection(harness: Harness) -> None:
    harness.transport.answer("get_states", [])

    async with harness.running():
        await harness.link.ask(FetchStates(), timeout_s=3)
        harness.transport.drop()
        await harness.clock.advance(1)
        await harness.until(lambda: harness.link.connection_id is not None)

    carrying = [frame for frame in harness.transport.sent if ELM_TOKEN in repr(frame)]
    assert [frame["type"] for frame in carrying] == ["auth", "auth"]


async def test_the_token_is_in_no_log_field_span_metric_or_exception_whatever_happens(
    harness: Harness,
) -> None:
    raised: list[Any] = []
    harness.transport.fail("system_log/list", "unauthorized", f"bad token {ELM_TOKEN}")
    harness.transport.hold("get_states")

    async with harness.running():
        asks: list[asyncio.Future[Any]] = [
            asyncio.ensure_future(harness.link.ask(FetchSystemLog(), timeout_s=3)),
            asyncio.ensure_future(harness.link.ask(FetchStates(), timeout_s=3)),
            asyncio.ensure_future(harness.link.ask(FetchStates(), timeout_s=30)),
        ]
        await harness.clock.advance(3)
        harness.transport.reject_auth(f"Invalid access token {ELM_TOKEN}")
        harness.transport.drop(clean=False)
        await harness.clock.advance(1)
        await harness.clock.advance(60)
        raised.extend(await asyncio.gather(*asks, return_exceptions=True))

    assert len(raised) == 3
    for error in raised:
        chain: BaseException | None = error
        while chain is not None:
            assert ELM_TOKEN not in str(chain)
            assert ELM_TOKEN not in repr(chain)
            chain = chain.__cause__ or chain.__context__
    assert ELM_TOKEN not in everything_recorded(harness)


@pytest.mark.parametrize(
    ("fields", "complaint"),
    [
        ({"token": ""}, "credential"),
        ({"url": ""}, "address"),
        ({"connect_timeout_s": 0}, "timeouts"),
        ({"backoff_min_s": 0}, "timeouts"),
        ({"backoff_min_s": 61}, "timeouts"),
    ],
)
def test_unusable_settings_are_refused_without_repeating_the_token(
    fields: dict[str, Any], complaint: str
) -> None:
    arguments: dict[str, Any] = {"mode": "standalone", "url": ELM_URL, "token": ELM_TOKEN}

    with pytest.raises(InvalidValueError, match=complaint) as refusal:
        LinkSettings(**{**arguments, **fields})

    assert ELM_TOKEN not in str(refusal.value)


def test_supervisor_mode_needs_no_address_and_ignores_one() -> None:
    assert settings("supervisor").endpoint == "ws://supervisor/core/websocket"
    ignored = LinkSettings("supervisor", ELM_URL, SUPERVISOR_TOKEN)
    assert ignored.endpoint == "ws://supervisor/core/websocket"
    assert settings().endpoint == ELM_URL
