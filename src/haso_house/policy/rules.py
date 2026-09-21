"""The pure rules under the engine: blast radius, clamps and the policy hash.

No I/O, no clock, no telemetry: the policy engine calls these and emits what they decide.

BLAST RADIUS. The COUNT of resolved entities alone places a request in a tier: a handful runs on
the key, a roomful needs a witness, more is refused. Other rules can raise that tier; none lowers.

CLAMPS. A clamp of policy.yaml has a `maximum` and, optionally, a higher `stated_maximum` that
applies only when the person said the number themselves. A language model that was talked into
asking for 28 degrees gets 21; a person who says "twenty three" gets 23. Whether the number was
said is decided HERE, from the verbatim turn transcript. No client flag is an input. The
transcript still comes from the client, so the check stops a manipulated model on an honest node,
not a stolen key, which is why `stated_maximum` is a bound the owner chose too.

Reading numbers out of a transcript errs on the side of NOT finding one. Digits count in any
language and any script; number words count in English, from zero to one hundred. A phrase that
means a number outside that range ("two hundred", "one hundred and five", "5,000") counts as
nothing at all, so that a part of it is never mistaken for the whole. And two words are only ever
read as ONE number when nothing but white space or a hyphen stands between them: "twenty. Three
lamps" and "twenty and three" say twenty and three, never twenty-three.

POLICY HASH. A confirmation takes time: the person walks to the button. The server then resolves
and evaluates the request AGAIN and compares hashes; a label added, an entity moved, a reach
edited or policy.yaml reloaded in between makes them differ, and the action is refused as
`policy_changed`. So the hash covers what a decision READS (the policy serial, the client's
reach, what the registry says about each target) and what it PRODUCES (the tier and the exact
calls, clamped data included), and nothing that differs between a call and its retry: no proof,
no decision id, no request id, no idempotency key. None of those is even a parameter.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterator, Mapping, Sequence
from types import MappingProxyType

from haso_house.domain import (
    KEY_ALONE_MAX_ENTITIES,
    WITNESS_MAX_ENTITIES,
    ActionKind,
    Client,
    Entity,
    EntityRef,
    JsonValue,
    NumericClamp,
    PolicyHash,
    ServiceCall,
    Tier,
    ValueAdjustment,
)
from haso_house.service_table import finite_number


def tier_for_count(count: int) -> Tier | None:
    """Return the lowest tier for a call touching `count` resolved entities; None when none exists.

    Count EVERY entity the selector resolved to: trimming a list to fit a limit would turn
    "refused" (`too_many_targets`) into "did something else than asked".
    """
    if count < 1 or count > WITNESS_MAX_ENTITIES:
        return None
    return Tier.KEY_ALONE if count <= KEY_ALONE_MAX_ENTITIES else Tier.WITNESS


def stated_by_user(value: float, transcript: str) -> bool:
    """Whether the person said the number `value` in this turn, judged from the transcript alone.

    Never raises, and never finds a number that is not in the transcript: when in doubt the
    answer is False, which only ever means the LOWER of a clamp's two maxima applies.
    """
    asked = finite_number(value)
    if asked is None:
        return False
    return any(
        math.isclose(found, asked, rel_tol=0.0, abs_tol=_TOLERANCE)
        for found in _numbers_in(transcript)
    )


def clamp_for(
    kind: ActionKind, entity: Entity, clamps: Sequence[NumericClamp]
) -> NumericClamp | None:
    """Return the clamp that bounds `kind` on `entity`, or None when the owner configured none.

    A clamp pinned to the entity (by its rename-proof reference) wins over a general one of the
    same kind; among equals the first in the document wins. None is not "unbounded": for a
    volume or a set-point the policy engine answers a missing clamp with the WITNESS tier.
    """
    applicable = [
        clamp for clamp in clamps if clamp.kind == kind and clamp.entity in (None, entity.ref)
    ]
    pinned = next((clamp for clamp in applicable if clamp.entity is not None), None)
    return pinned or next(iter(applicable), None)


def apply_clamp(
    value: float, clamp: NumericClamp, transcript: str
) -> tuple[float, ValueAdjustment | None]:
    """Bring `value` inside `clamp` and report the change, if there was one.

    The ceiling is `clamp.maximum`, or `clamp.stated_maximum` when there is one AND the server
    finds `value` in the transcript. Bounds and value are in the unit of the ACTION's value
    (percent for a volume), so clamp first and convert to service data afterwards.

    A value that is not a finite number (NaN, an infinity, an integer too large for a float, a
    flag, text) cannot be ordered against a bound. It is handed back untouched and unreported on
    purpose: the service table refuses it (`plan_service` answers None), an adjustment must never
    carry a NaN into an envelope, and a "35" that became 35.0 here would pass that refusal.
    """
    requested = finite_number(value)
    if requested is None:
        return value, None
    ceiling = clamp.maximum
    if clamp.stated_maximum is not None and stated_by_user(requested, transcript):
        ceiling = clamp.stated_maximum
    applied = min(max(requested, clamp.minimum), ceiling)
    if applied == requested:
        return applied, None
    return applied, ValueAdjustment(clamp.clamp_id, requested=requested, applied=applied)


_TOKEN = re.compile(r"(?<![\w.,:])[-\N{MINUS SIGN}]?\d+(?:[.,]\d{1,2})?(?![.,:]?\d)|[^\W\d_]+")
"""One number written in digits, or one word.

