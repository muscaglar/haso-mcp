"""Turns the loaded content of policy.yaml into the domain's `PolicyDocument`.

The schema is docs/CONTRACTS.md section 8. `sections` holds what each key may say; here is the
whole file, and what its entries must not say about each other. An error names a path and never
quotes the file, so it is safe to log: `problems` words it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Annotated, cast

from pydantic import Field, ValidationError, field_validator
from pydantic_core import PydanticCustomError

from haso_house.domain import (
    DEFAULT_CHALLENGE_TTL_S,
    MAX_CHALLENGE_TTL_S,
    MAX_ROUTINES,
    MAX_TIMED_ROUTINES,
    NO_SPOKEN_LANGUAGE,
    UNTIL_MARK,
    HouseService,
    InvalidValueError,
    PolicyDocument,
    Routine,
    SoftConfirmPolicy,
    shared_name,
)
from haso_house.policy.problems import ROOT, PolicyDocumentError, first_problem
from haso_house.policy.sections import (
    WRITTEN,
    AgentScenesSection,
    ClampSection,
    ColorsSection,
    LengthSection,
    LimitsSection,
    LocationSection,
    NeverSection,
    RefSection,
    RoutineSection,
    SceneSection,
    Section,
    SoftConfirmSection,
    SpokenSection,
    WeatherSection,
)
from haso_house.ports import LogEvent, Telemetry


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


class _PolicyFile(Section):
    """The whole file, key for key as docs/CONTRACTS.md section 8 lists it."""

    serial: int
    never: list[NeverSection] = Field(default_factory=list[NeverSection])
    clamps: list[ClampSection] = Field(default_factory=list[ClampSection])
    routines: list[RoutineSection] = Field(default_factory=list[RoutineSection])
    audited_scenes: list[SceneSection] = Field(default_factory=list[SceneSection])
    soft_confirm: SoftConfirmSection = Field(default_factory=SoftConfirmSection)
    challenge_ttl_s: float = DEFAULT_CHALLENGE_TTL_S
    limits: LimitsSection = Field(default_factory=LimitsSection)
    weather: Annotated[WeatherSection | None, WRITTEN] = None
    location: LocationSection | None = None
    colors: ColorsSection = Field(default_factory=ColorsSection)
    agent_scenes: Annotated[AgentScenesSection | None, WRITTEN] = None
    spoken: SpokenSection = Field(default_factory=SpokenSection)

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
        self._refuse_lengths()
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
            scene.to_ref(f"audited_scenes[{i}]", HouseService.SCENE_TURN_ON.domain): scene.holds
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

    def _refuse_lengths(self) -> None:
        """Refuse a length too many, and an `{until}` this file gives no way to say.

        A `weather.timezone` that is only the default is UTC, which nobody chose: an end said in
        it would be hours off, so it does not count.
        """
        timed = [(i, r.length) for i, r in enumerate(self.routines) if r.length is not None]
        if len(timed) > MAX_TIMED_ROUTINES:
            most = f"must hold at most {MAX_TIMED_ROUTINES} routines with a length"
            raise PolicyDocumentError("routines", most)
        weather = self.weather
        zoned = weather is not None and "timezone" in weather.model_fields_set
        silent = self.spoken.language == NO_SPOKEN_LANGUAGE
        for index, length in timed:
            if UNTIL_MARK not in length.say or (not silent and (self.spoken.timezone or zoned)):
                continue
            need = "`spoken: {language: none}` words no time" if silent else "write spoken.timezone"
            problem = f"holds {{until}}, which cannot be said: {need}"
            raise PolicyDocumentError(f"routines[{index}].length.say", problem)


_SECTIONS: Mapping[tuple[str, ...], type[Section]] = MappingProxyType(
    {
        (): _PolicyFile,
        ("never",): NeverSection,
        ("clamps",): ClampSection,
        ("clamps", "entity"): RefSection,
        ("routines",): RoutineSection,
        ("routines", "script"): RefSection,
        ("routines", "length"): LengthSection,
        ("audited_scenes",): SceneSection,
        ("soft_confirm",): SoftConfirmSection,
        ("limits",): LimitsSection,
        ("weather",): WeatherSection,
        ("weather", "entity"): RefSection,
        ("location",): LocationSection,
        ("colors",): ColorsSection,
        ("agent_scenes",): AgentScenesSection,
        ("spoken",): SpokenSection,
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
    """Refuse a name two routines are said by, held to each other as a sentence is to them."""
    shared = shared_name(routines)
    if shared is not None:
        problem = f"repeats {shared[1]}, once case, punctuation and spaces are left out"
        raise PolicyDocumentError(shared[0], problem)
