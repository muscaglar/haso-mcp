"""Turns the loaded content of policy.yaml into the domain's `PolicyDocument`.

The schema is docs/CONTRACTS.md section 8. An error names a path and never quotes the file, so
it is safe to log: `problems` words it.
"""

from __future__ import annotations

import re
import zoneinfo
from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Annotated, LiteralString, cast

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, field_validator
from pydantic_core import PydanticCustomError

from haso_house.domain import (
    DEFAULT_CHALLENGE_TTL_S,
    DEFAULT_KEY_ALONE_MAX_ENTITIES,
    DEFAULT_LOCATION_DECIMALS,
    DEFAULT_WITNESS_MAX_ENTITIES,
    HARD_KEY_ALONE_MAX_ENTITIES,
    HARD_MAX_AGENT_SCENES,
    HARD_WITNESS_MAX_ENTITIES,
    MAX_CHALLENGE_TTL_S,
    MAX_LOCATION_DECIMALS,
    MAX_ROUTINE_ABOUT_LENGTH,
    MAX_ROUTINE_PHRASES,
    MAX_ROUTINES,
    NEVER_SERVICE_DOMAINS,
    NO_SPOKEN_LANGUAGE,
    WEATHER_DOMAIN,
    ActionKind,
    ClampKind,
    EntityLimits,
    EntityRef,
    HouseService,
    InvalidValueError,
    LabelId,
    LocationConfig,
    ManyWithoutWitness,
    NeverRule,
    NumericClamp,
    PolicyDocument,
    Routine,
    RoutineId,
    SoftConfirmPolicy,
    SpokenConfig,
    SpokenLanguage,
    WeatherConfig,
    is_one_line,
    is_place,
    is_routine_phrase,
    is_routine_question,
    routine_key,
)
from haso_house.policy.problems import ROOT, PolicyDocumentError, first_problem
from haso_house.ports import MAX_TOKEN_LENGTH, LogEvent, Telemetry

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


def parse_policy(raw: Mapping[str, object]) -> PolicyDocument:
    """Turn the loaded content of policy.yaml into a `PolicyDocument`. Pure.

    Raises `PolicyDocumentError`, with no cause or context, for anything but a valid mapping.
    """
    try:
        return _validated(raw).to_document()
    except ValidationError as error:
        problem = first_problem(error, _SECTIONS)
    except InvalidValueError:
        # Every invariant of the domain types is checked here first, with its path. This is the
        # net for one added there later: those messages quote ids, so it is replaced too.
        problem = PolicyDocumentError(ROOT, "breaks a rule of the policy model")
    # Raised OUTSIDE the handlers on purpose: both errors quote the input, and this way neither
    # is the cause or the context of what a caller may log.
    raise problem


class PolicyDocumentParser:
    """`parse_policy` for the composition root: the same parse, logged as `policy.loaded`.

    The event holds counts only; a refused document is not logged here.
    """

    def __init__(self, telemetry: Telemetry) -> None:
        self._telemetry = telemetry

    def parse(self, raw: Mapping[str, object]) -> PolicyDocument:
        """Parse `raw` exactly as `parse_policy` does (same errors), then log what was loaded."""
        document = parse_policy(raw)
        self._telemetry.event(
            LogEvent.POLICY_LOADED,
            serial=document.serial,
            never_rules=len(document.never),
            clamps=len(document.clamps),
            routines=len(document.routines),
        )
        return document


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
_Place = Annotated[_Text, _held_to(is_place, "not_a_place")]
"""The owner's words for where the house is: the `location` tool answers them as written."""


