"""The owner's rules as data: the NEVER list and the policy document (clamps, routines, audits)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from types import MappingProxyType

from haso_house.domain.actions import (
    DEFAULT_KEY_ALONE_MAX_ENTITIES,
    DEFAULT_WITNESS_MAX_ENTITIES,
    HARD_KEY_ALONE_MAX_ENTITIES,
    HARD_WITNESS_MAX_ENTITIES,
    NumericClamp,
)
from haso_house.domain.calls import EntryPoint, door_refusal
from haso_house.domain.challenges import DEFAULT_CHALLENGE_TTL_S, MAX_CHALLENGE_TTL_S
from haso_house.domain.clients import Client
from haso_house.domain.entities import Entity, EntityRef
from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import LabelId, RoutineId
from haso_house.domain.location import LocationConfig
from haso_house.domain.services import HouseService
from haso_house.domain.spoken import SpokenConfig
from haso_house.domain.weather import WeatherConfig

# ------------------------------------------------------------------------------------------------
# The NEVER list: what no client, operators included, can ever actuate.
#
# The policy engine and the lowest actuation layer both call `NeverRules.match` on the same
# object, which is why rule data and matching live here, below both. Rules are keyed by what
# survives a rename, never by entity id.
# ------------------------------------------------------------------------------------------------

CRITICAL_LABEL = LabelId("critical_power")
"""Entities carrying this label are NEVER actuated (the plug the server itself runs from)."""

NEVER_SERVICE_DOMAINS = frozenset(
    {
        "alarm_control_panel",
        "automation",
        "backup",
        "button",
        "camera",
        "device_tracker",
        "hassio",
        "homeassistant",
        "lock",
        "matter",
        "mqtt",
        "python_script",
        "rest_command",
        "shell_command",
        "siren",
        "update",
        "valve",
        "zha",
        "zwave_js",
    }
)
"""Service domains the actuation path must never emit.

None appears in `HouseService`, so they are unrepresentable; a test keeps the sets disjoint.
"""


@dataclass(frozen=True, slots=True)
class NeverRule:
    """One entry of the NEVER list. An entity matches when EVERY given criterion holds.

    Attributes:
        rule_id: Stable name, shown in audit records and in `policy_explain`.
        unclassified: Also match an entity with NO device class, so the rule fails closed.
        unique_id: Requires `platform`; together they pin one entity through renames.

    Raises:
        InvalidValueError: No criterion, a unique id without its platform, or `unclassified`
            without device classes.
    """

    rule_id: str
    domain: str | None = None
    device_classes: frozenset[str] = frozenset()
    unclassified: bool = False
    label: LabelId | None = None
    platform: str | None = None
    unique_id: str | None = None

    def __post_init__(self) -> None:
        if not (self.domain or self.device_classes or self.label or self.platform):
            raise InvalidValueError(f"never rule {self.rule_id!r} would match every entity")
        if self.unique_id is not None and self.platform is None:
            raise InvalidValueError(f"never rule {self.rule_id!r}: unique_id needs a platform")
        if self.unclassified and not self.device_classes:
            raise InvalidValueError(f"never rule {self.rule_id!r}: unclassified needs classes")

    @property
    def singles_out(self) -> bool:
        """Whether the rule is about particular things (a label, a platform), not a whole kind."""
        return self.label is not None or self.platform is not None

    def matches(self, entity: Entity) -> bool:
        """Whether `entity` falls under this rule, or the switch it shows does.

        For that switch only a rule that `singles_out`: "never a switch" does not mean the lamp on
        a plug that the owner made a light, and a pin of that plug does.
        """
        return self._fits(entity) or (
            entity.shows is not None and self.singles_out and self._fits(entity.shows)
        )

    def _fits(self, entity: Entity) -> bool:
        return (
            (self.domain is None or entity.domain == self.domain)
            and self._matches_device_class(entity.device_class)
            and (self.label is None or self.label in entity.labels)
            and (self.platform is None or entity.ref.platform == self.platform)
            and (self.unique_id is None or entity.ref.unique_id == self.unique_id)
        )

    def _matches_device_class(self, device_class: str | None) -> bool:
        if not self.device_classes:
            return True
        return device_class in self.device_classes or (self.unclassified and device_class is None)


BUILT_IN_NEVER: tuple[NeverRule, ...] = (
    NeverRule("builtin.lock", domain="lock"),
    NeverRule("builtin.alarm_panel", domain="alarm_control_panel"),
    NeverRule(
        "builtin.entry_cover",
        domain="cover",
        device_classes=frozenset({"garage", "door", "gate"}),
        unclassified=True,
    ),
    NeverRule("builtin.camera", domain="camera"),
    NeverRule("builtin.device_tracker", domain="device_tracker"),
    NeverRule("builtin.person", domain="person"),
    NeverRule("builtin.siren", domain="siren"),
    NeverRule("builtin.valve", domain="valve"),
    NeverRule("builtin.button", domain="button"),
    NeverRule("builtin.automation", domain="automation"),
    NeverRule("builtin.update", domain="update"),
    NeverRule("builtin.critical_power", label=CRITICAL_LABEL),
)
"""The hard-coded part of the NEVER list. policy.yaml can add rules; nothing can remove these.

