"""`SpeechHa`: the facade that starts the owner's ONE speech script, and nothing else."""

from __future__ import annotations

from collections.abc import Collection

from haso_house.domain import (
    SCRIPT_DOMAIN,
    EntityId,
    EntityRef,
    InvalidValueError,
    StartSpeechScript,
)
from haso_house.ha.facades import reachable
from haso_house.ports import HaLink, HouseUnavailableError, HouseView


class SpeechHa:
    """Has the house say one line in a room household.yaml names, through the owner's script.

    A script can do anything, so this is where a wide door could open. It has none. The script is
    fixed when the facade is built, and no parameter could name another; a room must be one the
    owner named, spelled as named; the words are one clean line (`StartSpeechScript` refuses any
    other). The script is found by reference on the mirror and must be a script. It never touches
    the frozen service table or the executor. `speak` raises the three errors of `HaLink.ask`,
    `HouseNotSyncedError`, and `HouseUnavailableError` for a reference that resolves to no script,
    or to one that is `unavailable`: a script whose last edit does not validate keeps its place,
    and Home Assistant would start nothing and answer success.
    """

    def __init__(
        self,
        link: HaLink,
        house: HouseView,
        script: EntityRef,
        rooms: Collection[str],
        *,
        write_timeout_s: float = 10.0,
    ) -> None:
        self._link = link
        self._house = house
        self._script = script
        self._rooms = frozenset(rooms)
        self._write_timeout_s = write_timeout_s

    def check(self) -> None:
        """Raise what `speak` would raise before anything is sent, and start nothing."""
        self._entity_id()

    async def speak(self, room: str, message: str) -> None:
        """Start the script with `room` and `message` as its variables; it is not waited for.

        Raises:
            InvalidValueError: A room household.yaml does not name, spelled as it is there.
        """
        if room not in self._rooms:
            raise InvalidValueError("not a room household.yaml names")
        request = StartSpeechScript(self._entity_id(), room, message)
        await self._link.ask(request, timeout_s=self._write_timeout_s)

    def _entity_id(self) -> EntityId:
        snapshot = self._house.snapshot()
        found = snapshot.by_ref(self._script)
        if found is None or found.domain != SCRIPT_DOMAIN:
            raise HouseUnavailableError("the speech reference names no one script")
        return reachable(found.entity_id, snapshot)
