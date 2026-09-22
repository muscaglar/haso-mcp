"""The fast path's planner: from a sentence to a plan with explicit entities. Executes NOTHING.

A plan is the WHOLE of what the sentence meant, or there is a miss. Nothing here applies policy.
"""

from __future__ import annotations

import math
import re

from haso_house.domain import (
    AreaId,
    Client,
    Entity,
    FastPathMiss,
    FastPathPlan,
    HouseSnapshot,
    ReasonCode,
    Recognition,
    RecognitionSource,
    entity_domain,
)
from haso_house.fast_path.intent_table import IntentRow, narrow, row_for
from haso_house.ports import (
    FastPathOutcome,
    LogEvent,
    MetricName,
    SentenceRecogniser,
    SpanName,
    Telemetry,
    Token,
    fits,
)

MAX_FAST_PATH_WORDS = 12
"""A longer sentence is not a plain command. It skips recognition and goes to the client's model."""

_PLACE_SLOTS = frozenset({"area", "floor"})
"""The slots with which a sentence says WHERE. Without one, the caller's own room is preferred."""

_STOCK_INTENT = re.compile(r"Hass[A-Za-z0-9_]*")
"""How Home Assistant names its own intents. Only such a name is ever written to the log."""


class FastPathPlanner:
    """Turns a sentence into a `FastPathPlan` or a `FastPathMiss`. Implements `UtterancePlanner`.

    Holds no state between calls, and has no collaborator that could call a service.
    """

    def __init__(self, recogniser: SentenceRecogniser, telemetry: Telemetry) -> None:
        self._recogniser = recogniser
        self._telemetry = telemetry

    async def plan(
        self, text: str, language: str, client: Client, snapshot: HouseSnapshot
    ) -> FastPathPlan | FastPathMiss:
        """Recognise `text` without executing it, and keep the targets the handler would accept.

        Over `MAX_FAST_PATH_WORDS` words is a miss without asking Home Assistant.
        `text` is never logged, and never a label or an attribute.
        Blank or over-long text is an `InvalidValueError`; house errors rise unchanged (see
        `UtterancePlanner.plan`), with no `fast_path.planned` event and no count.
        """
        with self._telemetry.span(SpanName.FAST_PATH_PLAN) as span:
            device_id = _anchor_device(client, snapshot)
            if len(text.split()) > MAX_FAST_PATH_WORDS:
                recognition = Recognition(RecognitionSource.NONE)  # answered without asking
            else:
                recognition = await self._recogniser.recognise(text, language, device_id)
            result = _plan_from(recognition, client, snapshot)
            outcome = _outcome_of(result)
            span.set(outcome=outcome, source=recognition.source)
            self._report(recognition, result, outcome)
        return result

    def _report(
        self,
        recognition: Recognition,
        result: FastPathPlan | FastPathMiss,
        outcome: FastPathOutcome,
    ) -> None:
        self._telemetry.event(
            LogEvent.FAST_PATH_PLANNED,
            outcome=outcome,
            source=recognition.source,
            intent=_loggable_intent(recognition),
            candidates=len(recognition.candidates),
            kept=len(result.entities) if isinstance(result, FastPathPlan) else 0,
        )
        self._telemetry.count(MetricName.FAST_PATH, outcome=outcome)


def _anchor_device(client: Client, snapshot: HouseSnapshot) -> str | None:
    """Return the device of the client's anchor entity; None without a usable anchor.

    An anchor is usable only while it stands in the client's own room: one that was moved, or
    pinned to the wrong entity, must not quietly turn "the lights" into another room's lights.
    """
    if client.anchor is None or client.area is None:
        return None
    anchor = snapshot.by_ref(client.anchor)
    if anchor is None or anchor.area_id != client.area:
        return None
    return anchor.device_id


def _plan_from(
    recognition: Recognition, client: Client, snapshot: HouseSnapshot
) -> FastPathPlan | FastPathMiss:
    """Decide what Home Assistant's reading of a sentence amounts to. Pure."""
    if recognition.source is RecognitionSource.TRIGGER:
        return FastPathMiss(ReasonCode.NOT_ACTIONABLE)
    intent = recognition.intent
    if not recognition.matched or intent is None:
        return FastPathMiss(ReasonCode.NOT_RECOGNISED)
    row = row_for(intent, recognition.candidates)
    if row is None:
        return FastPathMiss(ReasonCode.NOT_ACTIONABLE)
    value = None if row.value_slot is None else _number(recognition.slots.get(row.value_slot))
    if row.value_slot is not None and value is None:
        return FastPathMiss(ReasonCode.NOT_ACTIONABLE)
    entities = _targets(row, recognition, client, snapshot)
    if not entities:
        return FastPathMiss(ReasonCode.NO_MATCH)
    return FastPathPlan(row.intent, row.kind, entities, value, row.unit)


def _targets(
    row: IntentRow, recognition: Recognition, client: Client, snapshot: HouseSnapshot
) -> tuple[Entity, ...]:
    """Return the entities the sentence meant, or none when only a part of it could be planned.

    The handler's filters come before WHERE is settled, so that a candidate it would reject
    cannot stand in for the caller's room and hide a target somewhere else.
    """
    if any(entity_domain(entity_id) not in row.domains for entity_id in recognition.candidates):
        return ()
    known = [
        entity
        for entity_id in recognition.candidates
        if (entity := snapshot.entity(entity_id)) is not None
    ]
    kept = narrow(row, known, snapshot)
    if _PLACE_SLOTS.isdisjoint(recognition.slots):
        return _where_meant(client.area, kept)
    return kept


def _where_meant(area: AreaId | None, entities: tuple[Entity, ...]) -> tuple[Entity, ...]:
    """Settle WHERE a sentence that named no place was meant: the caller's room, or one clear place.

    One clear place is a single entity, or several that share one area; anything else is a miss.
    """
    nearby = tuple(entity for entity in entities if area is not None and entity.area_id == area)
    if nearby:
        return nearby
    areas = {entity.area_id for entity in entities}
    one_clear_place = len(entities) == 1 or (len(areas) == 1 and None not in areas)
    return entities if one_clear_place else ()


def _number(text: str | None) -> float | None:
    """Parse a slot's text as a finite number; None when it is absent or is not one."""
    if text is None:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _outcome_of(result: FastPathPlan | FastPathMiss) -> FastPathOutcome:
    if isinstance(result, FastPathPlan):
        return FastPathOutcome.PLANNED
    # A miss has one of three reasons, and the outcome of each is spelled as the reason is.
    return FastPathOutcome(result.reason.value)


def _loggable_intent(recognition: Recognition) -> str | None:
    """Return the matched intent's name when it is one of Home Assistant's own; None otherwise.

    Any other name (a sentence trigger, an intent the owner wrote) is the owner's wording, which
    has no place in a log field. The port's own `Token` rule bounds the length.
    """
    intent = recognition.intent
    if recognition.source is not RecognitionSource.BUILTIN or intent is None:
        return None
    return intent if _STOCK_INTENT.fullmatch(intent) and fits(intent, Token) else None
