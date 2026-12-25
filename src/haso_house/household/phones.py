"""The phone tool of the household mount: `send_to_phone`, to the people household.yaml lists.

A caller names a PERSON and never a phone: the notify action is household.yaml's, and the push is
the domain's, its one link written by the server. Pushes go through `PhoneHa`, the household's
own narrow path; nothing here reaches the executor. Nothing of a note, the person or the phone is
audited or logged: the record and the event say that a note was sent, and no more.

This source has no port of its own: its double is the in-memory house behind a `FakeHaLink`. To
reach phones some other way, give `PhoneService` another object with `PhoneHa`'s one call and
register it in `_wired` of src/haso_mcp/app/household.py.
"""

from __future__ import annotations

from haso_house.domain import (
    CallContext,
    EntryPoint,
    JsonValue,
    PhoneMessageRequest,
    ReasonCode,
    ToolEnvelope,
    phone_push,
)
from haso_house.ha import PhoneHa
from haso_house.household.config import PhonesConfig
from haso_house.household.service import HouseholdDesk
from haso_house.ports import HouseError, LogEvent

_UNKNOWN_PERSON = "I don't have a phone for anyone called that."
_TOO_LONG = "That's too long to send to a phone."
_WEB_ADDRESS = "I can't put a web address on a phone."


class PhoneService:
    """Implements `PhoneUseCase`. Every call runs inside `HouseholdDesk.serve`."""

    def __init__(self, desk: HouseholdDesk, ha: PhoneHa, config: PhonesConfig) -> None:
        self._desk = desk
        self._ha = ha
        self._config = config

    async def send_to_phone(self, ctx: CallContext, request: PhoneMessageRequest) -> ToolEnvelope:
        """Put one note on one listed person's phone, in an untainted session only."""

        async def send() -> ToolEnvelope:
            person = self._config.person(request.person)
            if person is None:
                people: list[JsonValue] = list(self._config.names)
                return ToolEnvelope.because(
                    ReasonCode.NO_MATCH, say=_UNKNOWN_PERSON, detail={"people": people}
                )
            if request.holds_web_address:  # the one link of a note is the server's own
                return ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS, say=_WEB_ADDRESS)
            push = phone_push(person.maps, request)
            if push is None:  # cut, it would say what nobody said: refused whole
                return ToolEnvelope.because(ReasonCode.INVALID_ARGUMENTS, say=_TOO_LONG)
            try:
                await self._ha.send(person.notify, push)
            except HouseError:  # down, late or refused; an action it does not know is refused
                return ToolEnvelope.because(ReasonCode.HOUSE_UNAVAILABLE)
            self._desk.telemetry.event(LogEvent.HOUSEHOLD_PHONE_SENT)
            return ToolEnvelope.ok(say=f"Sent to {person.name}'s phone.")

        # No `text`: the audit record keeps nothing of the note, the person or the phone.
        return await self._desk.serve(ctx, EntryPoint.SEND_TO_PHONE, send, writes=True)
