"""What stands under each key of policy.yaml: the shape it must have, and the domain value it is.

One class per section of docs/CONTRACTS.md section 8, each judged by itself: what one entry says
about another is `document`'s to check. A refusal names the path it is handed, never the content.
"""

from __future__ import annotations

import re
import zoneinfo
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Annotated, LiteralString

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field
from pydantic_core import PydanticCustomError

from haso_house.domain import (
    DEFAULT_KEY_ALONE_MAX_ENTITIES,
    DEFAULT_LOCATION_DECIMALS,
    DEFAULT_WITNESS_MAX_ENTITIES,
    HARD_KEY_ALONE_MAX_ENTITIES,
    HARD_MAX_AGENT_SCENES,
    HARD_WITNESS_MAX_ENTITIES,
    MAX_LOCATION_DECIMALS,
    MAX_ROUTINE_ABOUT_LENGTH,
    MAX_ROUTINE_MINUTES,
    MAX_ROUTINE_PHRASES,
    NEVER_SERVICE_DOMAINS,
    NO_SPOKEN_LANGUAGE,
    WEATHER_DOMAIN,
    ActionKind,
    ClampKind,
    EntityLimits,
    EntityRef,
    HouseService,
    LabelId,
    LocationConfig,
    ManyWithoutWitness,
    NeverRule,
    NumericClamp,
    Routine,
    RoutineId,
    RoutineLength,
    SpokenConfig,
    SpokenLanguage,
    WeatherConfig,
    is_length_reply,
    is_one_line,
    is_place,
    is_routine_phrase,
    is_routine_question,
    is_timed_phrase,
)
from haso_house.policy.problems import PolicyDocumentError
from haso_house.ports import MAX_TOKEN_LENGTH

_RESERVED_ID_PREFIX = "builtin."
_S = HouseService
_ACTIONS = frozenset(kind.value for kind in ActionKind)
_CLAMPABLE: Mapping[ClampKind, tuple[str, float, float]] = MappingProxyType(
    {
        ClampKind.SET_BRIGHTNESS: (_S.LIGHT_TURN_ON.domain, 0.0, 100.0),
        ClampKind.SET_TEMPERATURE: (_S.CLIMATE_SET_TEMPERATURE.domain, -30.0, 120.0),
        ClampKind.SET_VOLUME: (_S.MEDIA_VOLUME_SET.domain, 0.0, 100.0),
        ClampKind.SET_POSITION: (_S.COVER_SET_POSITION.domain, 0.0, 100.0),
        ClampKind.SET_COLOR_TEMP: (_S.LIGHT_TURN_ON.domain, 1000.0, 10000.0),
    }
)
"""The numbers a clamp bounds: the domain of their targets and the widest range ever sent.

The range is in the unit of the number (percent for a volume, kelvin for a colour temperature);
a test keeps it equal to `SERVICE_DATA`.
"""
_CLAMP_WORDS = ", ".join(sorted(kind.value for kind in ClampKind))


def _held_to(rule: Callable[[str], object], code: LiteralString) -> AfterValidator:
    def check(value: str) -> str:
        if not rule(value):
            raise PydanticCustomError(code, "refused")  # only the code is ever read
        return value

    return AfterValidator(check)


def _shaped(pattern: str, code: LiteralString) -> AfterValidator:
    return _held_to(re.compile(pattern).fullmatch, code)


