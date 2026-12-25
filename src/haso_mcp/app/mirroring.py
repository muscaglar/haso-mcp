"""One full picture of the house, for a command that reads it and ends: `mirrored`.

`reach`, `lint` and `policy-explain` lend it the link and the mirror their container wired; `init`,
which has no files to wire a container from yet, lends it a link and a mirror of its own.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, Callable, Coroutine, Sequence
from typing import Any

from haso_house.domain import HouseEvent, HouseSnapshot, LinkDown, LinkDownReason
from haso_house.ports import Clock, HaLink, HouseUnavailableError, HouseView, wait_at_most
from haso_mcp.asgi import BackgroundServices

type Service = tuple[str, Callable[[], Coroutine[Any, Any, None]]]
"""A background service: a name for its task, and the `run` that ends only when cancelled."""

SYNC_LIMIT_S = 30.0
"""Seconds a command waits for the first complete load of the house."""

_SYNC_POLL_S = 0.1

_REFUSED_BY_HOME_ASSISTANT = (
    "Home Assistant refused the token: in standalone mode, write a new long-lived access token "
    "of the server's own user into ha_token_file"
)
_CHECK_THE_ADDRESS = "check ha_url, the network and the certificate"
"""Both name the setting to look at and never its value."""


@contextlib.asynccontextmanager
async def mirrored(
    link: HaLink, house: HouseView, services: Sequence[Service], clock: Clock
) -> AsyncGenerator[HouseSnapshot]:
    """Mirror the house while the block runs, and lend its first full snapshot.

    `services` keep `link` and `house` going. They are started here and stopped on exit; nothing
    is served.

    Raises:
        BackgroundServiceError: The link or the mirror ended on its own.
        HouseUnavailableError: No complete load of the house within `SYNC_LIMIT_S`.
    """
    downs: list[LinkDownReason] = []  # heard from the link itself, which starts below

    def hear(event: HouseEvent) -> None:
        if isinstance(event, LinkDown):
            downs.append(event.reason)

    stop_hearing = link.listen(hear)
    mirroring = BackgroundServices()
    for name, service in services:
        mirroring.start(name, service)
    try:
        loading = _first_snapshot(house, mirroring, clock, downs)
        try:
            snapshot = await wait_at_most(clock, loading, SYNC_LIMIT_S)
        except TimeoutError:
            told = f"Home Assistant gave no complete picture of the house in {SYNC_LIMIT_S:.0f} s"
            if downs:  # the cause, on the line the person reads, and the setting to look at
                told += f": the link last went down with {downs[-1]} ({_CHECK_THE_ADDRESS})"
            raise HouseUnavailableError(told) from None
        yield snapshot
    finally:
        stop_hearing()
        await mirroring.stop()


async def _first_snapshot(
    house: HouseView,
    mirroring: BackgroundServices,
    clock: Clock,
    downs: Sequence[LinkDownReason],
) -> HouseSnapshot:
    while not house.is_synced:
        if mirroring.failure is not None:  # said at once, not as a silent house 30 s later
            raise mirroring.failure
        if LinkDownReason.AUTH_REJECTED in downs:  # the link retries in a minute: do not wait
            raise HouseUnavailableError(_REFUSED_BY_HOME_ASSISTANT)
        await clock.sleep(_SYNC_POLL_S)
    return house.snapshot()
