"""Agent scenes: how the lights of one area looked when a person had a voice node keep it.

A preset THIS server keeps in its own data directory, and never one of Home Assistant's scenes,
which a voice node may not create or edit. A scene holds what it was told, light by light: whether
each light was on, and its brightness and its colour or white as Home Assistant reported them,
each number inside the owner's clamps. Running one is `act` on each of its lights, under policy as
`act` is, so a scene can never do what its lights could not be told directly. Pure: no I/O.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import cast

from haso_house.domain.actions import (
    HARD_KEY_ALONE_MAX_ENTITIES,
    MAX_IDEMPOTENCY_KEY_LENGTH,
    ActionKind,
    ClampKind,
    NumericClamp,
    args_digest,
    clamp_for,
)
from haso_house.domain.entities import Entity, EntityRef, EntityState
from haso_house.domain.errors import InvalidValueError, SceneLimitError
from haso_house.domain.ids import AreaId, ArgsDigest, ClientId, IdempotencyKey, JsonValue, SceneId
from haso_house.domain.lights import (
    COLOR_MODES,
    LightLook,
    LookPart,
    color_named,
    lit_percent,
    rgb_of,
)
from haso_house.domain.routine_names import is_one_line, routine_key
from haso_house.domain.services import SERVICE_DATA, DataField, HouseService

MAX_SCENE_NAME_LENGTH = 40
"""The longest name of a scene, in characters: a few words a person says."""

SCENES_FORMAT = 1
"""The version of the scenes file. A file of another version is refused, never guessed at."""

LIGHT_DOMAIN = HouseService.LIGHT_TURN_ON.domain

_SCENE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
"""What a scene id looks like: never a leading `-`, which a command line reads as an option."""

_LIGHT_FIELDS = SERVICE_DATA[HouseService.LIGHT_TURN_ON]
_SCENE_KEYS = frozenset({"id", "name", "area", "saved_at", "saved_by", "lights"})
_LIGHT_KEYS = frozenset({"entity", "on", "brightness", "color_temp", "color"})
_REF_KEYS = frozenset({"domain", "platform", "unique_id"})


SAVED = "Saved."
"""What a confirmed save says: nothing in the house changed, so silence would say nothing at all."""


def save_question(area: str, name: str, *, replacing: bool) -> str:
    """The soft question every save asks first: what is kept, under which name, and a replace."""
    if replacing:
        return f"Shall I replace {name} with the {area} as it is now?"
    return f"Shall I save the {area} as {name}?"


def say_too_many_lights(most: int) -> str:
    """`too_many_targets` of a save: the room holds more lights than one scene may keep."""
    return f"That's more lights than one scene may keep, which is {most}."


def say_lights_gone(gone: int) -> str:
    """A run that set every light it found, of a scene some of whose lights the house lost."""
    return (
        "Done, but 1 of those lights isn't there any more."
        if gone == 1
        else f"Done, but {gone} of those lights aren't there any more."
    )


@dataclass(frozen=True, slots=True)
class SaveSceneRequest:
    """The arguments of `save_scene`: what to call the scene, and which area's lights it keeps.

    `area` is a name, alias or id of an area; None means the caller's own room, from its key.

    Raises:
        InvalidValueError: A `name` of no characters or of more than `MAX_SCENE_NAME_LENGTH`.
    """

    name: str
    area: str | None = None

    def __post_init__(self) -> None:
        if not 0 < len(self.name) <= MAX_SCENE_NAME_LENGTH:
            raise InvalidValueError(f"a scene's name is 1 to {MAX_SCENE_NAME_LENGTH} characters")

    @property
    def digest(self) -> ArgsDigest:
        """Digest of what is asked for, which the question and its yes are bound to."""
        return args_digest({"name": self.name, "area": self.area})


@dataclass(frozen=True, slots=True)
class RunSceneRequest:
    """The arguments of `run_scene`: one agent scene, by its name.

    Raises:
        InvalidValueError: A `scene` of no characters or of more than `MAX_SCENE_NAME_LENGTH`,
            or an idempotency key that is empty or over 128 characters.
    """

    scene: str
    idempotency_key: IdempotencyKey
    dry_run: bool = False

    def __post_init__(self) -> None:
        if not 0 < len(self.scene) <= MAX_SCENE_NAME_LENGTH:
            raise InvalidValueError(f"a scene's name is 1 to {MAX_SCENE_NAME_LENGTH} characters")
        if not 0 < len(self.idempotency_key) <= MAX_IDEMPOTENCY_KEY_LENGTH:
            raise InvalidValueError("idempotency_key must be 1 to 128 characters")

    @property
    def digest(self) -> ArgsDigest:
        """Digest of what is asked for: neither the idempotency key nor `dry_run` is part of it."""
        return args_digest({"scene": self.scene})


def is_scene_name(text: str) -> bool:
    """Whether `text` may name a scene: ONE printable line of 1 to 40 characters with a letter.

    A sentence names it when the two are equal once `routine_key` folded both, as a routine's.
    """
    return (
        is_one_line(text, MAX_SCENE_NAME_LENGTH)
        and text == text.strip()
        and any(char.isalpha() for char in text)
    )


@dataclass(frozen=True, slots=True)
class SceneLight:
    """One light of a scene, by rename-proof reference, as it was found.

    `on` False: it was off, and is switched off. `on` True with no `look`: it was lit and said no
    more (a light that only switches). Otherwise its look: a brightness, and a colour or a white.

    Raises:
        InvalidValueError: Not a light, or a light that was off and still has a look.
    """

    light: EntityRef
    on: bool
    look: LightLook | None = None

    def __post_init__(self) -> None:
        if self.light.domain != LIGHT_DOMAIN:
            raise InvalidValueError("a scene holds lights only")
        if not self.on and self.look is not None:
            raise InvalidValueError("a light that was off has no look")

    @property
    def kind(self) -> ActionKind:
        """The action that brings it back: `turn_off`, `turn_on`, or `set_light` with its look."""
        if not self.on:
            return ActionKind.TURN_OFF
        return ActionKind.TURN_ON if self.look is None else ActionKind.SET_LIGHT


@dataclass(frozen=True, slots=True)
class AgentScene:
    """One scene the server keeps: its lights, and who saved it, where and when.

    Attributes:
        scene_id: Opaque and stable; what the command line deletes it by.
        name: What it is called (`is_scene_name`); somebody's words, kept in the scenes file only.
        area: The area whose lights it holds, as it stood when the scene was saved.
        saved_at: When it was saved, in UTC.
        saved_by: The client whose node saved it.

    Raises:
        InvalidValueError: A malformed id, a name that is not `is_scene_name`, no light, more
            lights than any key may touch alone, a light held twice, or a time with no zone.
    """

    scene_id: SceneId
    name: str
    area: AreaId
    lights: tuple[SceneLight, ...]
    saved_at: datetime
    saved_by: ClientId

    def __post_init__(self) -> None:
        if not _SCENE_ID.fullmatch(self.scene_id):
            raise InvalidValueError("a scene id is 1 to 64 of A-Z a-z 0-9 _ -, not first a -")
        if not is_scene_name(self.name):
            raise InvalidValueError("a scene's name is one printable line of 1 to 40 characters")
        if not self.area or not self.saved_by:
            raise InvalidValueError("a scene names its area and the client that saved it")
        refs = [light.light for light in self.lights]
        if not 0 < len(refs) <= HARD_KEY_ALONE_MAX_ENTITIES or len(set(refs)) != len(refs):
            raise InvalidValueError(
                f"a scene holds 1 to {HARD_KEY_ALONE_MAX_ENTITIES} lights, each once"
            )
        if self.saved_at.utcoffset() is None:
            raise InvalidValueError("a scene's time carries its UTC offset")

    @property
    def key(self) -> str:
        """What a sentence is compared by: its name as `routine_key` folds a routine's."""
        return routine_key(self.name)

    def to_wire(self) -> dict[str, JsonValue]:
        """The scene as one JSON object of the scenes file (docs/CONTRACTS.md section 13)."""
        return {
            "id": self.scene_id,
            "name": self.name,
            "area": self.area,
            "saved_at": self.saved_at.isoformat(),
            "saved_by": self.saved_by,
            "lights": [_light_wire(light) for light in self.lights],
        }

    @classmethod
    def from_wire(cls, wire: JsonValue) -> AgentScene:
        """Read one scene of the scenes file back. Never quotes what it was given.

        Raises:
            InvalidValueError: Anything but a scene as `to_wire` writes one.
        """
        fields = _object(wire, _SCENE_KEYS, "a scene")
        lights = fields.get("lights")
        if not isinstance(lights, list):
            raise InvalidValueError("a scene's lights are a list")
        saved_at = _text(fields.get("saved_at"))
        try:
            when = datetime.fromisoformat(saved_at)
        except ValueError:
            raise InvalidValueError("a scene's time is an RFC 3339 time") from None
        return cls(
            scene_id=SceneId(_text(fields.get("id"))),
            name=_text(fields.get("name")),
            area=AreaId(_text(fields.get("area"))),
            lights=tuple(_light_from_wire(light) for light in lights),
            saved_at=when,
            saved_by=ClientId(_text(fields.get("saved_by"))),
        )