class _Section(BaseModel):
    """What every part of the file shares: no unknown key, no coercion, no NaN and no infinity."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class _RefSection(_Section):
    """`{domain, platform, unique_id}`: the only way this file names an entity."""

    domain: _Name
    platform: _Name
    unique_id: _Text

    def to_ref(self, path: str, domain: str) -> EntityRef:
        if self.domain != domain:
            raise PolicyDocumentError(f"{path}.domain", f"must be `{domain}`")
        return EntityRef(self.domain, self.platform, self.unique_id)


class _SceneSection(_RefSection):
    """An audited scene, and the domains it was reviewed to set: lights when it names none."""

    holds: list[_Name] = Field(default_factory=list[str])

    def to_ref(self, path: str, domain: str) -> EntityRef:
        if NEVER_SERVICE_DOMAINS.intersection(self.holds):
            raise PolicyDocumentError(f"{path}.holds", "names a domain no action may touch")
        return super().to_ref(path, domain)


class _NeverSection(_Section):
    """One ADDITION to the NEVER list. No key of it can reach a built-in rule."""

    rule_id: _Id = Field(alias="id")
    domain: _Name | None = None
    device_classes: list[_Name] = Field(default_factory=list[str])
    label: _Name | None = None
    platform: _Name | None = None
    unique_id: _Text | None = None

    def to_rule(self, path: str) -> NeverRule:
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


class _ClampSection(_Section):
    """Numeric bounds for one action, optionally for one entity only."""

    clamp_id: _Id = Field(alias="id")
    action: _Text
    minimum: float = Field(alias="min")
    maximum: float = Field(alias="max")
    stated_maximum: float | None = Field(default=None, alias="stated_max")
    entity: _RefSection | None = None

    def to_clamp(self, path: str) -> NumericClamp:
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


class _RoutineSection(_Section):
    """One routine of `run_routine`: an audited script and the sentence that follows it.

    `about`, a line on what it does, is what the tool's description shows of it, beside the id.
    `phrases` are sentences that run it on the fast path, as its id said as words does. `ask` is
    a question asked before every run of it, by the rule of `about` and with a letter or a digit.
    """

    routine_id: _Id = Field(alias="id")
    script: _RefSection
    say: _Text
    key_alone: bool = False
    about: _Line | None = None
    phrases: list[_Phrase] = Field(default_factory=list[str])
    ask: _Question | None = None

    def to_routine(self, path: str) -> Routine:
        if len(self.phrases) > MAX_ROUTINE_PHRASES:
            most = f"must hold at most {MAX_ROUTINE_PHRASES} phrases"
            raise PolicyDocumentError(f"{path}.phrases", most)
        script = self.script.to_ref(f"{path}.script", _S.SCRIPT_TURN_ON.domain)
        return Routine(
            RoutineId(self.routine_id),
            script,
            self.say,
            self.key_alone,
            self.about,
            tuple(self.phrases),
            self.ask,
        )


class _SoftConfirmSection(_Section):
    """When a KEY_ALONE action still asks the client for a yes."""

    when_no_wake_word: bool = True
    when_media_playing: bool = True


class _LimitsSection(_Section):
    """How many entities one call may touch: the owner's two caps, inside the code's bounds."""

    key_alone_max_entities: int = DEFAULT_KEY_ALONE_MAX_ENTITIES
    witness_max_entities: int = DEFAULT_WITNESS_MAX_ENTITIES
    many_without_witness: _Text = ManyWithoutWitness.ASK.value

    def to_limits(self, path: str) -> EntityLimits:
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


class _ColorsSection(_Section):
    """Whether a key alone may give a light a colour. A file that says nothing says no."""

    key_alone: bool = False


class _AgentScenesSection(_Section):
    """Voice nodes may keep agent scenes, and the server keeps at most `max_scenes` of them."""

    max_scenes: int

    def to_most(self, path: str) -> int:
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


class _WeatherSection(_Section):
    """The ONE weather entity the `weather` tool reads, and the zone its days are days of."""

    entity: _RefSection
    timezone: _Text = "UTC"

    def to_config(self, path: str) -> WeatherConfig:
        entity = self.entity.to_ref(f"{path}.entity", WEATHER_DOMAIN)
        return WeatherConfig(entity, _known_zone(self.timezone, f"{path}.timezone"))


class _SpokenSection(_Section):
    """The language of the words beside a read's values (or `none`), and the house's zone."""

    language: _Text = SpokenLanguage.EN_GB.value
    timezone: _Text | None = None

    def to_config(self, path: str) -> SpokenConfig:
        languages = [language.value for language in SpokenLanguage]
        if self.language not in [*languages, NO_SPOKEN_LANGUAGE]:
            words = " or ".join(f"`{word}`" for word in [*languages, NO_SPOKEN_LANGUAGE])
            raise PolicyDocumentError(f"{path}.language", f"must be {words}")
        language = None if self.language == NO_SPOKEN_LANGUAGE else SpokenLanguage(self.language)
        zone = None if self.timezone is None else _known_zone(self.timezone, f"{path}.timezone")
        return SpokenConfig(language, zone)


class _LocationSection(_Section):
    """How finely the `location` tool lets the coordinates out, and the owner's words for where."""

    decimals: int = DEFAULT_LOCATION_DECIMALS
    place: _Place | None = None

    def to_config(self, path: str) -> LocationConfig:
        if not 0 <= self.decimals <= MAX_LOCATION_DECIMALS:
            raise PolicyDocumentError(f"{path}.decimals", f"must be 0 to {MAX_LOCATION_DECIMALS}")
        return LocationConfig(self.decimals, self.place)


