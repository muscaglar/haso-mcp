"""What the server SAYS about a decision, in fixed templates and whole numbers only.

The question before a confirmation, and the words of a refusal whose CAUSE decides them. Never
an entity id, a name or a script.
"""

from __future__ import annotations

from collections.abc import Sequence

from haso_house.domain import (
    DEFAULT_SAY,
    NO_WITNESS_SET_UP,
    Client,
    ConfirmationKind,
    Entity,
    EntityLimits,
    HouseSnapshot,
    ManyWithoutWitness,
    ProposedWork,
    ReasonCode,
    RoutineRun,
    SceneRun,
    say_many_at_once,
    say_too_many_from_here,
)


def prompt_for(
    work: ProposedWork,
    entities: Sequence[Entity],
    snapshot: HouseSnapshot,
    owed: ConfirmationKind,
    many: bool,
) -> str:
    """Say WHAT a confirmation will approve, so that a person can refuse the wrong request.

    `many`: the question is asked because of how MANY things the call touches (it then says the
    number, whatever else would also have asked it). No entity id, name or script is spoken, and
    of a scene not its name: what is approved is set, so many things, in that room.
    """
    if owed is not ConfirmationKind.WITNESS:
        soft = DEFAULT_SAY[ReasonCode.SOFT_CONFIRMATION_REQUIRED]
        return say_many_at_once(len(entities)) if many else soft
    if isinstance(work, RoutineRun):
        return f"Press the confirm button to run {work.routine.replace('_', ' ')}."
    rooms = {entity.area_id for entity in entities}
    names = [area.name for area in snapshot.areas.values() if area.area_id in rooms]
    if len(names) > 1:
        where = f" in {len(names)} rooms"
    else:
        where = f" in the {names[0]}" if names and len(rooms) == 1 else ""
    count = len(entities)
    action = "set" if isinstance(work, SceneRun) else work.kind.value.replace("_", " ")
    things = "thing" if count == 1 else "things"
    return f"Press the confirm button to {action} {count} {things}{where}."


def unavailable_say(
    reason: ReasonCode, client: Client, caps: EntityLimits, count: int, count_alone: bool
) -> str | None:
    """The words of `witness_unavailable` by its cause; None is the reason's default sentence.

    A button that IS set up and cannot be seen keeps the default, which says exactly that. With
    none set up: `count_alone` says how many it was and how many would do from here (after a yes,
    where the owner lets the client be asked); any other cause says that no button is set up.
    """
    if reason is not ReasonCode.WITNESS_UNAVAILABLE or client.witness_pin is not None:
        return None
    if not count_alone:
        return NO_WITNESS_SET_UP
    asked = caps.many_without_witness is ManyWithoutWitness.ASK
    return say_too_many_from_here(
        count, caps.most_on_a_yes if asked else caps.key_alone_max_entities
    )