`builtin.entry_cover` fails closed: a cover with NO device class counts as a way into the house.
"""


@dataclass(frozen=True, slots=True)
class NeverRules:
    """The complete NEVER list: the built-in rules followed by the policy document's additions.

    Build it with `NeverRules.with_additions`; the plain constructor adds no built-in rules.
    """

    rules: tuple[NeverRule, ...]

    @classmethod
    def with_additions(cls, additions: tuple[NeverRule, ...] = ()) -> NeverRules:
        """Return the built-in rules plus `additions`. The built-in rules always come first."""
        return cls(BUILT_IN_NEVER + additions)

    def match(self, entity: Entity) -> NeverRule | None:
        """Return the first rule `entity` falls under, or None when it may be considered."""
        return next((rule for rule in self.rules if rule.matches(entity)), None)


# ------------------------------------------------------------------------------------------------
# The policy document: the owner's rules, as data.
# ------------------------------------------------------------------------------------------------

_S = HouseService

KEY_ALONE_SERVICES = frozenset(
    {
        _S.LIGHT_TURN_ON,
        _S.LIGHT_TURN_OFF,
        _S.SCENE_TURN_ON,
        _S.MEDIA_PLAY,
        _S.MEDIA_PAUSE,
        _S.MEDIA_STOP,
        _S.MEDIA_NEXT,
        _S.MEDIA_PREVIOUS,
        _S.MEDIA_VOLUME_SET,
        _S.MEDIA_VOLUME_MUTE,
        _S.CLIMATE_SET_TEMPERATURE,
    }
)
"""The reversible, bounded-harm services a key alone may ever reach. Not configurable.

`script.turn_on` joins only for a routine the policy document marks `key_alone`.
"""

CLAMPED_KEY_ALONE_SERVICES = frozenset({_S.MEDIA_VOLUME_SET, _S.CLIMATE_SET_TEMPERATURE})
"""Key-alone services whose number is bounded only by a clamp of policy.yaml.

With NO applicable clamp such a call needs a witness, so an empty policy file is safe. A light's
colour temperature is such a number too, inside `light.turn_on`: `set_color_temp` bounds it.
"""

WITNESS_LABEL = LabelId("haso_witness")
"""Entities carrying this label always need a witness, whatever their domain or area."""


MAX_ROUTINES = 40
"""The most routines one policy declares. `run_routine` names every one of them to a model, so
its description, schema included, stays under the length docs/CONTRACTS.md section 3.1 promises
even with the longest ids and `about` lines."""

HARD_MAX_AGENT_SCENES = 40
"""The most agent scenes any policy.yaml may let the server keep: `run_scene` names each one to
a model, so its description stays bounded as `run_routine`'s does."""

MAX_ROUTINE_ABOUT_LENGTH = 100
"""The most characters of a routine's `about`, the line `run_routine` shows beside its id, and of
its `ask`, the question a person hears before every run."""

MAX_ROUTINE_PHRASES = 8
"""The most `phrases` one routine has: sentences that name it, besides its id said as words."""

