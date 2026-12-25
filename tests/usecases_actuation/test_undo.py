"""`undo`, at the use case that owns it: what it proposes, for how long, and that it runs ONCE.

The inverse is an ordinary action, so everything here is about what `ControlService.undo` hands
to policy and what it answers. The same through the real server: tests/e2e/test_dry_run_and_undo.py.
The memory's own rules (a hang-up, a run that changed nothing): test_audit_and_telemetry.py.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from haso_house.domain import (
    ActionKind,
    ActRequest,
    CallStatus,
    DecisionId,
    EntityAction,
    EntityId,
    EntityOutcome,
    EntityState,
    EntryPoint,
    EnvelopeStatus,
    ExecutionReport,
    HouseService,
    IdempotencyKey,
    JsonObject,
    ReasonCode,
    TargetSelector,
    ToolEnvelope,
    UndoRequest,
)
from haso_house.ports import IdempotencyConflictError
from haso_house.testing import (
    Elm,
    FakeClock,
    RecordingTelemetry,
    actuation_ref,
    lounge_node,
    make_state,
)
from haso_house.usecases.undo import UNDO_WINDOW_S, UndoMemory
from tests.usecases_actuation.rig import FIRST, Rig, answered, ctx, final, routine, turn_on

CEILING, HALLWAY, SPEAKER = Elm.kitchen_ceiling, Elm.hallway_ceiling, Elm.kitchen_speaker
LIGHT_OFF = HouseService.LIGHT_TURN_OFF
_DATA: dict[HouseService, JsonObject] = {HouseService.MEDIA_VOLUME_SET: {"volume_level": 0.6}}
"""The data a scripted approval needs to be a valid call; what it says is not under test."""


def _request(kind: ActionKind, *entity_ids: EntityId, value: float | None = None) -> ActRequest:
    return ActRequest(kind, TargetSelector(entity_ids), IdempotencyKey("turn-1-call-1"), value)


async def _acted(rig: Rig, request: ActRequest, service: HouseService) -> None:
    """The action a person will want to take back: approved, run, and answered `ok`."""
    rig.approves(
        *request.targets.entity_ids,
        service=service,
        data=_DATA.get(service),
        decision_id="the-action",
    )
    assert final(await rig.control.act(ctx(), request, FIRST)).status is EnvelopeStatus.OK


async def _undo(rig: Rig, key: str = "undo-1") -> ToolEnvelope:
    return final(await rig.control.undo(ctx(), UndoRequest(IdempotencyKey(key)), FIRST))


def _put_to_policy(rig: Rig) -> tuple[ActionKind, list[EntityId], object]:
    """What the last `undo` proposed: the inverse action, its targets and its value."""
    work = rig.policy.evaluations[-1].proposal.work
    assert isinstance(work, EntityAction)
    assert work.named_ids == frozenset(), "the caller named nothing, so a refusal names nothing"
    return work.kind, [entity.entity_id for entity in work.entities], work.value


async def test_undo_proposes_the_inverse_for_exactly_what_the_action_changed() -> None:
    # "Turn on the lights" found the hallway light on already. Taking it back must not switch
    # that one OFF: it was not this action that turned it on.
    rig = Rig()
    rig.shows(make_state(HALLWAY, "on"))
    await _acted(rig, turn_on(CEILING, HALLWAY), HouseService.LIGHT_TURN_ON)
    rig.approves(CEILING, service=LIGHT_OFF, tool=EntryPoint.UNDO)

    envelope = await _undo(rig)

    assert _put_to_policy(rig) == (ActionKind.TURN_OFF, [CEILING], None)
    asked = rig.policy.evaluations[-1]
    assert (asked.proposal.tool, asked.ref.undo_of) == (EntryPoint.UNDO, "the-action")
    assert (envelope.status, envelope.say) == (EnvelopeStatus.OK, "Undone.")
    assert envelope.detail == {"changed": [CEILING], "failed": [], "replayed": False}
    assert [admitted.tool for admitted, _ in rig.guard.admitted] == ["act", "undo"]


@pytest.mark.parametrize(
    ("before", "request_", "service", "inverse"),
    [
        pytest.param(
            make_state(CEILING, "on", brightness=128),
            _request(ActionKind.SET_BRIGHTNESS, CEILING, value=80),
            HouseService.LIGHT_TURN_ON,
            (ActionKind.SET_BRIGHTNESS, [CEILING], 50),
            id="a brightness of 128 in 255 is asked back as 50 per cent",
        ),
        pytest.param(
            make_state(CEILING, "on", brightness=1),
            _request(ActionKind.SET_BRIGHTNESS, CEILING, value=80),
            HouseService.LIGHT_TURN_ON,
            (ActionKind.SET_BRIGHTNESS, [CEILING], 1),
            id="a night light at its lowest level is not switched off",
        ),
        pytest.param(
            make_state(CEILING, "off"),
            _request(ActionKind.SET_BRIGHTNESS, CEILING, value=80),
            HouseService.LIGHT_TURN_ON,
            (ActionKind.TURN_OFF, [CEILING], None),
            id="a light that was off before it was dimmed goes off again",
        ),
        pytest.param(
            make_state(SPEAKER, "playing", volume_level=0.3),
            _request(ActionKind.SET_VOLUME, SPEAKER, value=60),
            HouseService.MEDIA_VOLUME_SET,
            (ActionKind.SET_VOLUME, [SPEAKER], 30.0),
            id="a volume level of 0.3 is asked back as 30",
        ),
    ],
)
async def test_the_old_value_is_asked_back_in_the_unit_the_action_takes(
    before: EntityState,
    request_: ActRequest,
    service: HouseService,
    inverse: tuple[ActionKind, list[EntityId], float | None],
) -> None:
    # Home Assistant keeps a brightness as 0..255 and a volume as 0..1; `act` takes per cent.
    # Hand the raw attribute back and "undo" sets the lamp to 100 % and says "Undone.".
    rig = Rig()
    rig.shows(before)
    await _acted(rig, request_, service)
    rig.approves(
        *request_.targets.entity_ids,
        service=service,
        data=_DATA.get(service),
        tool=EntryPoint.UNDO,
    )

    await _undo(rig)

    assert _put_to_policy(rig) == inverse


LOUNGE_SPEAKER, LOUNGE_TV = Elm.lounge_speaker, EntityId("media_player.lounge_tv")
"""A player that takes a volume and cannot mute, and one that can mute, in one room."""


@pytest.mark.parametrize(
    ("level", "kind", "inverse"),
    [
        (0.25, ActionKind.MUTE, (ActionKind.UNMUTE, [LOUNGE_SPEAKER], None)),
        (0.0, ActionKind.UNMUTE, (ActionKind.MUTE, [LOUNGE_SPEAKER], None)),
        (0.2, ActionKind.UNMUTE, (ActionKind.SET_VOLUME, [LOUNGE_SPEAKER], 20.0)),
    ],
    ids=[
        "a mute is put back by an unmute, which sets the volume it had again",
        "an unmute of a player at 0 is put back by a mute",
        "an unmute of a player that was not at 0 is put back by the volume it had",
    ],
)
async def test_a_player_that_cannot_mute_is_put_back_by_its_volume(
    level: float, kind: ActionKind, inverse: tuple[ActionKind, list[EntityId], float | None]
) -> None:
    # Both are a volume the player is sent, so its volume, not `is_volume_muted`, says how it was.
    rig = Rig()
    rig.shows(make_state(LOUNGE_SPEAKER, "idle", volume_level=level))
    await _acted(rig, _request(kind, LOUNGE_SPEAKER), HouseService.MEDIA_VOLUME_SET)
    volume = HouseService.MEDIA_VOLUME_SET
    rig.approves(LOUNGE_SPEAKER, service=volume, data=_DATA[volume], tool=EntryPoint.UNDO)

    await _undo(rig)

    assert _put_to_policy(rig) == inverse


async def test_a_mute_of_both_kinds_of_player_is_put_back_by_one_unmute() -> None:
    # The TV was unmuted and the speaker at 25 %: ONE inverse puts back both, as the unmute sets
    # the speaker's volume again. Read as a volume and a flag, the two would be `not_undoable`.
    rig = Rig()
    tv_on = make_state(LOUNGE_TV, "on", is_volume_muted=False)
    rig.shows(make_state(LOUNGE_SPEAKER, "idle", volume_level=0.25), tv_on)
    mute = _request(ActionKind.MUTE, LOUNGE_SPEAKER, LOUNGE_TV)
    await _acted(rig, mute, HouseService.MEDIA_VOLUME_SET)
    unmute: JsonObject = {"is_volume_muted": False}
    mute_service = HouseService.MEDIA_VOLUME_MUTE
    rig.approves(LOUNGE_SPEAKER, LOUNGE_TV, service=mute_service, data=unmute, tool=EntryPoint.UNDO)

    envelope = await _undo(rig)

    kind, entity_ids, value = _put_to_policy(rig)
    assert (kind, sorted(entity_ids), value) == (
        ActionKind.UNMUTE,
        [LOUNGE_SPEAKER, LOUNGE_TV],
        None,
    )
    assert rig.policy.evaluations[-1].proposal.volumes_before_mute == {LOUNGE_SPEAKER: 25.0}
    assert envelope.status is EnvelopeStatus.OK


@pytest.mark.parametrize("since", ["nothing", "another client unmuted it"])
async def test_undo_of_a_mute_sets_back_the_volume_that_mute_found(since: str) -> None:
    # As the undo of a `set_volume` does: the volume it read itself before it ran. Another
    # client's `unmute` spends the server's memory of the player; it must not spend this.
    rig = Rig()
    volume = HouseService.MEDIA_VOLUME_SET
    rig.shows(make_state(LOUNGE_SPEAKER, "idle", volume_level=0.25))
    await _acted(rig, _request(ActionKind.MUTE, LOUNGE_SPEAKER), volume)
    if since != "nothing":
        rig.shows(make_state(LOUNGE_SPEAKER, "idle", volume_level=0.0))
        back: JsonObject = {"volume_level": 0.25}
        rig.approves(LOUNGE_SPEAKER, service=volume, data=back, decision_id="theirs")
        theirs = ActRequest(
            ActionKind.UNMUTE, TargetSelector((LOUNGE_SPEAKER,)), IdempotencyKey("turn-2-call-1")
        )
        answer = final(await rig.control.act(ctx(client=lounge_node()), theirs, FIRST))
        assert answer.status is EnvelopeStatus.OK
        assert rig.deps.muted.remembered() == {}
    rig.approves(LOUNGE_SPEAKER, service=volume, data=_DATA[volume], tool=EntryPoint.UNDO)

    envelope = await _undo(rig)

    assert _put_to_policy(rig) == (ActionKind.UNMUTE, [LOUNGE_SPEAKER], None)
    assert rig.policy.evaluations[-1].proposal.volumes_before_mute == {LOUNGE_SPEAKER: 25.0}
    assert (envelope.status, envelope.say) == (EnvelopeStatus.OK, "Undone.")


@pytest.mark.parametrize(("later_s", "reason"), [(299, None), (300, ReasonCode.NOTHING_TO_UNDO)])
async def test_an_action_can_be_taken_back_for_five_minutes_and_no_longer(
    later_s: float, reason: ReasonCode | None
) -> None:
    # "Undo that" an hour later must not switch off a light somebody else has turned on since.
    rig = Rig()
    await _acted(rig, turn_on(CEILING), HouseService.LIGHT_TURN_ON)
    rig.approves(CEILING, service=LIGHT_OFF, tool=EntryPoint.UNDO)
    await rig.clock.advance(later_s)

    envelope = await _undo(rig)

    assert envelope.reason is reason
    assert len(rig.runner.executed) == (1 if reason else 2)


async def _a_routine(rig: Rig) -> None:
    rig.approves(Elm.goodnight, service=HouseService.SCRIPT_TURN_ON, tool=EntryPoint.RUN_ROUTINE)
    await rig.control.run_routine(ctx(), routine(), FIRST)


async def _two_lights_that_were_not_alike(rig: Rig) -> None:
    rig.shows(make_state(CEILING, "on", brightness=128), make_state(HALLWAY, "off"))
    dim = _request(ActionKind.SET_BRIGHTNESS, CEILING, HALLWAY, value=20)
    await _acted(rig, dim, HouseService.LIGHT_TURN_ON)


async def _a_mute_of_a_player_whose_volume_was_unknown(rig: Rig) -> None:
    rig.shows(make_state(LOUNGE_SPEAKER, "idle"))  # no volume said: none to set back
    await _acted(rig, _request(ActionKind.MUTE, LOUNGE_SPEAKER), HouseService.MEDIA_VOLUME_SET)


async def _nothing(rig: Rig) -> None:
    del rig


@pytest.mark.parametrize(
    ("last_action", "reason", "say"),
    [
        (_a_routine, ReasonCode.NOT_UNDOABLE, "I can't undo that."),
        (_two_lights_that_were_not_alike, ReasonCode.NOT_UNDOABLE, "I can't undo that."),
        (
            _a_mute_of_a_player_whose_volume_was_unknown,
            ReasonCode.NOT_UNDOABLE,
            "I can't undo that.",
        ),
        (_nothing, ReasonCode.NOTHING_TO_UNDO, "There is nothing to undo."),
    ],
)
async def test_what_cannot_be_put_back_is_refused_in_words_that_say_which(
    last_action: Callable[[Rig], Awaitable[None]], reason: ReasonCode, say: str
) -> None:
    # The two sentences send a person two different ways: try something else, or never mind.
    rig = Rig()
    await last_action(rig)
    ran = len(rig.runner.executed)

    envelope = await _undo(rig)

    assert (envelope.status, envelope.reason, envelope.say) == (EnvelopeStatus.REFUSED, reason, say)
    assert len(rig.runner.executed) == ran


async def test_an_action_is_undone_once_and_only_the_key_that_undid_it_may_ask_again() -> None:
    rig = Rig()
    await _acted(rig, turn_on(CEILING), HouseService.LIGHT_TURN_ON)
    for _ in range(2):
        rig.approves(CEILING, service=LIGHT_OFF, tool=EntryPoint.UNDO)

    undone = await _undo(rig, "undo-1")
    said_again = await _undo(rig, "undo-2")  # "undo" a second time would turn the light ON again
    sent_again = await _undo(rig, "undo-1")  # the node never got the answer: it is given again

    assert (undone.say, sent_again.say) == ("Undone.", "Undone.")
    assert sent_again.detail is not None and sent_again.detail["replayed"] is True
    assert said_again.reason is ReasonCode.NOTHING_TO_UNDO
    # The action and ONE undo: the refused undo and the repeated one were never put to policy.
    assert len(rig.policy.evaluations) == 2


async def test_two_undos_in_flight_under_two_keys_run_the_inverse_once() -> None:
    # Both calls read the memory before either reached the executor (the decision record of
    # each takes a second to write), so both saw "not undone yet". A relative inverse (volume,
    # a toggle) run twice is audible; the claim just before the run lets one of them through.
    rig = Rig()
    await _acted(rig, turn_on(CEILING), HouseService.LIGHT_TURN_ON)
    for _ in range(2):
        rig.approves(CEILING, service=LIGHT_OFF, tool=EntryPoint.UNDO)
    rig.audit.delay_s = 1.0

    calls = [
        asyncio.ensure_future(rig.control.undo(ctx(), UndoRequest(IdempotencyKey(key)), FIRST))
        for key in ("undo-1", "undo-2")
    ]
    await rig.clock.advance(1.0)

    answers = [final(answered(call)) for call in calls]
    assert [answer.reason for answer in answers] == [None, ReasonCode.NOTHING_TO_UNDO]
    assert len(rig.runner.executed) == 2, "the action, and ONE inverse"


async def test_an_undo_the_executor_refused_as_a_key_conflict_leaves_the_action_undoable() -> None:
    # A node reused the key of the action for its undo: same key, other arguments. Nothing ran,
    # so the person who says "undo" once more (a new key) must still get the light switched off.
    rig = Rig()
    await _acted(rig, turn_on(CEILING), HouseService.LIGHT_TURN_ON)
    for _ in range(2):
        rig.approves(CEILING, service=LIGHT_OFF, tool=EntryPoint.UNDO)
    rig.runner.error = IdempotencyConflictError("the key was used with other arguments")

    refused = await _undo(rig, "turn-1-call-1")
    rig.runner.error = None
    undone = await _undo(rig, "undo-2")

    assert refused.reason is ReasonCode.IDEMPOTENCY_CONFLICT
    assert (undone.status, undone.say) == (EnvelopeStatus.OK, "Undone.")


async def test_an_answer_the_executor_replayed_does_not_change_what_undo_puts_back() -> None:
    # The node lost the answer and sent the call again. By now the mirror shows the light ON, so
    # a "before" read for the replay would say there is nothing to put back. The answer memory
    # has lost it too (evicted), so the call is decided again and the EXECUTOR replays its run.
    rig = Rig(answers_kept=0)
    await _acted(rig, turn_on(CEILING), HouseService.LIGHT_TURN_ON)
    rig.shows(make_state(CEILING, "on"))
    rig.runner.replaying = True
    rig.approves(CEILING)
    again = final(await rig.control.act(ctx(), turn_on(CEILING), FIRST))
    rig.runner.replaying = False
    rig.approves(CEILING, service=LIGHT_OFF, tool=EntryPoint.UNDO)

    envelope = await _undo(rig)

    assert again.detail is not None
    assert again.detail["replayed"] is True
    assert _put_to_policy(rig) == (ActionKind.TURN_OFF, [CEILING], None)
    assert envelope.say == "Undone."


async def test_a_run_that_outlived_what_is_remembered_of_it_and_changed_nothing_just_ends() -> None:
    # Its own entry has expired, and the client's place is empty: what it asked for since was
    # taken back, for it reached nothing.
    clock, client_id, ref = FakeClock(), lounge_node().client_id, actuation_ref("turn-1")
    memory = UndoMemory(clock, RecordingTelemetry())
    slow, dropped, key = DecisionId("slow"), DecisionId("dropped"), IdempotencyKey("undo-1")
    memory.begin(client_id, ref, slow)
    await clock.advance(UNDO_WINDOW_S)
    assert memory.last(client_id, key) is None
    memory.begin(client_id, ref, dropped)
    memory.drop(client_id, dropped)
    done = EntityOutcome(CEILING, HouseService.LIGHT_TURN_ON, CallStatus.EXECUTED)
    report = ExecutionReport(slow, (done,), clock.now(), clock.now())

    memory.after_run(client_id, ref, report, {}, dispatched=clock.monotonic())

    assert memory.last(client_id, key) is None