A number may carry a sign and one or two decimals after a point or a comma. It may not start
inside a word or another number, so `23` is not found in `123`, `a23`, `1.2.23` or the time
`23:00`. Three digits after a separator could be thousands as well as decimals, so such a number
is not read at all.
"""

_MINUS_SIGN = "\N{MINUS SIGN}"

_SMALL_WORDS = (
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
    "nineteen",
)  # fmt: skip
_TENS_WORDS = ("twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")

_SMALL: Mapping[str, int] = MappingProxyType(
    {word: number for number, word in enumerate(_SMALL_WORDS)}
)
_TENS: Mapping[str, int] = MappingProxyType(
    {word: 20 + 10 * index for index, word in enumerate(_TENS_WORDS)}
)
_HUNDRED = "hundred"
_ONE_HUNDRED = 100.0
_HUNDRED_PHRASES = frozenset({(_HUNDRED,), ("one", _HUNDRED)})
_BEYOND = frozenset({"thousand", "million", "billion"})
_AND = "and"
_POINT = "point"
_HYPHEN = "-"
_MINUS_WORDS = frozenset({"minus", "negative"})
_LAST_DIGIT = 9
_TOLERANCE = 1e-9


def _numbers_in(transcript: str) -> Iterator[float]:
    for words in _stretches(transcript.casefold()):
        for run, negative in _runs(words):
            values = _run_values(run)
            if negative and values:
                values[0] = -abs(values[0])
            yield from values


def _stretches(text: str) -> Iterator[list[str]]:
    """Yield the tokens of each stretch of text that only white space or one hyphen interrupts.

    Anything else between two tokens (a full stop, a comma, a quote, digits that are no number)
    ends the stretch. Number words are joined inside a stretch and never across two of them.
    """
    stretch: list[str] = []
    end = 0
    for match in _TOKEN.finditer(text):
        gap = text[end : match.start()]
        if stretch and gap != _HYPHEN and gap.strip():
            yield stretch
            stretch = []
        stretch.append(match.group())
        end = match.end()
    if stretch:
        yield stretch


def _is_numeric(token: str) -> bool:
    # A number written in digits ends in a decimal digit; a word never does.
    written = token[-1].isdecimal()
    return written or token in _SMALL or token in _TENS or token == _HUNDRED or token in _BEYOND


def _runs(words: Sequence[str]) -> Iterator[tuple[list[str], bool]]:
    """Yield each unbroken phrase of number tokens, and whether "minus" came right before it.

    "point" belongs to a phrase when a number follows it. "and" belongs to one only between
    "hundred" and a number, so that "one hundred and five" is read as one phrase (and dropped).
    Every other "and" ends the phrase: "twenty and three" says twenty and three.
    """
    run: list[str] = []
    negative = False
    for index, word in enumerate(words):
        followed = index + 1 < len(words) and _is_numeric(words[index + 1])
        joins = word == _POINT or (word == _AND and run[-1:] == [_HUNDRED])
        if _is_numeric(word) or (joins and followed):
            if not run:
                negative = index > 0 and words[index - 1] in _MINUS_WORDS
            run.append(word)
        elif run:
            yield run, negative
            run = []
    if run:
        yield run, negative


def _run_values(run: Sequence[str]) -> list[float]:
    """The numbers one phrase states. A phrase this module cannot read in full states none."""
    if _BEYOND.intersection(run):
        return []
    if _HUNDRED in run:
        return [_ONE_HUNDRED] if tuple(run) in _HUNDRED_PHRASES else []
    if _POINT in run:
        decimal = _spelled_decimal(run)
        return [] if decimal is None else [decimal]
    return _whole_numbers(run)


def _whole_numbers(words: Sequence[str]) -> list[float]:
    values: list[float] = []
    index = 0
    while index < len(words):
        tens = _TENS.get(words[index])
        unit = _SMALL.get(words[index + 1]) if index + 1 < len(words) else None
        if tens is not None and unit is not None and 0 < unit <= _LAST_DIGIT:
            values.append(float(tens + unit))
            index += 2
        else:
            values.append(_value_of(words[index]))
            index += 1
    return values


def _value_of(token: str) -> float:
    if token in _SMALL:
        return float(_SMALL[token])
    if token in _TENS:
        return float(_TENS[token])
    # `float` reads the decimal digits of every script, which is what makes digits work "in any
    # language" without a table per language.
    return float(token.replace(",", ".").replace(_MINUS_SIGN, "-"))


def _spelled_decimal(words: Sequence[str]) -> float | None:
    """Read "twenty one point five". Only a phrase spelled entirely in words is understood."""
    point = words.index(_POINT)
    before, after = words[:point], words[point + 1 :]
    spelled = all(word in _SMALL or word in _TENS for word in before)
    whole = _whole_numbers(before) if spelled else []
    digits = [_SMALL[word] for word in after if _SMALL.get(word, _LAST_DIGIT + 1) <= _LAST_DIGIT]
    if len(whole) != 1 or len(digits) != len(after):
        return None
    return float(f"{int(whole[0])}.{''.join(str(digit) for digit in digits)}")


_FORMAT = 1
"""Raised whenever the material below changes shape, so that old and new hashes never collide."""


def policy_hash(
    document_serial: int,
    client: Client,
    entities: Sequence[Entity],
    tier: Tier,
    calls: Sequence[ServiceCall],
) -> PolicyHash:
    """Return the hash a confirmation is bound to: SHA-256 over canonical JSON.

    The order of `entities`, of `calls` and of the targets inside a call does not matter, because
    a resolver may list the same entities in another order on the second pass; every value does.
    """
    material: dict[str, JsonValue] = {
        "format": _FORMAT,
        "serial": document_serial,
        "client": _client_material(client),
        "entities": sorted(_canonical(_entity_material(entity)) for entity in entities),
        "tier": tier.value,
        "calls": sorted(_canonical(_call_material(call)) for call in calls),
    }
    return PolicyHash(hashlib.sha256(_canonical(material).encode("utf-8")).hexdigest())


def _canonical(value: JsonValue) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _ref_material(ref: EntityRef | None) -> JsonValue:
    return None if ref is None else [ref.domain, ref.platform, ref.unique_id]


def _client_material(client: Client) -> JsonValue:
    # Everything about the caller a decision can depend on. Rate limits and the fast-path anchor
    # are left out: neither changes what a request is allowed to do.
    return {
        "id": client.client_id,
        "kind": client.kind.value,
        "scopes": sorted(scope.value for scope in client.scopes),
        "area": client.area,
        "suspended": client.suspended,
        "key_alone_areas": sorted(client.key_alone.areas),
        "key_alone_shared": sorted(
            _canonical(_ref_material(ref)) for ref in client.key_alone.shared
        ),
        "witness_areas": sorted(client.witness_scope.areas),
        "witness_labels": sorted(client.witness_scope.labels),
        "witness_pin": _ref_material(client.witness_pin),
    }


def _entity_material(entity: Entity) -> JsonValue:
    # What scope, tier and the NEVER list read. The device class is here because a cover that
    # loses its class becomes an entry cover. Names, aliases and features decide nothing.
    return {
        "id": entity.entity_id,
        "ref": _ref_material(entity.ref),
        "area": entity.area_id,
        "labels": sorted(entity.labels),
        "device_class": entity.device_class,
    }


def _call_material(call: ServiceCall) -> JsonValue:
    return {
        "service": call.service.dotted,
        "targets": sorted(call.entity_ids),
        "data": {key: _plain(value) for key, value in call.data.items()},
    }


def _plain(value: JsonValue) -> JsonValue:
    # 21 and 21.0 are the same set-point, and must not look like a changed decision.
    if isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    return value