MAX_ROUTINE_PHRASE_LENGTH = 60
"""The most characters of one phrase."""

_ID_JOINS = re.compile(r"[_.+-]+")
"""What joins the words of a routine id: each run of them is said as one space."""


def is_one_line(text: str, most: int) -> bool:
    """Whether `text` is ONE printable line of 1 to `most` characters, in any script.

    Every character is printable as `str.isprintable` has it (a letter, mark, number, punctuation
    mark or symbol) or a space of any width (a no-break space, an ideographic one). Nothing else:
    no line break of any kind, no tab or other control character, no format character (a
    zero-width joiner, a direction mark) and no private-use, surrogate or unassigned code point.
    """
    return 0 < len(text) <= most and all(
        char.isprintable() or unicodedata.category(char) == "Zs" for char in text
    )


def is_routine_phrase(text: str) -> bool:
    """Whether `text` may be one of a routine's `phrases`.

    ONE printable line (`is_one_line`) of 1 to `MAX_ROUTINE_PHRASE_LENGTH` characters that holds
    a letter or a digit, so that something is left of it once `routine_key` has dropped the rest.
    """
    return is_one_line(text, MAX_ROUTINE_PHRASE_LENGTH) and any(char.isalnum() for char in text)


def is_routine_question(text: str) -> bool:
    """Whether `text` may be a routine's `ask`: a line as an `about` is, with a word in it.

    ONE printable line (`is_one_line`) of 1 to `MAX_ROUTINE_ABOUT_LENGTH` characters that holds
    a letter or a digit. A client puts it to a person, and of spaces or punctuation alone it has
    nothing to say: the routine could then never run.
    """
    return is_one_line(text, MAX_ROUTINE_ABOUT_LENGTH) and any(char.isalnum() for char in text)


def routine_key(text: str) -> str:
    """What is compared when a sentence names a routine: `text` near enough to how it sounds.

    In this order: Unicode NFKC, case folded, U+2019 read as `'`, then every punctuation mark
    but `'` dropped and every space with it. "Goodnight.", "Good night!" and the id
    `good_night` said as words all leave `goodnight`. Punctuation and spaces alone leave nothing.
    """
    normal = unicodedata.normalize("NFKC", text).casefold().replace("\u2019", "'")
    return "".join(char for char in normal if not (char.isspace() or _is_punctuation(char)))


def _is_punctuation(char: str) -> bool:
    """Whether `char` is a punctuation mark (Unicode's categories P) other than `'`."""
    return char != "'" and unicodedata.category(char)[0] == "P"


@dataclass(frozen=True, slots=True)
class Routine:
    """A named whole-house routine: one audited script, by rename-proof reference.

    `key_alone` is True only for a routine that is safe with no witness; the default is WITNESS.
    `about` is the owner's own line on what the routine does: the description of `run_routine`
    shows it beside the id, and nothing else of the routine. `phrases` are sentences that name it
    on the fast path, besides its id said as words (`RoutineNames`). `ask` is the owner's question
    before EVERY run: it adds a confirmation in those words, and lowers no tier.

    Raises:
        InvalidValueError: An `about` that is not one printable line of at most
            `MAX_ROUTINE_ABOUT_LENGTH` characters, an `ask` that is not `is_routine_question`,
            more than `MAX_ROUTINE_PHRASES` phrases, or a phrase that is not `is_routine_phrase`.
    """

    routine_id: RoutineId
    script: EntityRef
    say: str
    key_alone: bool = False
    about: str | None = None
    phrases: tuple[str, ...] = ()
    ask: str | None = None

    def __post_init__(self) -> None:
        if self.about is not None and not is_one_line(self.about, MAX_ROUTINE_ABOUT_LENGTH):
            raise InvalidValueError(
                f"routine {self.routine_id!r}: about must be one printable line of at most "
                f"{MAX_ROUTINE_ABOUT_LENGTH} characters"
            )
        if self.ask is not None and not is_routine_question(self.ask):
            raise InvalidValueError(
                f"routine {self.routine_id!r}: ask must be one printable line of at most "
                f"{MAX_ROUTINE_ABOUT_LENGTH} characters with a letter or a digit"
            )
        phrases = self.phrases
        if len(phrases) > MAX_ROUTINE_PHRASES or not all(map(is_routine_phrase, phrases)):
            raise InvalidValueError(
                f"routine {self.routine_id!r}: at most {MAX_ROUTINE_PHRASES} phrases, each one "
                f"printable line of at most {MAX_ROUTINE_PHRASE_LENGTH} characters with a letter "
                "or a digit"
            )

    @property
    def words(self) -> str:
        """Its id as it is said: each run of `_ . + -` a space (`welcome_home`: "welcome home")."""
        return " ".join(_ID_JOINS.sub(" ", self.routine_id).split())

    @property
    def names(self) -> tuple[str, ...]:
        """Every sentence that names it, as written: its id's `words`, then its `phrases`."""
        return (self.words, *self.phrases)