def scenes_to_wire(scenes: Sequence[AgentScene]) -> dict[str, JsonValue]:
    """The whole scenes file as one JSON object: its format, and the scenes in their order."""
    return {"format": SCENES_FORMAT, "scenes": [scene.to_wire() for scene in scenes]}


def scenes_from_wire(wire: JsonValue) -> tuple[AgentScene, ...]:
    """Read a whole scenes file back, all of it or nothing.

    Raises:
        InvalidValueError: Another format, a scene that cannot be read, or two scenes that share
            an id or a name: a sentence would name both.
    """
    fields = _object(wire, frozenset({"format", "scenes"}), "a scenes file")
    if fields.get("format") != SCENES_FORMAT or isinstance(fields.get("format"), bool):
        raise InvalidValueError(f"a scenes file of format {SCENES_FORMAT} only")
    listed = fields.get("scenes")
    if not isinstance(listed, list):
        raise InvalidValueError("a scenes file holds a list of scenes")
    scenes = tuple(AgentScene.from_wire(scene) for scene in listed)
    ids, keys = {scene.scene_id for scene in scenes}, {scene.key for scene in scenes}
    if len(ids) != len(scenes) or len(keys) != len(scenes):
        raise InvalidValueError("two scenes of the file share an id or a name")
    return scenes


