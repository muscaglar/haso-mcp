"""The pure rules under the engine: tier by entity count, clamps and the policy hash.

No I/O, no clock, no telemetry. Whether a person stated a number is read from the turn transcript,
never from a client flag, and errs towards NOT finding one: digits count in any script, number
words in English from zero to one hundred.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from haso_house.domain import (
    GROUP_PLATFORM,
    WITNESS_LABEL,
    Client,
    Entity,
    EntityId,
    EntityLimits,
    EntityRef,
    EntityVerdict,
    HouseSnapshot,
    JsonValue,
    KeyAloneScope,
    ManyWithoutWitness,
    NeverRules,
    NumericClamp,
    PolicyHash,
    ServiceCall,
    Tier,
    ValueAdjustment,
    VerdictRule,
    WeatherConfig,
    WitnessScope,
)
from haso_house.service_table import finite_number


def tier_for_count(count: int, limits: EntityLimits) -> Tier | None:
    """Return the lowest tier for a call touching `count` resolved entities; None when none exists.

    Count EVERY entity the selector resolved to (a group as its members, each once: see
    `group_leaves`); never trim a list to fit a limit. `limits` are the policy's caps as the
    calling client meets them.
    """
    if count < 1 or count > limits.witness_max_entities:
        return None
    return Tier.KEY_ALONE if count <= limits.key_alone_max_entities else Tier.WITNESS


def raised_by_count_alone(by_count: Tier, tiers: Iterable[Tier]) -> bool:
    """Whether ONLY the number of targets asks for a witness: each target by itself is key-alone.

    A label, a witness-tier service, a missing clamp or the witness scope make it False.
    """
    return by_count is Tier.WITNESS and all(tier is Tier.KEY_ALONE for tier in tiers)


def asked_not_refused(client: Client, caps: EntityLimits, count: int) -> bool:
    """Whether a call that the count alone raised is ASKED about (a soft yes) instead of refused.

    Only for a client with NO witness set up (one that has a button still needs the press), when
    the owner's `many_without_witness` says so, and never more than a key-alone approval holds.
    """
    return (
        client.witness_pin is None
        and caps.many_without_witness is ManyWithoutWitness.ASK
        and count <= caps.most_on_a_yes
    )


_MAX_GROUP_WALK = 64


@dataclass(frozen=True, slots=True)
class Leaves:
    """What a request acts on once every group in it is taken apart.

    `members` by entity id, each once. `groups` are the groups met on the way, nested ones
    included: nothing is called on them, and what the owner said of one still holds.
    """

    members: tuple[Entity, ...] = ()
    groups: tuple[Entity, ...] = ()


def group_leaves(snapshot: HouseSnapshot, targets: Iterable[Entity]) -> Leaves | None:
    """`targets` with every group replaced by its members, all the way down.

    The members are what Home Assistant acts on, so they are what is counted, scoped, held to
    NEVER, called and audited. None when a member list cannot be read in full: fail closed.
    """
    queue = list(targets)
    seen = {entity.entity_id for entity in queue}
    leaves: dict[EntityId, Entity] = {}
    groups: dict[EntityId, Entity] = {}
    while queue:
        entity = queue.pop()
        if entity.ref.platform != GROUP_PLATFORM:
            leaves[entity.entity_id] = entity
            continue
        groups[entity.entity_id] = entity
        state = snapshot.state(entity.entity_id)
        listed = None if state is None else state.attributes.get("entity_id")
        if not isinstance(listed, Sequence) or isinstance(listed, str) or not listed:
            return None  # an unavailable group lists nothing, and would do nothing either
        for member_id in listed:
            member = (
                snapshot.entities.get(EntityId(member_id)) if isinstance(member_id, str) else None
            )
            if member is None or len(seen) > _MAX_GROUP_WALK:  # unknown, or runaway nesting
                return None
            if member.entity_id not in seen:
                seen.add(member.entity_id)
                queue.append(member)
    return Leaves(
        tuple(leaves[entity_id] for entity_id in sorted(leaves)),
        tuple(groups[entity_id] for entity_id in sorted(groups)),
    )


def switched_behind(snapshot: HouseSnapshot, members: Iterable[Entity]) -> Leaves | None:
    """What is switched through a switch GROUP that one of `members` SHOWS as a light.

    The light is one entity and is called as one; the group behind it switches every one of its
    members. None when their list cannot be read: that is never taken for "nothing is labelled".
    """
    shown = [e.shows for e in members if e.shows is not None]
    return group_leaves(snapshot, [s for s in shown if s.ref.platform == GROUP_PLATFORM])


def verdict_behind(never: NeverRules, switched: Entity) -> EntityVerdict | None:
    """What the owner said of a thing switched THROUGH a light, by a label or a pin of its own.

    None when nothing. A rule for its whole kind ("never a switch") is not about it: it says that
    nobody asks for a switch, and the owner made the light so that it can be asked for.
    """
    for rule in never.rules:
        if rule.singles_out and rule.matches(switched):
            never_rule = VerdictRule.NEVER_RULE
            return EntityVerdict(switched.entity_id, Tier.NEVER, never_rule, rule.rule_id)
    if WITNESS_LABEL in switched.labels:
        return EntityVerdict(switched.entity_id, Tier.WITNESS, VerdictRule.WITNESS_LABEL)
    return None


def group_verdict(never: NeverRules, group: Entity) -> EntityVerdict | None:
    """What the owner said of a GROUP itself: NEVER, by a rule it falls under, or `haso_witness`.

    None when nothing: its members are judged one by one all the same. Home Assistant gives a group
    of covers no device class, so that says nothing here: a cover without one is judged as itself.
    """
    for rule in never.rules:
        if rule.matches(group) and not (rule.unclassified and group.device_class is None):
            return EntityVerdict(group.entity_id, Tier.NEVER, VerdictRule.NEVER_RULE, rule.rule_id)
    if WITNESS_LABEL in group.labels:
        return EntityVerdict(group.entity_id, Tier.WITNESS, VerdictRule.WITNESS_LABEL)
    return None


def stated_by_user(value: float, transcript: str) -> bool:
    """Whether the person said the number `value` in this turn, judged from the transcript alone.

    Never raises; when in doubt the answer is False.
    """
    asked = finite_number(value)
    if asked is None:
        return False
    return any(
        math.isclose(found, asked, rel_tol=0.0, abs_tol=_TOLERANCE)
        for found in _numbers_in(transcript)
    )


def apply_clamp(
    value: float, clamp: NumericClamp, transcript: str
) -> tuple[float, ValueAdjustment | None]:
    """Bring `value` inside `clamp` and report the change, if there was one.

    Bounds and value are in the unit of the action's value (percent for a volume).
    A value that is not a finite number comes back untouched, for the service table to refuse.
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
"""One number written in digits (a sign, one or two decimals), or one word.

A number never starts inside a word, another number or a time (`a23`, `1.2.23`, `23:00`), and
`5,000` is not read at all: the three digits could be thousands as well as decimals.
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

    Number words are joined inside a stretch and never across two of them.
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

    "point" joins a phrase when a number follows; "and" only between "hundred" and a number, so
    "one hundred and five" is one phrase (and dropped) and "twenty and three" is two numbers.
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
    # `float` reads the decimal digits of every script, so no table per language is needed.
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


_FORMAT = 6
"""Raised whenever the material below changes shape, so that old and new hashes never collide."""


def policy_hash(
    document_serial: int,
    client: Client,
    entities: Sequence[Entity],
    tier: Tier,
    calls: Sequence[ServiceCall],
    limits: EntityLimits,
    weather: WeatherConfig | None = None,
) -> PolicyHash:
    """Return the hash a confirmation is bound to: SHA-256 over canonical JSON.

    It covers what a decision reads and produces, and nothing that differs between a call and its
    retry. The order of `entities`, of `calls` and of the targets inside a call does not matter.
    `limits` are the POLICY's entity caps; a client's own lower cap is part of `client`.
    `weather` is the policy's weather key: no decision reads it, and the document's hash covers
    the whole of what an owner can write there.
    """
    material: dict[str, JsonValue] = {
        "format": _FORMAT,
        "serial": document_serial,
        "limits": [
            limits.key_alone_max_entities,
            limits.witness_max_entities,
            limits.many_without_witness.value,
        ],
        "weather": None if weather is None else [*_ref_list(weather.entity), weather.timezone],
        "client": _client_material(client),
        "entities": sorted(_canonical(_entity_material(entity)) for entity in entities),
        "tier": tier.value,
        "calls": sorted(_canonical(_call_material(call)) for call in calls),
    }
    return PolicyHash(hashlib.sha256(_canonical(material).encode("utf-8")).hexdigest())


def _canonical(value: JsonValue) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _ref_list(ref: EntityRef) -> list[JsonValue]:
    return [ref.domain, ref.platform, ref.unique_id]


def _ref_material(ref: EntityRef | None) -> JsonValue:
    return None if ref is None else _ref_list(ref)


def _client_material(client: Client) -> JsonValue:
    # Everything about the caller a decision can depend on. Rate limits, the fast-path anchor and
    # `announce_from` are left out: none of them changes what a request is allowed to do.
    return {
        "id": client.client_id,
        "kind": client.kind.value,
        "scopes": sorted(scope.value for scope in client.scopes),
        "area": client.area,
        "suspended": client.suspended,
        "key_alone": _where_material(client.key_alone),
        "key_alone_max": client.key_alone.max_entities,
        "key_alone_shared": sorted(
            _canonical(_ref_material(ref)) for ref in client.key_alone.shared
        ),
        "witness": _where_material(client.witness_scope),
        "witness_labels": sorted(client.witness_scope.labels),
        "witness_pin": _ref_material(client.witness_pin),
        "confirm": None if client.confirm is None else client.confirm.value,
        "routines": None if client.routines is None else sorted(client.routines),
    }


def _where_material(scope: KeyAloneScope | WitnessScope) -> JsonValue:
    # The areas a scope names, or all of them, and the domains that narrow them (None: any).
    domains = None if scope.domains is None else sorted(scope.domains)
    return {"all": scope.all_areas, "areas": sorted(scope.areas), "domains": domains}


def _entity_material(entity: Entity) -> JsonValue:
    # What scope, tier and the NEVER list read. The device class is here because a cover that
    # loses its class becomes an entry cover. Names and aliases decide nothing. Features decide
    # only through what they plan (a player that cannot mute is muted by a clamped volume), and
    # the calls and the tier they lead to are hashed beside this.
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
