"""The household's writes as a client that is asked nothing meets them: every answer is final.

A write may come back as a question (`PendingConfirmation`), for a client whose own `confirm` is
`always`. test_asking.py is about that; everywhere else a question would be a mistake.
"""

from __future__ import annotations

from haso_house.domain import (
    CallContext,
    ConfirmationRound,
    PhoneMessageRequest,
    SayInRoomRequest,
    TodoItemRequest,
    ToolEnvelope,
    ToolOutcome,
)
from haso_house.household import NotesService, PhoneService, SpeechService, TodoService
from haso_house.household.asking import FIRST_ROUND


def _final(outcome: ToolOutcome) -> ToolEnvelope:
    assert isinstance(outcome, ToolEnvelope), "nobody is asked here"
    return outcome


class UnaskedNotes(NotesService):
    async def notes_append(
        self, ctx: CallContext, text: str, confirmation: ConfirmationRound = FIRST_ROUND
    ) -> ToolEnvelope:
        return _final(await super().notes_append(ctx, text, confirmation))


class UnaskedTodo(TodoService):
    async def todo_add(
        self,
        ctx: CallContext,
        request: TodoItemRequest,
        confirmation: ConfirmationRound = FIRST_ROUND,
    ) -> ToolEnvelope:
        return _final(await super().todo_add(ctx, request, confirmation))

    async def todo_done(
        self,
        ctx: CallContext,
        request: TodoItemRequest,
        confirmation: ConfirmationRound = FIRST_ROUND,
    ) -> ToolEnvelope:
        return _final(await super().todo_done(ctx, request, confirmation))


class UnaskedPhones(PhoneService):
    async def send_to_phone(
        self,
        ctx: CallContext,
        request: PhoneMessageRequest,
        confirmation: ConfirmationRound = FIRST_ROUND,
    ) -> ToolEnvelope:
        return _final(await super().send_to_phone(ctx, request, confirmation))


class UnaskedSpeech(SpeechService):
    async def say_in_room(
        self,
        ctx: CallContext,
        request: SayInRoomRequest,
        confirmation: ConfirmationRound = FIRST_ROUND,
    ) -> ToolEnvelope:
        return _final(await super().say_in_room(ctx, request, confirmation))
