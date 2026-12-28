"""`NotifyActionsHa`: which phones Home Assistant can send a note to. A read, for `lint` alone."""

from __future__ import annotations

from haso_house.domain import FetchNotifyActions
from haso_house.ports import HaLink


class NotifyActionsHa:
    """The names of the actions under `notify`, so that a phone's name can be checked unsent.

    It can build ONE request, `FetchNotifyActions`, which takes nothing from anybody and calls no
    service. `PhoneHa` sends, and does not ask this: a phone whose app was removed since the last
    `lint` answers `not_found` there. `names` raises the three errors of `HaLink.ask`.
    """

    def __init__(self, link: HaLink, *, read_timeout_s: float = 10.0) -> None:
        self._link = link
        self._read_timeout_s = read_timeout_s

    async def names(self) -> frozenset[str]:
        """Return what follows `notify.` in every action Home Assistant has there now."""
        return await self._link.ask(FetchNotifyActions(), timeout_s=self._read_timeout_s)
