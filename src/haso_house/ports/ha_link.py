"""The Home Assistant connection port: the ONE link everything else is built over.

There is exactly one connection to Home Assistant per process. It holds the only Home Assistant
credential, which never leaves it. Nothing talks to this port directly except the three role
facades in `haso_house.ha` (voice, operator, witness) and the registry mirror; everyone else sees
the narrow role ports in `haso_house.ports.ha_roles`. That is what keeps a voice code path from
ever being able to reach an operator or witness capability.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from haso_house.domain.errors import HasoError
from haso_house.domain.ha_requests import HaRequest
from haso_house.domain.house_events import HouseEvent
from haso_house.domain.ids import HaConnectionId

type HouseEventListener = Callable[[HouseEvent], None]
"""Called for every event, on the event loop, in the order Home Assistant sent them.

A listener must return quickly and must not raise: it runs inside the connection's receive path.
One that has real work to do puts the event on its own queue and handles it in its own task.
"""

type Unsubscribe = Callable[[], None]
"""Stops a listener. Safe to call more than once."""


class HouseError(HasoError):
    """Base of everything that can go wrong between this server and Home Assistant."""


class HouseUnavailableError(HouseError):
    """There is no authenticated connection, or it was lost before the reply arrived.

    For `CallService` this means the outcome is UNKNOWN: the frame may or may not have been
    acted on. Callers report it as such and never retry an actuation on their own.
    """


class HaRequestFailedError(HouseError):
    """Home Assistant answered with an error.

    Attributes:
        code: Home Assistant's short error code (`not_found`, `unknown_error`, ...). Its free-text
            message is third-party content and is deliberately not carried.
    """

    def __init__(self, code: str) -> None:
        super().__init__(f"Home Assistant refused the request: {code}")
        self.code = code


class HaRequestTimeoutError(HouseError):
    """No reply arrived within the time the caller allowed. The outcome is unknown."""


class HaLink(Protocol):
    """One authenticated, self-healing connection to Home Assistant.

    The implementation (`haso_house.ha.link`) authenticates in `standalone` or `supervisor` mode,
    correlates replies, reconnects with bounded back-off and restores its subscriptions. Its
    lifecycle (`run` until cancelled) belongs to the composition root and is not part of this
    port. The test double is `haso_house.testing.fake_ha_link.FakeHaLink`.
    """

    @property
    def connection_id(self) -> HaConnectionId | None:
        """The current connection, or None while disconnected. A reconnect yields a new id."""
        ...

    async def ask[ReplyT](self, request: HaRequest[ReplyT], *, timeout_s: float) -> ReplyT:
        """Send one request and return its typed reply, waiting at most `timeout_s`.

        The time limit is the CALLER's, because the same request has different budgets in
        different roles (three seconds for a voice read, fifteen for an operator's). It is
        measured on the injected clock. Requests are independent and may overlap. Cancelling the
        caller, or running out of time, abandons the wait; it does not un-send a frame that
        already left.

        Raises:
            HouseUnavailableError: Not connected, or the connection dropped mid-request.
            HaRequestFailedError: Home Assistant answered with an error.
            HaRequestTimeoutError: No reply within `timeout_s`.
        """
        ...

    def listen(self, listener: HouseEventListener) -> Unsubscribe:
        """Register `listener` for state changes, registry changes and `LinkUp` / `LinkDown`.

        The subscription survives reconnects. A listener added while connected does NOT receive a
        `LinkUp` for the connection already in place; check `connection_id` instead.
        """
        ...
