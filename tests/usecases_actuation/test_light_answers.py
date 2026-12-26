"""`set_light` at the use case: what a run answers when a light could not take all of a look, and
what `undo` asks to put it back.

The engine says what each light left out; the answer names those lights in `detail.left_out` and
says it in words, because a person who asked for red and sees one lamp stay white should hear why.
"""

from __future__ import annotations

import pytest

from haso_house.domain import (
    ActionKind,
    ActRequest,
    EntityAction,
    EntityId,
    EntityState,
    EntryPoint,
    EnvelopeStatus,
    IdempotencyKey,
    LightLook,
    LookPart,
    ReasonCode,
    TargetSelector,
    UndoRequest,
)
from haso_house.testing import Elm, make_state
from tests.usecases_actuation.rig import FIRST, Rig, ctx, final

B, T, C = LookPart.BRIGHTNESS, LookPart.COLOR_TEMP, LookPart.COLOR
TABLE, COUNTER = EntityId("light.kitchen_table"), EntityId("light.kitchen_counter")
CEILING = Elm.kitchen_ceiling
RED = (255, 0, 0)


def _look(*entity_ids: EntityId, look: LightLook | None = None) -> ActRequest:
    selector = TargetSelector(entity_ids)
    return ActRequest(
        ActionKind.SET_LIGHT,
        selector,
        IdempotencyKey("turn-1-call-1"),
        look=look or LightLook(color=RED),
    )


# ------------------------------------------------------------------------------------------------
# What a run answers.
# ------------------------------------------------------------------------------------------------


async def test_a_light_that_could_not_take_the_colour_is_named_and_told_in_words() -> None:
    rig = Rig()
    rig.approves(TABLE, COUNTER, left_out={COUNTER: frozenset({C})})

    envelope = final(await rig.control.act(ctx(), _look(TABLE, COUNTER), FIRST))

    assert envelope.status is EnvelopeStatus.OK
    assert envelope.say == "Done, but 1 of those lights can't take the colour."
    assert envelope.detail == {
        "changed": [TABLE, COUNTER],
        "failed": [],
        "replayed": False,
        "left_out": {COUNTER: ["color"]},
    }
    work = rig.policy.evaluations[0].proposal.work
    assert isinstance(work, EntityAction)
    assert (work.kind, work.look) == (ActionKind.SET_LIGHT, LightLook(color=RED))


@pytest.mark.parametrize(
    ("targets", "left_out", "say"),
    [
        pytest.param(
            (COUNTER,),
            {COUNTER: frozenset({C})},
            "Done, but that light can't take the colour.",
            id="the one light",
        ),
        pytest.param(
            (TABLE, COUNTER),
            {COUNTER: frozenset({T})},
            "Done, but 1 of those lights can't take the colour temperature.",
            id="one of two",
        ),
        pytest.param(
            (TABLE, COUNTER),
            {TABLE: frozenset({C}), COUNTER: frozenset({C})},
            "Done, but those lights can't take the colour.",
            id="all of them",
        ),
        pytest.param(
            (TABLE, COUNTER, CEILING),
            {COUNTER: frozenset({B}), CEILING: frozenset({B})},
            "Done, but 2 of those lights can't take the brightness.",
            id="two of three",
        ),
        pytest.param(
            (TABLE, COUNTER),
            {COUNTER: frozenset({B, C})},
            "Done, but 1 of those lights can't take all of that.",
            id="more than one part",
        ),
    ],
)
async def test_the_words_say_how_many_lights_and_what_never_which(
    targets: tuple[EntityId, ...], left_out: dict[EntityId, frozenset[LookPart]], say: str
) -> None:
    rig = Rig()
    rig.approves(*targets, left_out=left_out)

    envelope = final(await rig.control.act(ctx(), _look(*targets), FIRST))

    assert (envelope.status, envelope.say) == (EnvelopeStatus.OK, say)
    assert not {entity_id for entity_id in targets if entity_id in (envelope.say or "")}


async def test_a_look_every_light_took_is_a_silent_success() -> None:
    rig = Rig()
    rig.approves(TABLE)

    envelope = final(await rig.control.act(ctx(), _look(TABLE), FIRST))

    assert (envelope.status, envelope.say) == (EnvelopeStatus.OK, None)
    assert "left_out" not in (envelope.detail or {})


async def test_a_run_that_also_failed_is_partial_and_still_names_what_was_left_out() -> None:
    rig = Rig()
    rig.approves(TABLE, COUNTER, left_out={COUNTER: frozenset({C})})
    rig.runner.failing = {TABLE}

    envelope = final(await rig.control.act(ctx(), _look(TABLE, COUNTER), FIRST))

    assert (envelope.status, envelope.reason) == (
        EnvelopeStatus.PARTIAL,
        ReasonCode.SOME_CALLS_FAILED,
    )
    assert envelope.say == "I did some of that, but not everything responded."
    assert (envelope.detail or {})["left_out"] == {COUNTER: ["color"]}


