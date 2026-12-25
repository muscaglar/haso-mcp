"""The fast path's planner: from a sentence to a plan with explicit entities. Executes NOTHING.

A plan is the WHOLE of what the sentence meant, or there is a miss. Nothing here applies policy.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator, Mapping, Sequence, Set
from dataclasses import replace

from haso_house.domain import (
    ActionKind,
    AreaId,
    Client,
    Entity,
    EntityId,
    FastPathMiss,
    FastPathPlan,
    HouseSnapshot,
    LightLook,
    ReasonCode,
    Recognition,
    RecognitionSource,
    Routine,
    color_named,
    covers,
    entity_domain,
    folded,
    house_known_to,
    kelvin_named,
    may_mean_more,
    singular_key,
    singular_sentence,
)
from haso_house.fast_path.intent_table import IntentRow, narrow, row_for
from haso_house.ports import (
    FastPathOutcome,
    FastPathRetry,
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

_WHOLE_HOUSE_UNLESS = _PLACE_SLOTS | {"name"}
"""The slots without which a sentence that says a KIND of thing means every one in the house."""

_STOCK_INTENT = re.compile(r"Hass[A-Za-z0-9_]*")
"""How Home Assistant names its own intents. Only such a name is ever written to the log."""

_MARKS = re.compile(r"[^\w\s']")
"""What is no part of a spoken word: a sentence and a name are compared without it."""


class FastPathPlanner:
    """Turns a sentence into a `FastPathPlan` or a `FastPathMiss`. Implements `UtterancePlanner`.

    Holds no state between calls, and has no collaborator that could call a service.
    """

    def __init__(
        self,
        recogniser: SentenceRecogniser,
        telemetry: Telemetry,
        *,
        routines: Sequence[Routine] = (),
    ) -> None:
        """`routines` are policy.yaml's: no sentence means the script of one the client has not."""
        self._recogniser = recogniser
        self._telemetry = telemetry
        self._routines = tuple(routines)

    async def plan(
        self, text: str, language: str, client: Client, snapshot: HouseSnapshot
    ) -> FastPathPlan | FastPathMiss:
        """Recognise `text` without executing it, and keep the targets the handler would accept.

        Over `MAX_FAST_PATH_WORDS` words is a miss without asking Home Assistant. An English
        sentence Home Assistant did not recognise is asked ONCE more with its words made singular
        (see `_singular_retry`), because Home Assistant knows a name only as it is written; what
        that second answer plans is kept only as `_retry_kept` allows, else the first miss stands.
        `text` is never logged, and never a label or an attribute.
        Blank or over-long text is an `InvalidValueError`; house errors rise unchanged (see
        `UtterancePlanner.plan`), with no `fast_path.planned` event and no count.
        """
        full, snapshot = snapshot, house_known_to(client, snapshot, self._routines)
        gone = full.entities.keys() - snapshot.entities.keys()  # Home Assistant knows them still
        with self._telemetry.span(SpanName.FAST_PATH_PLAN) as span:
            device_id = _anchor_device(client, snapshot)
            retry, result = FastPathRetry.NOT_ASKED, None
            if len(text.split()) > MAX_FAST_PATH_WORDS:
                recognition = Recognition(RecognitionSource.NONE)  # answered without asking
            else:
                recognition = _without(
                    gone, await self._recogniser.recognise(text, language, device_id)
                )
                again = _singular_retry(recognition, text, language, snapshot)
                if again is not None:
                    second = _without(
                        gone, await self._recogniser.recognise(again, language, device_id)
                    )
                    retry = FastPathRetry.MISSED
                    planned = _plan_from(second, client, snapshot) if second.matched else None
                    if planned is not None and _retry_kept(second, planned, text, client, snapshot):
                        retry, recognition, result = FastPathRetry.USED, second, planned
            if result is None:
                result = _plan_from(recognition, client, snapshot)
            outcome = _outcome_of(result)
            span.set(outcome=outcome, source=recognition.source)
            self._report(recognition, result, outcome, retry)
        # `/metrics` takes no key. Every miss is answered alike, a thing out of reach among them, so
        # it is counted alike: which sentence is about a thing that exists is the log's to say.
        reached = isinstance(result, FastPathPlan) and all(
            covers(client.key_alone, entity, snapshot.areas)
            or covers(client.witness_scope, entity, snapshot.areas)
            for entity in result.entities
        )
        told = FastPathOutcome.PLANNED if reached else FastPathOutcome.NOT_RECOGNISED
        self._telemetry.count(MetricName.FAST_PATH, outcome=told)
        return result

    def _report(
        self,
        recognition: Recognition,
        result: FastPathPlan | FastPathMiss,
        outcome: FastPathOutcome,
        retry: FastPathRetry,
    ) -> None:
        self._telemetry.event(
            LogEvent.FAST_PATH_PLANNED,
            outcome=outcome,
            source=recognition.source,
            intent=_loggable_intent(recognition),
            candidates=len(recognition.candidates),
            kept=len(result.entities) if isinstance(result, FastPathPlan) else 0,
            retry=retry,
        )