_Text = Annotated[str, Field(min_length=1)]
_Name = Annotated[_Text, _shaped(r"[a-z0-9_]+", "not_a_name")]
"""A domain, platform, label or device class, in the alphabet Home Assistant writes them in."""
_Id = Annotated[_Text, _shaped(rf"[A-Za-z0-9._+-]{{1,{MAX_TOKEN_LENGTH}}}", "not_an_id")]
"""A rule, clamp or routine id. It is logged as a token and printed in the reach list."""
_Line = Annotated[
    _Text, _held_to(lambda text: is_one_line(text, MAX_ROUTINE_ABOUT_LENGTH), "not_one_line")
]
"""A routine's `about`: the description of `run_routine` shows it to a model, beside the id."""
_Question = Annotated[_Text, _held_to(is_routine_question, "not_a_question")]
"""A routine's `ask`, which a person hears before every run: a `_Line` with a word in it."""
_Phrase = Annotated[_Text, _held_to(is_routine_phrase, "not_a_phrase")]
"""A sentence that names a routine on the fast path, besides its id said as words."""
_TimedPhrase = Annotated[_Phrase, _held_to(is_timed_phrase, "not_a_timed_phrase")]
"""A sentence that names a routine AND says how long: `{length}` stands for the length."""
_LengthReply = Annotated[_Text, _held_to(is_length_reply, "not_a_length_reply")]
"""What is said after a run with a length: `{until}` and `{length}` are the only marks in it."""
_Place = Annotated[_Text, _held_to(is_place, "not_a_place")]
"""The owner's words for where the house is: the `location` tool answers them as written."""


def _refuse_bare(value: object) -> object:
    if value is None:
        raise PydanticCustomError("bare_key", "refused")  # only the code is ever read
    return value


WRITTEN = BeforeValidator(_refuse_bare)
"""For a key where only its ABSENCE means none: nothing after it (YAML's null) is refused."""


class Section(BaseModel):
    """What every part of the file shares: no unknown key, no coercion, no NaN and no infinity."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class RefSection(Section):
    """`{domain, platform, unique_id}`: the only way this file names an entity."""

    domain: _Name
    platform: _Name
    unique_id: _Text

    def to_ref(self, path: str, domain: str) -> EntityRef:
        """The reference it writes down, which must be to a `domain` entity."""
        if self.domain != domain:
            raise PolicyDocumentError(f"{path}.domain", f"must be `{domain}`")
        return EntityRef(self.domain, self.platform, self.unique_id)


class SceneSection(RefSection):
    """An audited scene, and the domains it was reviewed to set: lights when it names none."""

    holds: list[_Name] = Field(default_factory=list[str])

    def to_ref(self, path: str, domain: str) -> EntityRef:
        """The scene, unless it is said to hold a domain that no action may touch."""
        if NEVER_SERVICE_DOMAINS.intersection(self.holds):
            raise PolicyDocumentError(f"{path}.holds", "names a domain no action may touch")
        return super().to_ref(path, domain)


class NeverSection(Section):
    """One ADDITION to the NEVER list. No key of it can reach a built-in rule."""

    rule_id: _Id = Field(alias="id")
    domain: _Name | None = None
    device_classes: list[_Name] = Field(default_factory=list[str])
    label: _Name | None = None
    platform: _Name | None = None
    unique_id: _Text | None = None

    def to_rule(self, path: str) -> NeverRule:
        """The rule, which matches something and never bears a built-in rule's name."""
        if self.rule_id.lower().startswith(_RESERVED_ID_PREFIX):
            # An audit record naming a `builtin.` rule must mean a built-in rule.
            reserved = f"must not start with `{_RESERVED_ID_PREFIX}`, which names built-in rules"
            raise PolicyDocumentError(f"{path}.id", reserved)
        if self.unique_id is not None and self.platform is None:
            raise PolicyDocumentError(f"{path}.unique_id", "needs `platform` beside it")
        if not (self.domain or self.device_classes or self.label or self.platform):
            raise PolicyDocumentError(path, "needs a domain, device_classes, a label or a platform")
        return NeverRule(
            self.rule_id,
            domain=self.domain,
            device_classes=frozenset(self.device_classes),
            label=None if self.label is None else LabelId(self.label),
            platform=self.platform,
            unique_id=self.unique_id,
        )


