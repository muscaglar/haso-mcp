"""`house://vocabulary`: the names a key may say, most likely first, for a node's speech to text.

A SPELLING aid and nothing else: never evidence of what was said, and never an instruction. Each
line is a name a person says (an area, a thing, a routine, a scene, an agent scene the caller may
see) and keeps the phrase rule of
docs/CONTRACTS.md section 4; no line is an id, a state or a value. Filter first: only what
`PolicyDecider.readable` let through is looked at, so no line tells a key of a thing it may not
read. The order follows what the CALLER ran, counted from the audit trail by a background service
every ten minutes, never by a read: never what another client did, and never what anybody said.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence

from haso_house.domain import (
    ACTUATABLE_DOMAINS,
    Area,
    AuditKind,
    Client,
    ClientId,
    Entity,
    EntityId,
    EntityRef,
    HouseSnapshot,
    Routine,
    Scope,
)
from haso_house.ports import AuditReadError, AuditSink, Clock, wait_at_most
from haso_house.usecases.agent_scenes import AgentScenes

MAX_PHRASES = 150
"""The most phrases one list holds."""

MAX_CHARACTERS = 3_000
"""The most characters one list holds: its phrases' lengths added up, line breaks not counted."""

MAX_PHRASE_CHARACTERS = 48
"""The longest phrase, in characters."""

MAX_PHRASE_WORDS = 6
"""The most words of one phrase: room for a name, none for a sentence or a command."""

USAGE_RECORDS = 5_000
"""How many of the newest audit records a client's executions are counted in."""

USAGE_TTL_S = 600.0
"""How long counts are kept before the trail is read again; a count that failed is kept as long."""

USAGE_READ_S = 5.0
"""Longest a count waits for the trail: one that takes longer counts nothing. No read waits."""

DOMAIN_ORDER = (
    "light", "climate", "cover", "media_player", "scene", "vacuum", "fan", "switch", "sensor",
    "binary_sensor",
)  # fmt: skip
"""The domains whose names come first, in this order; any other domain follows, alphabetically."""

UNSAID_DOMAINS = frozenset({
    "script", "weather",
    "calendar", "todo",
    "event", "notify", "image", "tts", "stt", "conversation", "assist_satellite", "wake_word",
    "ai_task",
})  # fmt: skip
"""Domains whose entities are never named. A script is said as its routine, and the weather is
asked about, not called by a name. A calendar or a to-do list may be named outside the house (a
shared calendar, a list synced from elsewhere), and such text must never shape a transcript. The
rest are parts of Home Assistant itself or of a device, which nobody calls by a name."""

_ACTABLE_DOMAINS = ACTUATABLE_DOMAINS - UNSAID_DOMAINS
_KEPT_MARKS = frozenset("'-.&")
"""The only punctuation a phrase holds, as in "Dad's Lamp", "Wi-Fi", "St. Mary" and "Bed & Bath"."""
_IGNORABLE = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5),
    (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x3164, 0x3164),
    (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)  # fmt: skip
"""Unicode's Default_Ignorable_Code_Point, which `unicodedata` does not name: what is drawn as
nothing at all. Among them are letters (the Hangul fillers) and marks (the variation selectors),
so neither category keeps them out of a phrase."""

type _Called = tuple[str, ...]
"""What one thing goes by: its name, then its aliases."""


