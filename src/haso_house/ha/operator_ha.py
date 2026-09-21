"""OperatorHa: the role an operator's diagnostics get. It reads, and it can do nothing else.

The operator mount is a separate object graph with no executor in it, and this facade keeps that
true at the bottom as well: it has no method that changes the house and never names the request
that does. What it returns is RAW. Logbook and system-log messages are text a third party wrote,
so the operator use case redacts them and marks them untrusted before they leave the server.
"""

from __future__ import annotations

from haso_house.domain.diagnostics import SystemLogEntry
from haso_house.domain.ha_requests import FetchHistory, FetchLogbook, FetchSystemLog
from haso_house.domain.readings import LogbookEntry, RecorderWindow, StateSample
from haso_house.ports.ha_link import HaLink


class OperatorHa:
    """`DiagnosticsReader` over the one `HaLink`.

    An operator waits at a keyboard, not in front of a speaker, so a read may take far longer
    than a voice read may. Reads are independent of each other and may overlap.

    Args:
        link: The one connection to Home Assistant.
        read_timeout_s: How long the link may wait for each read.
    """

    def __init__(self, link: HaLink, *, read_timeout_s: float = 15.0) -> None:
        self._link = link
        self._read_timeout_s = read_timeout_s

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        """Return the state changes inside `window`, oldest first.

        Raises:
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the request.
            HaRequestTimeoutError: No reply within the operator budget.
        """
        return await self._link.ask(FetchHistory(window), timeout_s=self._read_timeout_s)

    async def logbook(self, window: RecorderWindow) -> tuple[LogbookEntry, ...]:
        """Return logbook lines inside `window`, oldest first. Messages are third-party text.

        Raises:
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the request.
            HaRequestTimeoutError: No reply within the operator budget.
        """
        return await self._link.ask(FetchLogbook(window), timeout_s=self._read_timeout_s)

    async def system_log(self) -> tuple[SystemLogEntry, ...]:
        """Return Home Assistant's system log, newest first. Messages are third-party text.

        Home Assistant serves it to administrators only, so with a non-admin credential this
        raises `HaRequestFailedError`.

        Raises:
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the request.
            HaRequestTimeoutError: No reply within the operator budget.
        """
        return await self._link.ask(FetchSystemLog(), timeout_s=self._read_timeout_s)