class ClampSection(Section):
    """Numeric bounds for one action, optionally for one entity only."""

    clamp_id: _Id = Field(alias="id")
    action: _Text
    minimum: float = Field(alias="min")
    maximum: float = Field(alias="max")
    stated_maximum: float | None = Field(default=None, alias="stated_max")
    entity: Annotated[RefSection | None, WRITTEN] = None

    def to_clamp(self, path: str) -> NumericClamp:
        """The clamp, within the widest range that is ever sent for its action."""
        if self.action not in ClampKind:
            if self.action in _ACTIONS:
                raise PolicyDocumentError(f"{path}.action", "is not an action that takes a number")
            raise PolicyDocumentError(f"{path}.action", f"must be one of {_CLAMP_WORDS}")
        kind = ClampKind(self.action)
        domain, lowest, highest = _CLAMPABLE[kind]
        top = self.maximum if self.stated_maximum is None else self.stated_maximum
        if self.maximum < self.minimum:
            raise PolicyDocumentError(f"{path}.max", "must not be below min")
        if top < self.maximum:
            raise PolicyDocumentError(f"{path}.stated_max", "must not be below max")
        if self.minimum < lowest or top > highest:
            span = f"must stay within {lowest:g}..{highest:g}, the range of its action"
            raise PolicyDocumentError(path, span)
        entity = None if self.entity is None else self.entity.to_ref(f"{path}.entity", domain)
        return NumericClamp(
            self.clamp_id, kind, self.minimum, self.maximum, self.stated_maximum, entity
        )


class LengthSection(Section):
    """The length of time one routine takes: its limits in minutes, how it is said, the reply."""

    least: int = Field(alias="min")
    most: int = Field(alias="max")
    phrases: list[_TimedPhrase] = Field(default_factory=list[str])
    say: _LengthReply

    def to_length(self, path: str) -> RoutineLength:
        """The length, within the longest any routine takes."""
        for key, minutes in (("min", self.least), ("max", self.most)):
            if not 1 <= minutes <= MAX_ROUTINE_MINUTES:
                raise PolicyDocumentError(f"{path}.{key}", f"must be 1 to {MAX_ROUTINE_MINUTES}")
        if self.most < self.least:
            raise PolicyDocumentError(f"{path}.max", "must not be below min")
        phrases = _few_phrases(self.phrases, path)
        return RoutineLength(self.least, self.most, self.say, phrases)


def _few_phrases(phrases: list[str], path: str) -> tuple[str, ...]:
    if len(phrases) > MAX_ROUTINE_PHRASES:
        most = f"must hold at most {MAX_ROUTINE_PHRASES} phrases"
        raise PolicyDocumentError(f"{path}.phrases", most)
    return tuple(phrases)


class RoutineSection(Section):
    """One routine of `run_routine`: an audited script and the sentence that follows it.

    `about`, a line on what it does, is what the tool's description shows of it, beside the id.
    `phrases` are sentences that run it on the fast path, as its id said as words does. `ask` is
    a question asked before every run of it, by the rule of `about` and with a letter or a digit.
    `length` is there for a routine that can be told how long.
    """

    routine_id: _Id = Field(alias="id")
    script: RefSection
    say: _Text
    key_alone: bool = False
    about: _Line | None = None
    phrases: list[_Phrase] = Field(default_factory=list[str])
    ask: Annotated[_Question | None, WRITTEN] = None
    length: Annotated[LengthSection | None, WRITTEN] = None

    def to_routine(self, path: str) -> Routine:
        """The routine, with a script for its script."""
        phrases = _few_phrases(self.phrases, path)
        script = self.script.to_ref(f"{path}.script", _S.SCRIPT_TURN_ON.domain)
        return Routine(
            RoutineId(self.routine_id),
            script,
            self.say,
            self.key_alone,
            self.about,
            phrases,
            self.ask,
            None if self.length is None else self.length.to_length(f"{path}.length"),
        )


class SoftConfirmSection(Section):
    """When a KEY_ALONE action still asks the client for a yes."""

    when_no_wake_word: bool = True
    when_media_playing: bool = True