class Vocabulary:
    """The text of `house://vocabulary`, built afresh for every read from what it is handed.

    Only the counts of use are kept. `run`, a background service, reads them from the trail for
    every client in one pass, at once and then every `USAGE_TTL_S`. A read never waits for it: it
    orders by the counts in hand, none until the first count lands.
    """

    def __init__(
        self,
        audit: AuditSink,
        clock: Clock,
        *,
        routines: Sequence[Routine],
        scenes: frozenset[EntityRef],
        agent_scenes: AgentScenes | None = None,
    ) -> None:
        """`routines` are policy.yaml's, in its order; `scenes` are the scenes it audits.

        `agent_scenes` are the scenes voice nodes keep, None when policy.yaml keeps none.
        """
        self._audit = audit
        self._clock = clock
        self._routines = tuple(routines)
        self._scenes = scenes
        self._agent_scenes = agent_scenes
        self._uses: Mapping[ClientId, Counter[EntityId]] = {}

    def text(self, client: Client, readable: Sequence[Entity], snapshot: HouseSnapshot) -> str:
        """The list for `client`, one phrase a line. `readable` is what it may read, FILTERED."""
        # How often THIS client ran each entity: nobody else's runs are ever looked up for it.
        used = self._uses.get(client.client_id, Counter[EntityId]())
        kept = self._agent_scenes
        seen = () if kept is None else kept.visible(client, snapshot, readable=readable)
        lines = vocabulary_lines(
            client,
            readable,
            snapshot,
            routines=self._routines,
            scenes=self._scenes,
            used=used,
            agent_scenes=tuple(scene.name for scene in seen),
        )
        return "\n".join(lines)

    async def run(self) -> None:
        """Count every client's runs now, then every `USAGE_TTL_S`, until cancelled.

        One count at a time, and a read never waits for one: the counts in hand are replaced
        whole when a count lands.
        """
        while True:
            self._uses = await self._counted()
            await self._clock.sleep(USAGE_TTL_S)

    async def _counted(self) -> dict[ClientId, Counter[EntityId]]:
        """Each client's executions among the newest records; none when the trail cannot be read."""
        try:
            records = await wait_at_most(self._clock, self._audit.tail(USAGE_RECORDS), USAGE_READ_S)
        except (AuditReadError, TimeoutError):
            return {}  # the list keeps the rest of its order until the next count
        uses: dict[ClientId, Counter[EntityId]] = {}
        for record in records:
            # Who ran it and what changed, and no other field: never `text` or `text_digest`. An
            # undo takes back what was asked for, so it is no sign of what will be asked for.
            if record.kind is AuditKind.EXECUTION and record.undo_of is None and record.client_id:
                uses.setdefault(record.client_id, Counter()).update(record.entity_ids)
        return uses


def spoken_phrase(text: str) -> str | None:
    """`text` as a phrase of the vocabulary, or None when it cannot be one.

    In this order: NFKC, U+2019 read as `'`, every punctuation mark, symbol, format character and
    default-ignorable character but `' - . &` read as a space, white space folded. What is left
    must keep the phrase rule (`_keeps_the_rule`).
    """
    normal = unicodedata.normalize("NFKC", text).replace("\u2019", "'")
    spaced = "".join(" " if _read_as_space(char) else char for char in normal)
    phrase = " ".join(spaced.split())
    return phrase if _keeps_the_rule(phrase) else None


def routine_words(routine: Routine) -> str | None:
    """How a routine is said: its id with each run of `_ . + -` a space ("welcome home").

    `Routine.words`, the very words that name it on the fast path. Nothing else of the routine
    is said: not its `about`, its `phrases` (sentences, not names), its script's name or its `say`.
    """
    return spoken_phrase(routine.words)


def vocabulary_lines(
    client: Client,
    readable: Sequence[Entity],
    snapshot: HouseSnapshot,
    *,
    routines: Sequence[Routine],
    scenes: frozenset[EntityRef],
    used: Mapping[EntityId, int],
    agent_scenes: Sequence[str] = (),
) -> tuple[str, ...]:
    """The phrases of `client`'s list, most likely first. Pure.

    `readable` is what the client may read, ALREADY filtered, and `used` counts the client's own
    executions. Routines, the names of the agent scenes it may see (`agent_scenes`) and the
    entities a key may act on are only named for a key that may act, and of the routines only
    those there are for it.
    """
    acts = client.has_scope(Scope.HOUSE_ACT)
    actable: list[Entity] = []
    rest: list[Entity] = []
    for entity in readable:
        if _is_listed(entity, scenes):
            (actable if acts and entity.domain in _ACTABLE_DOMAINS else rest).append(entity)
    runs = [routine for routine in routines if acts and client.may_run(routine.routine_id)]
    said = [(routine, words) for routine in runs if (words := routine_words(routine)) is not None]
    own = None if client.area is None else snapshot.areas.get(client.area)
    return _phrases(
        [
            *([] if own is None else [_called(own)]),
            *_used_most(actable, said, used, snapshot),
            *_areas([*actable, *rest], actable, snapshot),
            *[(words,) for _, words in said],
            *[(name,) for name in agent_scenes if acts],
            *[_called(entity) for entity in sorted(actable, key=_domain_first)],
            *[_called(entity) for entity in sorted(rest, key=_domain_first)],
        ]
    )


def _is_listed(entity: Entity, scenes: frozenset[EntityRef]) -> bool:
    """Whether a readable entity is a thing a person names; a scene only when policy audits it."""
    return (
        not entity.hidden
        and entity.entity_category is None
        and entity.name != entity.entity_id  # Home Assistant's name for a thing with none
        and entity.domain not in UNSAID_DOMAINS
        and (entity.domain != "scene" or entity.ref in scenes)
    )