def _without(gone: Set[EntityId], recognition: Recognition) -> Recognition:
    """What Home Assistant would have made of a sentence, had it not known the entities `gone`."""
    if gone.isdisjoint(recognition.candidates):
        return recognition
    kept = tuple(each for each in recognition.candidates if each not in gone)
    return replace(recognition, candidates=kept) if kept else Recognition(RecognitionSource.NONE)


def _singular_retry(
    recognition: Recognition, text: str, language: str, snapshot: HouseSnapshot
) -> str | None:
    """Return the sentence to ask Home Assistant once more, or None when it is not asked again.

    Only a sentence Home Assistant did NOT recognise, nor took for a trigger, and only in English
    (`language` "en" or "en-..."), since the plural rules are English: "turn off the lounge
    lamps" is asked again as "turn off the lounge lamp", for an entity called "Lounge Lamp".
    A recognised sentence is never asked again: what Home Assistant understood is what was meant.
    None as well when no word changes, and when the sentence holds, as words, a name or alias of
    an entity or an area that the singular would lose ("Garden Lights"): that name exists, so the
    miss was not about a plural, and its singular sibling must not stand in for it. Whatever the
    second answer is, it is planned and policed as any other: the retry only FINDS a name.
    """
    if recognition.matched or recognition.source is RecognitionSource.TRIGGER:
        return None
    if language.casefold().split("-")[0] != "en":
        return None
    singular = singular_sentence(text)
    if singular == text:
        return None
    said, made = _spoken(text), _spoken(singular)
    lost = (n for n in _every_name(snapshot) if _holds(said, n) and not _holds(made, n))
    return None if any(lost) else singular


def _retry_kept(
    second: Recognition,
    result: FastPathPlan | FastPathMiss,
    text: str,
    client: Client,
    snapshot: HouseSnapshot,
) -> bool:
    """Whether `result`, planned from the second, singular question, may stand.

    Not when the sentence named no place and a target stands outside the caller's own room:
    "turn on the lights" from a client without an anchor is a miss by design, and its singular
    must not find a "Light" in another room as the one clear place. Nor when a target was reached
    by a one-word name that `may_mean_more` beside it in its room: "the lamps" are not just the
    one aliased "Lamp" beside a "Table Lamp". A miss of the second answer always stands: it is
    a miss all the same.
    """
    if not isinstance(result, FastPathPlan):
        return True
    if _PLACE_SLOTS.isdisjoint(second.slots) and any(
        client.area is None or entity.area_id != client.area for entity in result.entities
    ):
        return False
    made = singular_key(_spoken(text))
    planned = {entity.entity_id for entity in result.entities}
    return not any(_one_of_many(entity, made, planned, snapshot) for entity in result.entities)


