"""The fast path's planner: from a sentence to a plan with explicit entities. Executes NOTHING.

    sentence -> Recogniser (what WOULD this do?) -> candidates -> intent table -> FastPathPlan

The planner gives the recogniser the device of the client's anchor entity, because Home Assistant
matches a sentence that names no area ("turn on the lights") only when it knows which device
heard it. It then narrows the candidates as the stock handler would, prefers the caller's own
room when the sentence named no place, and parses the value the sentence carried.

A plan is the WHOLE of what the sentence meant, or there is no plan. A sentence that also matched
something this table does not plan (a television under "turn off"), or whose targets could be in
any of several rooms, is a miss: acting on a part of it would be reported as done, and the person
would never be asked what they meant.

It applies NO policy. A plan only says what the sentence means; the use case puts it to the policy
engine exactly like an `act` call, on the same snapshot, so the ids policy checks are the ids that
run. Every miss is silent: the client's words go on to its language model.

The text is meant to be what speech-to-text heard. A client's harness must never feed the output
of a language model into this path. Nothing here can check that, and nothing here depends on it:
the plan still meets the full policy engine.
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
from haso_house.fast_path.intent_table import INTENT_TABLE, IntentRow, narrow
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


class Recogniser:
    """Asks Home Assistant what a sentence WOULD do. Executes nothing, and keeps no state.

    It can only ask through the `SentenceRecogniser` port, which has no way to make Home Assistant
    process or handle a sentence: that would run with the server's credential and no policy. It
    emits nothing: the fast path's log line, span and counter describe a whole plan, and the
    planner writes them.
    """

    def __init__(self, recogniser: SentenceRecogniser) -> None:
        self._recogniser = recogniser

    async def recognise(self, text: str, language: str, device_id: str | None) -> Recognition:
        """Return Home Assistant's reading of `text`, or "nothing matched" for a long sentence.

        A sentence of more than `MAX_FAST_PATH_WORDS` words is answered without asking. The
        targets in a reading are CANDIDATES (see `Recognition`). `device_id` is the device of the
        caller's anchor entity, which gives a sentence that names no area its area. The text is
        never logged, and the port's errors rise unchanged.
        """
        if len(text.split()) > MAX_FAST_PATH_WORDS:
            return Recognition(RecognitionSource.NONE)
        return await self._recogniser.recognise(text, language, device_id)


class FastPathPlanner:
    """Turns a sentence into a `FastPathPlan` or a `FastPathMiss`. Implements `UtterancePlanner`.

    Holds no state between calls. The only thing it ever asks of Home Assistant is what a sentence
    WOULD do; it has no collaborator that could call a service.
    """

    def __init__(self, recogniser: Recogniser, telemetry: Telemetry) -> None:
        self._recogniser = recogniser
        self._telemetry = telemetry

    async def plan(
        self, text: str, language: str, client: Client, snapshot: HouseSnapshot
    ) -> FastPathPlan | FastPathMiss:
        """Recognise `text` without executing it, and keep the targets the handler would accept.

        `text` is never logged, and never a label or an attribute. A house error is not an
        outcome: it rises unchanged (`UtterancePlanner.plan` lists them; blank or over-long text
        is an `InvalidValueError`) and leaves the span marked failed, with no `fast_path.planned`
        line and no count. The wait is bounded by the recogniser's port.
        """
        with self._telemetry.span(SpanName.FAST_PATH_PLAN) as span:
            device_id = _anchor_device(client, snapshot)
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

    An anchor is usable only while it stands in the client's own room. Home Assistant gives an
    area-less sentence the area of the DEVICE it is told about, but the caller's area always comes
    from its key: an anchor that was moved, or pinned to the wrong entity, must not quietly turn
    "the lights" into another room's lights. Without a device the sentence misses, and the
    client's model calls `act`, where an absent area means the caller's own room.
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
    row = INTENT_TABLE.get(intent)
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

    A candidate of a domain the row does not plan voids the whole sentence (see `IntentRow`).
    Otherwise the handler's filters come first, so that a candidate it would reject cannot stand
    in for the caller's room and hide a target somewhere else; then WHERE is settled.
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

    Entities in the caller's own room win. With none there, the others are kept only when they
    cannot be mistaken for one another: a single entity, or several that share one area. "The
    lamp" that could be the lounge's or the bedroom's is nobody's clear meaning, and neither are
    entities that have no area at all: those are a miss, and the client's model sorts it out.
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

    A sentence trigger's name and the name of an intent the owner wrote are the owner's wording
    (a person, a routine), and owner wording has no place in a log field. A stock name that this
    table does not plan (`HassStartTimer`) IS logged: it shows an operator what people ask for.
    The port's own token rule bounds the length, so the two cannot drift apart.
    """
    intent = recognition.intent
    if recognition.source is not RecognitionSource.BUILTIN or intent is None:
        return None
    return intent if _STOCK_INTENT.fullmatch(intent) and fits(intent, Token) else None