class _PolicyFile(_Section):
    """The whole file, key for key as docs/CONTRACTS.md section 8 lists it."""

    serial: int
    never: list[_NeverSection] = Field(default_factory=list[_NeverSection])
    clamps: list[_ClampSection] = Field(default_factory=list[_ClampSection])
    routines: list[_RoutineSection] = Field(default_factory=list[_RoutineSection])
    audited_scenes: list[_SceneSection] = Field(default_factory=list[_SceneSection])
    soft_confirm: _SoftConfirmSection = Field(default_factory=_SoftConfirmSection)
    challenge_ttl_s: float = DEFAULT_CHALLENGE_TTL_S
    limits: _LimitsSection = Field(default_factory=_LimitsSection)
    weather: _WeatherSection | None = None
    location: _LocationSection | None = None
    colors: _ColorsSection = Field(default_factory=_ColorsSection)
    agent_scenes: _AgentScenesSection | None = None
    spoken: _SpokenSection = Field(default_factory=_SpokenSection)

    @field_validator("location", "spoken", mode="before")
    @classmethod
    def _not_bare(cls, value: object) -> object:
        # A bare `location:` or `spoken:` is YAML's null. Every key under it is optional, so it
        # may mean "on, with the defaults" as well as "its keys were commented out": read as
        # either, it would switch a part on or off unseen. Left OUT, the key is absent and this
        # never runs.
        if value is None:
            raise PydanticCustomError("bare_section", "refused")  # only the code is ever read
        return value

    def to_document(self) -> PolicyDocument:
        if not 0 < self.challenge_ttl_s <= MAX_CHALLENGE_TTL_S:
            limit = f"must be above 0 and at most {MAX_CHALLENGE_TTL_S:g}"
            raise PolicyDocumentError("challenge_ttl_s", limit)
        if len(self.routines) > MAX_ROUTINES:
            # `run_routine` names every routine to a model: its description must stay bounded.
            raise PolicyDocumentError("routines", f"must hold at most {MAX_ROUTINES} routines")
        _refuse_repeats("never", ".id", [rule.rule_id for rule in self.never])
        _refuse_repeats("clamps", ".id", [clamp.clamp_id for clamp in self.clamps])
        _refuse_repeats("routines", ".id", [routine.routine_id for routine in self.routines])
        clamps = tuple(clamp.to_clamp(f"clamps[{i}]") for i, clamp in enumerate(self.clamps))
        # The first clamp of a target is the one applied, so a second would be silently dead.
        targets = [(clamp.kind, clamp.entity) for clamp in clamps]
        _refuse_repeats("clamps", "", targets, "the target of ")
        routines = tuple(r.to_routine(f"routines[{i}]") for i, r in enumerate(self.routines))
        _refuse_shared_names(routines)
        scenes = {
            scene.to_ref(f"audited_scenes[{i}]", _S.SCENE_TURN_ON.domain): scene.holds
            for i, scene in enumerate(self.audited_scenes)
        }
        return PolicyDocument(
            serial=self.serial,
            never=tuple(rule.to_rule(f"never[{i}]") for i, rule in enumerate(self.never)),
            clamps=clamps,
            routines=routines,
            audited_scenes=frozenset(scenes),
            scenes_hold={ref: frozenset(holds) for ref, holds in scenes.items() if holds},
            soft_confirm=SoftConfirmPolicy(
                self.soft_confirm.when_no_wake_word, self.soft_confirm.when_media_playing
            ),
            challenge_ttl_s=float(self.challenge_ttl_s),
            limits=self.limits.to_limits("limits"),
            weather=None if self.weather is None else self.weather.to_config("weather"),
            location=None if self.location is None else self.location.to_config("location"),
            colors_key_alone=self.colors.key_alone,
            max_agent_scenes=None
            if self.agent_scenes is None
            else self.agent_scenes.to_most("agent_scenes"),
            spoken=self.spoken.to_config("spoken"),
        )