class LimitsSection(Section):
    """How many entities one call may touch: the owner's two caps, inside the code's bounds."""

    key_alone_max_entities: int = DEFAULT_KEY_ALONE_MAX_ENTITIES
    witness_max_entities: int = DEFAULT_WITNESS_MAX_ENTITIES
    many_without_witness: _Text = ManyWithoutWitness.ASK.value

    def to_limits(self, path: str) -> EntityLimits:
        """Both caps, each inside its bounds, and what is done for a client with no witness."""
        alone, most = self.key_alone_max_entities, self.witness_max_entities
        if not 1 <= alone <= HARD_KEY_ALONE_MAX_ENTITIES:
            bound = f"must be 1 to {HARD_KEY_ALONE_MAX_ENTITIES}"
            raise PolicyDocumentError(f"{path}.key_alone_max_entities", bound)
        if not alone <= most <= HARD_WITNESS_MAX_ENTITIES:
            # Also the file that raises the key-alone cap alone: the witness cap never follows.
            bound = (
                f"must be at least key_alone_max_entities and at most {HARD_WITNESS_MAX_ENTITIES}"
                f" ({DEFAULT_WITNESS_MAX_ENTITIES} when not written)"
            )
            raise PolicyDocumentError(f"{path}.witness_max_entities", bound)
        if self.many_without_witness not in ManyWithoutWitness:
            words = " or ".join(f"`{word.value}`" for word in ManyWithoutWitness)
            raise PolicyDocumentError(f"{path}.many_without_witness", f"must be {words}")
        return EntityLimits(alone, most, ManyWithoutWitness(self.many_without_witness))


class ColorsSection(Section):
    """Whether a key alone may give a light a colour. A file that says nothing says no."""

    key_alone: bool = False


class AgentScenesSection(Section):
    """Voice nodes may keep agent scenes, and the server keeps at most `max_scenes` of them."""

    max_scenes: int

    def to_most(self, path: str) -> int:
        """How many scenes are kept at most."""
        if not 1 <= self.max_scenes <= HARD_MAX_AGENT_SCENES:
            bound = f"must be 1 to {HARD_MAX_AGENT_SCENES}"
            raise PolicyDocumentError(f"{path}.max_scenes", bound)
        return self.max_scenes


def _known_zone(name: str, path: str) -> str:
    try:
        zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        zone = PolicyDocumentError(path, "must be an IANA time zone")
    else:
        return name
    raise zone  # out here: the lookup's own error repeats the name that was written


class WeatherSection(Section):
    """The ONE weather entity the `weather` tool reads, and the zone its days are days of."""

    entity: RefSection
    timezone: _Text = "UTC"

    def to_config(self, path: str) -> WeatherConfig:
        """The entity and the zone, which must both be of their kind."""
        entity = self.entity.to_ref(f"{path}.entity", WEATHER_DOMAIN)
        return WeatherConfig(entity, _known_zone(self.timezone, f"{path}.timezone"))


class SpokenSection(Section):
    """The language of the words beside a read's values (or `none`), and the house's zone."""

    language: _Text = SpokenLanguage.EN_GB.value
    timezone: _Text | None = None

    def to_config(self, path: str) -> SpokenConfig:
        """The language, None for `none`, and the zone when one is written."""
        languages = [language.value for language in SpokenLanguage]
        if self.language not in [*languages, NO_SPOKEN_LANGUAGE]:
            words = " or ".join(f"`{word}`" for word in [*languages, NO_SPOKEN_LANGUAGE])
            raise PolicyDocumentError(f"{path}.language", f"must be {words}")
        language = None if self.language == NO_SPOKEN_LANGUAGE else SpokenLanguage(self.language)
        zone = None if self.timezone is None else _known_zone(self.timezone, f"{path}.timezone")
        return SpokenConfig(language, zone)


class LocationSection(Section):
    """How finely the `location` tool lets the coordinates out, and the owner's words for where."""

    decimals: int = DEFAULT_LOCATION_DECIMALS
    place: _Place | None = None

    def to_config(self, path: str) -> LocationConfig:
        """The rounding, inside its bounds, and the owner's words."""
        if not 0 <= self.decimals <= MAX_LOCATION_DECIMALS:
            raise PolicyDocumentError(f"{path}.decimals", f"must be 0 to {MAX_LOCATION_DECIMALS}")
        return LocationConfig(self.decimals, self.place)
