"""What the server SAYS about a decision, in fixed templates and whole numbers only.

The question before a confirmation, and the words of a refusal whose CAUSE decides them. Never
an entity id or a script, and a name only for a client with a `confirm` of its own
(`questions.py`). The one text that is no template is a routine's own question (`ask`), which the
owner wrote in policy.yaml and which is said as written; before a press prompt it is ended as a
sentence.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Container, Sequence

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
    Routine,
    RoutineRun,
    SceneRun,
    VerdictRule,
    said_length,
    say_many_at_once,
    say_too_many_from_here,
)
from haso_house.policy.questions import run_of


def prompt_for(
    work: ProposedWork,
    entities: Sequence[Entity],
    snapshot: HouseSnapshot,
    owed: ConfirmationKind,
    many: bool,
    question: str | None = None,
    named: str | None = None,
) -> str:
    """Say WHAT a confirmation will approve, so that a person can refuse the wrong request.

    `many`: the question is asked because of how MANY things the call touches (it then says the
    number, whatever else would also have asked it). No entity id, name or script is spoken, and
    of a scene not its name: what is approved is set, so many things, in that room. `question`:
    the routine's own (`ask`). It IS the soft question, whatever else would have asked one, and
    it is said before the press prompt of a witness one, ended as a sentence (`_ended`). `named`:
    what a yes would do in full (`what_to_do`), for a client whose `confirm` has it asked so.
    A run for a length of time says the length in every one of them: it is what the yes is for.
    """
    minutes = work.minutes if isinstance(work, RoutineRun) else None
    if owed is not ConfirmationKind.WITNESS:
        if question is not None:
            if minutes is None:
                return question
            return f"{_ended(question)} It would be for {said_length(minutes)}."
        soft = DEFAULT_SAY[ReasonCode.SOFT_CONFIRMATION_REQUIRED]
        if named is not None:
            soft = f"Shall I {named}?"
        elif minutes is not None:
            soft = f"That's for {said_length(minutes)}. {soft}"
        return say_many_at_once(len(entities), soft) if many else soft
    if isinstance(work, RoutineRun):
        press = f"Press the confirm button to {run_of(work)}."
        return press if question is None else f"{_ended(question)} {press}"
    if named is not None:
        return f"Press the confirm button to {named}."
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


def _ended(question: str) -> str:
    """`question` as a sentence of its own, so that what is said after it is heard as another.

    Spaces at its end go, and a question that ends in no punctuation mark (Unicode's categories
    P) is given a full stop: "Restart it now" is said "Restart it now. Press the confirm button
    ...". It holds a letter or a digit (`is_routine_question`), so something is always left.
    """
    text = question.rstrip()
    return text if unicodedata.category(text[-1]).startswith("P") else f"{text}."


SCENE_CHANGED_SAY = (
    "That scene has changed since the owner looked it over, so I've left it alone. "
    "Please ask them to look at it again."
)
"""Said of an audited scene that sets more than its review covers. It is the owner's to mend."""


def refused_say(rules: Container[VerdictRule]) -> str | None:
    """The words of a refusal that `rules` cause; None is the reason's default sentence."""
    return SCENE_CHANGED_SAY if VerdictRule.SCENE_CHANGED in rules else None


def length_refused(routine: Routine | None, minutes: int) -> str | None:
    """Why `routine` does not run for `minutes`, in words that say its limits; None: it does."""
    length = None if routine is None else routine.length
    if length is None:
        return DEFAULT_SAY[ReasonCode.LENGTH_NOT_ALLOWED]
    return None if length.allows(minutes) else f"I can do that for {length.limits}."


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