_SECTIONS: Mapping[tuple[str, ...], type[_Section]] = MappingProxyType(
    {
        (): _PolicyFile,
        ("never",): _NeverSection,
        ("clamps",): _ClampSection,
        ("clamps", "entity"): _RefSection,
        ("routines",): _RoutineSection,
        ("routines", "script"): _RefSection,
        ("audited_scenes",): _SceneSection,
        ("soft_confirm",): _SoftConfirmSection,
        ("limits",): _LimitsSection,
        ("weather",): _WeatherSection,
        ("weather", "entity"): _RefSection,
        ("location",): _LocationSection,
        ("colors",): _ColorsSection,
        ("agent_scenes",): _AgentScenesSection,
        ("spoken",): _SpokenSection,
    }
)
"""Which section sits where, by the key names on the way to it (list positions left out)."""


def _validated(raw: object) -> _PolicyFile:
    # The strict models accept a dict and no other mapping, so any mapping is copied into one.
    # Whatever is not a mapping goes in as it is, and is refused at the root with a path.
    content = dict(cast("Mapping[object, object]", raw)) if isinstance(raw, Mapping) else raw
    return _PolicyFile.model_validate(content)


def _refuse_repeats(section: str, field: str, values: Sequence[object], what: str = "") -> None:
    for index, value in enumerate(values):
        if value in values[:index]:
            earlier = f"{section}[{values.index(value)}]{field}"
            raise PolicyDocumentError(f"{section}[{index}]{field}", f"repeats {what}{earlier}")


def _refuse_shared_names(routines: Sequence[Routine]) -> None:
    """Refuse a name two routines are said by, held to each other as a sentence is to them.

    A sentence that names one routine must not name another: `good_night` and a phrase
    "Goodnight" are one name (`routine_key`). Within one routine a repeat is only redundant.
    """
    said: dict[str, tuple[int, str]] = {}
    for index, routine in enumerate(routines):
        fields = [".id", *(f".phrases[{n}]" for n in range(len(routine.phrases)))]
        for field, name in zip(fields, routine.names, strict=True):
            key = routine_key(name)
            first, where = said.setdefault(key, (index, field))
            if key and first != index:
                earlier = f"routines[{first}]{where}"
                problem = f"repeats {earlier}, once case, punctuation and spaces are left out"
                raise PolicyDocumentError(f"routines[{index}]{field}", problem)