@dataclass(frozen=True, slots=True)
class RoutineNames:
    """Which routine a sentence names WHOLE: by its id said as words, or by one of its phrases.

    A sentence and a name are compared by `routine_key`, so "Goodnight." names `good_night`.
    Build it with `RoutineNames.of`, which refuses a name two routines share; the plain
    constructor checks nothing.
    """

    by_key: Mapping[str, Routine]

    @classmethod
    def of(cls, routines: Iterable[Routine]) -> RoutineNames:
        """Index `routines` by every name. One that leaves no key (an id of `_ . + -`) names none.

        Raises:
            InvalidValueError: Two routines share a name once keyed: a sentence would name both.
        """
        by_key: dict[str, Routine] = {}
        for routine in routines:
            for key in filter(None, map(routine_key, routine.names)):
                if by_key.setdefault(key, routine).routine_id != routine.routine_id:
                    raise InvalidValueError(
                        f"routine {routine.routine_id!r} is named as another routine is"
                    )
        return cls(MappingProxyType(by_key))

    def named(self, sentence: str, client: Client) -> Routine | None:
        """The routine `sentence` names, when `client` may call `run_routine`; None otherwise.

        For a client the door of `run_routine` turns away, no sentence names a routine: it goes
        on as any other sentence does.
        """
        routine = self.by_key.get(routine_key(sentence))
        if routine is None or door_refusal(client, EntryPoint.RUN_ROUTINE) is not None:
            return None
        return routine


@dataclass(frozen=True, slots=True)
class SoftConfirmPolicy:
    """When a KEY_ALONE action still asks the client for a soft confirmation."""

    when_no_wake_word: bool = True
    when_media_playing: bool = True


class ManyWithoutWitness(StrEnum):
    """What a client with NO witness is told when ONLY the count of a call asks for one."""

    ASK = "ask"
    """A soft confirmation that says how many: the person is at home, and can say yes."""

    REFUSE = "refuse"
    """`witness_unavailable`, with a sentence that says how many, and how many would do."""


@dataclass(frozen=True, slots=True)
class EntityLimits:
    """How many entities ONE call may touch: the blast radius the owner chose in policy.yaml.

    What is counted is what Home Assistant would act on: a group is its members, each once.
    More than `witness_max_entities` is refused, never trimmed. `many_without_witness` only
    ever concerns a call that the COUNT ALONE raised, from a client with no witness set up.

    Raises:
        InvalidValueError: `key_alone_max_entities` outside 1..32, or `witness_max_entities`
            below it or above 64.
    """

    key_alone_max_entities: int = DEFAULT_KEY_ALONE_MAX_ENTITIES
    witness_max_entities: int = DEFAULT_WITNESS_MAX_ENTITIES
    many_without_witness: ManyWithoutWitness = ManyWithoutWitness.ASK

    def __post_init__(self) -> None:
        alone, most = self.key_alone_max_entities, self.witness_max_entities
        if not 1 <= alone <= HARD_KEY_ALONE_MAX_ENTITIES:
            raise InvalidValueError(f"key_alone_max_entities: 1 to {HARD_KEY_ALONE_MAX_ENTITIES}")
        if not alone <= most <= HARD_WITNESS_MAX_ENTITIES:
            raise InvalidValueError(
                f"witness_max_entities: key_alone_max_entities to {HARD_WITNESS_MAX_ENTITIES}"
            )

    @property
    def most_on_a_yes(self) -> int:
        """The most one call may touch once its client said yes: what a key-alone approval holds."""
        return min(self.witness_max_entities, HARD_KEY_ALONE_MAX_ENTITIES)

    def lowered_to(self, own: int | None) -> EntityLimits:
        """These limits as ONE client meets them: its own cap can lower the key's, never raise."""
        if own is None or own >= self.key_alone_max_entities:
            return self
        return replace(self, key_alone_max_entities=own)