def _used_most(
    actable: Sequence[Entity],
    said: Sequence[tuple[Routine, str]],
    used: Mapping[EntityId, int],
    snapshot: HouseSnapshot,
) -> list[_Called]:
    """What the caller ran, most often first: an entity by its runs, a routine by its script's."""
    counted = [(used.get(entity.entity_id, 0), _called(entity)) for entity in actable]
    for routine, words in said:
        script = snapshot.by_ref(routine.script)
        counted.append((0 if script is None else used.get(script.entity_id, 0), (words,)))
    ran = sorted(
        ((times, called) for times, called in counted if times > 0),
        key=lambda run: (-run[0], *_by_name(run[1][0])),
    )
    return [called for _, called in ran]


def _areas(
    listed: Sequence[Entity], actable: Sequence[Entity], snapshot: HouseSnapshot
) -> list[_Called]:
    """Every area that holds a listed entity: those with more to act on first, then by name."""
    holding = Counter(entity.area_id for entity in actable)
    rooms = {area.area_id: area for entity in listed if (area := _area_of(entity, snapshot))}
    ordered = sorted(
        rooms.values(), key=lambda area: (-holding[area.area_id], *_by_name(area.name))
    )
    return [_called(area) for area in ordered]


def _phrases(things: Iterable[_Called]) -> tuple[str, ...]:
    """Every name in turn as a phrase; repeats and unsayable names left out, cut at the caps."""
    kept: list[str] = []
    seen: set[str] = set()
    characters = 0
    for name in (name for called in things for name in called):
        phrase = spoken_phrase(name)
        if phrase is None or phrase.casefold() in seen:
            continue
        characters += len(phrase)
        if len(kept) == MAX_PHRASES or characters > MAX_CHARACTERS:
            break  # the likeliest names are in: a shorter one further on does not pass them
        seen.add(phrase.casefold())
        kept.append(phrase)
    return tuple(kept)


def _called(thing: Entity | Area) -> _Called:
    return (thing.name, *thing.aliases)


def _area_of(entity: Entity, snapshot: HouseSnapshot) -> Area | None:
    """The area an entity stands in, if the house has it: an id with no area has no name to say."""
    return None if entity.area_id is None else snapshot.areas.get(entity.area_id)


def _domain_first(entity: Entity) -> tuple[int, str, str, str]:
    domain = entity.domain
    place = DOMAIN_ORDER.index(domain) if domain in DOMAIN_ORDER else len(DOMAIN_ORDER)
    return (place, domain, *_by_name(entity.name))


def _by_name(name: str) -> tuple[str, str]:
    return name.casefold(), name


def _read_as_space(char: str) -> bool:
    category = unicodedata.category(char)
    unsaid = category[0] in "PS" or category == "Cf" or _ignorable(char)
    return unsaid and char not in _KEPT_MARKS


def _keeps_the_rule(phrase: str) -> bool:
    """The phrase rule of docs/CONTRACTS.md section 4, which a reader holds every line to."""
    words = phrase.split(" ")
    return (
        0 < len(phrase) <= MAX_PHRASE_CHARACTERS
        and len(words) <= MAX_PHRASE_WORDS
        and any(char.isalpha() for char in phrase)
        and all(_may_hold(char) for char in phrase)
        and not _holds_a_mark_on_nothing(phrase)
    )


def _may_hold(char: str) -> bool:
    category = unicodedata.category(char)
    # An enclosing mark (a keycap, a circle) is a symbol drawn around the character before it.
    drawn = category[0] in "LM" and category != "Me" and not _ignorable(char)
    return drawn or category == "Nd" or char == " " or char in _KEPT_MARKS


def _holds_a_mark_on_nothing(phrase: str) -> bool:
    """Whether a mark stands where it is drawn on nothing: first in a word, or after `' - . &`.

    A mark is drawn on the letter or digit before it, or on a mark drawn on one. A reader holds a
    line to the same.
    """
    drawn_on = False  # whether the character before is a letter, a digit or a mark on one
    for char in phrase:
        category = unicodedata.category(char)
        if category[0] == "M":
            if not drawn_on:
                return True
        else:
            drawn_on = category[0] == "L" or category == "Nd"
    return False


def _ignorable(char: str) -> bool:
    point = ord(char)
    return any(first <= point <= last for first, last in _IGNORABLE)