def scene_named(scenes: Iterable[AgentScene], text: str) -> AgentScene | None:
    """The scene `text` names WHOLE, compared as a routine's name is; None for any other text."""
    key = routine_key(text)
    return next((scene for scene in scenes if key and scene.key == key), None)


def saved_beside(
    scenes: Sequence[AgentScene], scene: AgentScene, most: int
) -> tuple[tuple[AgentScene, ...], AgentScene | None]:
    """`scenes` once `scene` is saved, and the scene it replaced.

    A scene of the same name is replaced where it stands, and its id is kept; a new one is added
    at the end.

    Raises:
        SceneLimitError: It is a new scene, and `most` are kept already.
    """
    earlier = scene_named(scenes, scene.name)
    if earlier is None:
        if len(scenes) >= most:
            raise SceneLimitError(f"at most {most} scenes are kept")
        return (*scenes, scene), None
    kept = replace(scene, scene_id=earlier.scene_id)
    return tuple(kept if s is earlier else s for s in scenes), earlier


def without(
    scenes: Sequence[AgentScene], scene_id: SceneId
) -> tuple[tuple[AgentScene, ...], AgentScene | None]:
    """`scenes` once the scene of this id is gone, and that scene; None when none had it."""
    gone = next((scene for scene in scenes if scene.scene_id == scene_id), None)
    return tuple(scene for scene in scenes if scene is not gone), gone