@dataclass(frozen=True, slots=True)
class PolicyDocument:
    """The parsed content of policy.yaml; `serial` increases with every edit.

    `never` only adds to the built-in list; a scene outside `audited_scenes` is out of scope.
    `weather` and `location` each switch one read of the voice mount on, or leave it unlisted.
    `colors_key_alone` (`colors: {key_alone: true}`) lets a key alone give a light a colour.
    `max_agent_scenes` (`agent_scenes: {max_scenes: N}`) lets voice nodes keep up to N agent
    scenes; None, a file that says nothing, keeps none, and the two scene tools are not listed.
    `spoken` is the language and time zone of the words read results carry beside their values.

    Raises:
        InvalidValueError: `challenge_ttl_s` outside (0, `MAX_CHALLENGE_TTL_S`] seconds, more
            than `MAX_ROUTINES` routines, two routines that share a name (`RoutineNames`), or a
            `max_agent_scenes` outside 1..`HARD_MAX_AGENT_SCENES`.
    """

    serial: int
    never: tuple[NeverRule, ...] = ()
    clamps: tuple[NumericClamp, ...] = ()
    routines: tuple[Routine, ...] = ()
    audited_scenes: frozenset[EntityRef] = frozenset()
    soft_confirm: SoftConfirmPolicy = field(default_factory=SoftConfirmPolicy)
    challenge_ttl_s: float = DEFAULT_CHALLENGE_TTL_S
    limits: EntityLimits = field(default_factory=EntityLimits)
    weather: WeatherConfig | None = None
    location: LocationConfig | None = None
    colors_key_alone: bool = False
    max_agent_scenes: int | None = None
    spoken: SpokenConfig = field(default_factory=SpokenConfig)

    def __post_init__(self) -> None:
        if not 0 < self.challenge_ttl_s <= MAX_CHALLENGE_TTL_S:
            raise InvalidValueError(f"challenge_ttl_s must be in (0, {MAX_CHALLENGE_TTL_S}]")
        if len(self.routines) > MAX_ROUTINES:
            raise InvalidValueError(f"at most {MAX_ROUTINES} routines")
        scenes = self.max_agent_scenes
        if scenes is not None and not 1 <= scenes <= HARD_MAX_AGENT_SCENES:
            raise InvalidValueError(f"max_agent_scenes must be 1 to {HARD_MAX_AGENT_SCENES}")
        RoutineNames.of(self.routines)  # a sentence must never name two routines

    def routine(self, routine_id: RoutineId) -> Routine | None:
        """Return the routine with this id, or None when the document declares none."""
        return next((r for r in self.routines if r.routine_id == routine_id), None)


@dataclass(frozen=True, slots=True)
class AuditedTargets:
    """The scripts and scenes the owner has reviewed: the only ones that can ever be turned on.

    The composition root builds ONE object and hands it to both enforcement layers.
    """

    scripts: frozenset[EntityRef]
    scenes: frozenset[EntityRef]

    @classmethod
    def of(cls, document: PolicyDocument) -> AuditedTargets:
        """Collect the reviewed scripts and scenes of a policy document."""
        scripts = frozenset(routine.script for routine in document.routines)
        return cls(scripts=scripts, scenes=document.audited_scenes)

    def permits(self, service: HouseService, entity: Entity) -> bool:
        """Whether `service` may run on `entity`. Only scripts and scenes are restricted here."""
        if service is HouseService.SCRIPT_TURN_ON:
            return entity.ref in self.scripts
        if service is HouseService.SCENE_TURN_ON:
            return entity.ref in self.scenes
        return True