async def test_a_dry_run_says_nothing_and_shows_what_would_be_left_out() -> None:
    rig = Rig()
    rig.approves(TABLE, COUNTER, left_out={COUNTER: frozenset({C})})
    request = ActRequest(
        ActionKind.SET_LIGHT,
        TargetSelector((TABLE, COUNTER)),
        IdempotencyKey("turn-1-call-1"),
        dry_run=True,
        look=LightLook(color=RED),
    )

    envelope = final(await rig.control.act(ctx(), request, FIRST))

    assert (envelope.status, envelope.say) == (EnvelopeStatus.OK, None)
    assert (envelope.detail or {})["left_out"] == {COUNTER: ["color"]}
    assert (envelope.detail or {})["dry_run"] is True
    assert rig.runner.executed == []


# ------------------------------------------------------------------------------------------------
# What undo asks for: the light as it looked, in the colour mode it was in.
# ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "kind", "value", "look"),
    [
        pytest.param(
            make_state(TABLE, "off"), ActionKind.TURN_OFF, None, None, id="off: off again"
        ),
        pytest.param(
            make_state(
                TABLE, "on", brightness=128, color_mode="color_temp", color_temp_kelvin=4000
            ),
            ActionKind.SET_LIGHT,
            None,
            LightLook(50.0, color_temp=4000.0),
            id="a white: that white at that brightness",
        ),
        pytest.param(
            make_state(TABLE, "on", brightness=1, color_mode="color_temp", color_temp_kelvin=2700),
            ActionKind.SET_LIGHT,
            None,
            LightLook(1.0, color_temp=2700.0),
            id="a night light: lit, and never at 0 per cent",
        ),
        pytest.param(
            make_state(TABLE, "on", brightness=255, color_mode="xy", rgb_color=[255, 140, 0]),
            ActionKind.SET_LIGHT,
            None,
            LightLook(100.0, color=(255, 140, 0)),
            id="a colour: that colour",
        ),
        pytest.param(
            make_state(TABLE, "on", color_mode="hs", rgb_color=[0, 0, 255]),
            ActionKind.SET_LIGHT,
            None,
            LightLook(color=(0, 0, 255)),
            id="a colour with no brightness told",
        ),
        pytest.param(
            make_state(TABLE, "on", brightness=128, color_mode="brightness"),
            ActionKind.SET_BRIGHTNESS,
            50.0,
            None,
            id="a dimmer: its brightness",
        ),
        pytest.param(
            make_state(TABLE, "on", color_mode="onoff"),
            ActionKind.TURN_ON,
            None,
            None,
            id="a switch: on",
        ),
    ],
)
async def test_undo_asks_for_the_light_as_it_looked_before(
    before: EntityState, kind: ActionKind, value: float | None, look: LightLook | None
) -> None:
    rig = Rig()
    rig.shows(before)
    rig.approves(TABLE, decision_id="the-action")
    assert final(await rig.control.act(ctx(), _look(TABLE), FIRST)).status is EnvelopeStatus.OK
    rig.approves(TABLE, tool=EntryPoint.UNDO)

    envelope = final(await rig.control.undo(ctx(), UndoRequest(IdempotencyKey("undo-1")), FIRST))

    work = rig.policy.evaluations[-1].proposal.work
    assert isinstance(work, EntityAction)
    assert (work.kind, work.value, work.look) == (kind, value, look)
    assert (envelope.status, envelope.say) == (EnvelopeStatus.OK, "Undone.")


@pytest.mark.parametrize(
    "before",
    [
        pytest.param(
            make_state(TABLE, "on", brightness=99, color_mode="xy"), id="a colour not told"
        ),
        pytest.param(make_state(TABLE, "on", color_mode="color_temp"), id="a white not told"),
        pytest.param(make_state(TABLE, "on", color_mode="hs", rgb_color=[0, 0, 0]), id="black"),
        pytest.param(make_state(TABLE, "unknown"), id="a light that did not say"),
        pytest.param(make_state(TABLE, "on", brightness=99), id="lit, and no colour mode"),
    ],
)
async def test_a_look_whose_state_before_cannot_be_read_cannot_be_undone(
    before: EntityState,
) -> None:
    rig = Rig()
    rig.shows(before)
    rig.approves(TABLE)
    assert final(await rig.control.act(ctx(), _look(TABLE), FIRST)).status is EnvelopeStatus.OK

    envelope = final(await rig.control.undo(ctx(), UndoRequest(IdempotencyKey("undo-1")), FIRST))

    assert (envelope.status, envelope.reason) == (EnvelopeStatus.REFUSED, ReasonCode.NOT_UNDOABLE)