def _one_of_many(
    entity: Entity, made: str, planned: set[EntityId], snapshot: HouseSnapshot
) -> bool:
    """Whether `made` reached `entity` only by one-word names, one of which `may_mean_more`.

    `made` is the singular sentence as `singular_key` makes it; the other keys are those of the
    entities in the room of `entity` that were not planned.
    """
    reached = [key for key in _keys_of(entity) if _holds(made, key)]
    if not reached or any(" " in key for key in reached):
        return False
    beside = tuple(
        key
        for other in snapshot.entities.values()
        if other.area_id == entity.area_id and other.entity_id not in planned
        for key in _keys_of(other)
    )
    return any(may_mean_more(key, beside) for key in reached)


def _spoken(text: str) -> str:
    """`text` folded, with every mark that is no part of a word made a space."""
    return folded(_MARKS.sub(" ", text))


def _holds(sentence: str, name: str) -> bool:
    """Whether `name` stands in `sentence` as whole words; both already `_spoken`."""
    return bool(name) and f" {name} " in f" {sentence} "


def _every_name(snapshot: HouseSnapshot) -> Iterator[str]:
    """Every name and alias of every entity and area, `_spoken`."""
    for entity in snapshot.entities.values():
        yield from (_spoken(name) for name in (entity.name, *entity.aliases))
    for area in snapshot.areas.values():
        yield from (_spoken(name) for name in (area.name, *area.aliases))


def _keys_of(entity: Entity) -> tuple[str, ...]:
    """The `singular_key` of each name and alias of `entity`, `_spoken`."""
    return tuple(singular_key(_spoken(name)) for name in (entity.name, *entity.aliases))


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
    row = row_for(intent, recognition.candidates, recognition.slots)
    if row is None:
        return FastPathMiss(ReasonCode.NOT_ACTIONABLE)
    look = _look(recognition.slots) if row.kind is ActionKind.SET_LIGHT else None
    value = None if row.value_slot is None else _number(recognition.slots.get(row.value_slot))
    if (row.value_slot is not None and value is None) or (
        row.kind is ActionKind.SET_LIGHT and look is None
    ):
        return FastPathMiss(ReasonCode.NOT_ACTIONABLE)
    entities = _targets(row, recognition, client, snapshot)
    if not entities:
        return FastPathMiss(ReasonCode.NO_MATCH)
    return FastPathPlan(row.intent, row.kind, entities, value, row.unit, look)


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
    if _is_whole_house(recognition.slots):
        # Policy places every one of them, as for `act` with "*". One this server does not know
        # would stay on while "all the lights" is answered as done: then it is not planned.
        return kept if len(known) == len(recognition.candidates) else ()
    if _PLACE_SLOTS.isdisjoint(recognition.slots):
        return _where_meant(client.area, kept)
    return kept


def _is_whole_house(slots: Mapping[str, str]) -> bool:
    """Whether a sentence said EVERY one of a kind: "turn off all the lights", "... everywhere".

    Home Assistant then fills `domain` alone. "Turn off the lights" is another sentence to it: that
    one is recognised only in a room, whose `area` it fills.
    """
    return "domain" in slots and _WHOLE_HOUSE_UNLESS.isdisjoint(slots)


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


def _look(slots: Mapping[str, str]) -> LightLook | None:
    """The look a sentence gave a light, from the slots Home Assistant filled.

    None when one of them cannot be read: a colour of no name `color_named` knows, a temperature
    or a brightness that is no number. A sentence is planned whole, or not at all.
    """
    said = {slot: slots[slot] for slot in ("brightness", "temperature", "color") if slot in slots}
    brightness = _number(said.get("brightness"))
    kelvin = _kelvin(said.get("temperature"))
    color = None if "color" not in said else color_named(said["color"])
    read = {"brightness": brightness, "temperature": kelvin, "color": color}
    if any(read[slot] is None for slot in said):
        return None
    return LightLook(brightness, kelvin, color)


def _kelvin(text: str | None) -> float | None:
    """A colour temperature in kelvin as a slot holds it: a number, or warm, neutral or cool."""
    named = None if text is None else kelvin_named(text)
    return float(named) if named is not None else _number(text)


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