def seen_light(
    entity: Entity, state: EntityState | None, clamps: Sequence[NumericClamp]
) -> SceneLight | None:
    """How `entity` looks now, as a scene keeps it; None when its state does not say.

    Off is off. A lit light keeps what Home Assistant reports of it, in the colour mode it is in:
    its brightness, in percent of 255; a white as `color_temp_kelvin`, a colour as `rgb_color`.
    Each number is brought inside the owner's clamp of it (`clamp_for`: a pinned clamp wins), at
    its `max` and never its `stated_max`, since nobody said it, and inside the range a light is
    ever sent. A light that is `unavailable`, `unknown` or anything but on or off says nothing.
    """
    if state is None or state.state not in ("on", "off"):
        return None
    if state.state == "off":
        return SceneLight(entity.ref, on=False)
    level = _number(state, "brightness")
    brightness = None if level is None else lit_percent(level)
    kelvin, color = None, None
    mode = state.attributes.get("color_mode")
    if mode == "color_temp":
        kelvin = _number(state, "color_temp_kelvin")
    elif mode in COLOR_MODES:
        color = rgb_of(state.attributes.get("rgb_color"))
    dimmed = _inside(brightness, ClampKind.SET_BRIGHTNESS, entity, clamps, "brightness_pct")
    warmed = _inside(kelvin, ClampKind.SET_COLOR_TEMP, entity, clamps, "color_temp_kelvin")
    if dimmed is None and warmed is None and color is None:
        return SceneLight(entity.ref, on=True)
    return SceneLight(entity.ref, on=True, look=LightLook(dimmed, warmed, color))


def _inside(
    value: float | None,
    kind: ClampKind,
    entity: Entity,
    clamps: Sequence[NumericClamp],
    field: str,
) -> float | None:
    """`value` inside the owner's clamp of it and inside the field it is sent in."""
    if value is None:
        return None
    clamp = clamp_for(kind, entity, clamps)
    if clamp is not None:
        value = min(max(value, clamp.minimum), clamp.maximum)
    sent: DataField = _LIGHT_FIELDS[field]
    return min(max(value, sent.low), sent.high)


def _number(state: EntityState, attribute: str) -> float | None:
    value = state.attributes.get(attribute)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return float(value)


def _light_wire(light: SceneLight) -> dict[str, JsonValue]:
    ref = light.light
    entity: dict[str, JsonValue] = {
        "domain": ref.domain,
        "platform": ref.platform,
        "unique_id": ref.unique_id,
    }
    look = {} if light.look is None else light.look.as_arguments()
    return {"entity": entity, "on": light.on, **look}


def _light_from_wire(wire: JsonValue) -> SceneLight:
    fields = _object(wire, _LIGHT_KEYS, "a light of a scene")
    ref = _object(fields.get("entity"), _REF_KEYS, "a light's entity")
    on = fields.get("on")
    if not isinstance(on, bool):
        raise InvalidValueError("a light of a scene says whether it was on")
    brightness = _optional_number(fields.get(LookPart.BRIGHTNESS.value))
    if on and brightness is not None and 0 <= brightness < 1:
        brightness = 1.0  # a night light, as an early version kept it: 0 % is off, and it was lit
    kelvin = _optional_number(fields.get(LookPart.COLOR_TEMP.value))
    written = fields.get(LookPart.COLOR.value)
    color = None if written is None else color_named(_text(written))
    if written is not None and color is None:
        raise InvalidValueError("a light's colour is #rrggbb")
    parts = (brightness, kelvin, color)
    look = None if parts == (None, None, None) else LightLook(brightness, kelvin, color)
    domain, platform, unique_id = (
        _text(ref.get(key)) for key in ("domain", "platform", "unique_id")
    )
    return SceneLight(EntityRef(domain, platform, unique_id), on, look)


def _object(wire: JsonValue, allowed: frozenset[str], what: str) -> Mapping[str, JsonValue]:
    if not isinstance(wire, Mapping):
        raise InvalidValueError(f"{what} is a JSON object")
    fields = cast("Mapping[str, JsonValue]", wire)
    if not set(fields) <= allowed:
        raise InvalidValueError(f"{what} holds a key the scenes file does not know")
    return fields


def _text(value: JsonValue) -> str:
    if not isinstance(value, str) or not value:
        raise InvalidValueError("expected text")
    return value


def _optional_number(value: JsonValue) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise InvalidValueError("expected a finite number")
    return float(value)
