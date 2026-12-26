"""`save_scene` on the doubles: the paths the real server reaches too seldom to show there.

A key edited while the person thought, a house that is not synced, a transport that cannot carry
the question, a caller with no room, the mint cap, a question nobody answered, and what a
retry costs when its challenge is gone. Everything else is shown end to end in tests/e2e.
"""

from __future__ import annotations

from dataclasses import replace

from haso_house.domain import (
    AgentScene,
    AreaId,
    AuditEvent,
    AuditKind,
    ClientId,
    ConfirmationKind,
    ConfirmationRound,
    EntityRef,
    EntryPoint,
    IdempotencyKey,
    PendingConfirmation,
    ReasonCode,
    SaveSceneRequest,
    SceneId,
    SceneLight,
    SoftAnswer,
    ToolEnvelope,
    ToolOutcome,
    UndoRequest,
    WitnessScope,
)
from haso_house.testing import (
    ELM_EPOCH,
    KITCHEN_NODE_KEY,
    Elm,
    InMemorySceneStore,
    RecordingOutboxCue,
    client_entry,
    clients_document,
    elm_policy,
    kitchen_node,
    voice_client,
)
from haso_house.usecases import AgentScenes, SceneService
from tests.usecases_actuation.rig import FIRST, Rig, ctx, turn_on

DATE_NIGHT = SaveSceneRequest("date night")


def service(rig: Rig) -> tuple[SceneService, InMemorySceneStore]:
    store = InMemorySceneStore()
    book = AgentScenes(store, rig.policy, RecordingOutboxCue(), rig.clock, rig.telemetry, most=5)
    policy = elm_policy()
    scenes = SceneService(rig.deps, book, routines=policy.routines, clamps=policy.clamps)
    return scenes, store


def asked(outcome: ToolOutcome) -> PendingConfirmation:
    assert isinstance(outcome, PendingConfirmation), outcome
    assert outcome.challenge.binding.kind is ConfirmationKind.SOFT
    return outcome


def final(outcome: ToolOutcome) -> tuple[str, str | None]:
    assert isinstance(outcome, ToolEnvelope), outcome
    return outcome.status.value, None if outcome.reason is None else outcome.reason.value


def yes(
    question: PendingConfirmation, answer: SoftAnswer | None = SoftAnswer.ACCEPTED
) -> ConfirmationRound:
    return ConfirmationRound(challenge_id=question.challenge.challenge_id, answer=answer)


async def test_a_yes_from_a_key_edited_while_the_person_thought_keeps_nothing() -> None:
    rig = Rig()
    scenes, store = service(rig)
    question = asked(await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, FIRST))
    narrowed = replace(kitchen_node(), witness_scope=WitnessScope())
    rig.clients.replace(clients_document(client_entry(narrowed, KITCHEN_NODE_KEY), serial=4))

    answer = await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, yes(question))

    assert final(answer) == ("refused", "policy_changed")
    assert store.scenes == ()
    assert (
        rig.records(AuditKind.CHALLENGE, AuditEvent.REFUSED)[-1].reason is ReasonCode.POLICY_CHANGED
    )


async def test_a_yes_from_a_key_revoked_while_the_person_thought_keeps_nothing() -> None:
    rig = Rig()
    scenes, store = service(rig)
    question = asked(await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, FIRST))
    rig.clients.replace(clients_document(serial=4))

    answer = await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, yes(question))

    assert final(answer) == ("refused", "client_suspended")
    assert store.scenes == ()


async def test_a_retry_with_no_answer_asks_once_more_with_the_time_left() -> None:
    rig = Rig()
    scenes, _ = service(rig)
    question = asked(await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, FIRST))
    await rig.clock.advance(10.0)

    again = asked(
        await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, yes(question, None))
    )

    assert again.challenge.challenge_id == question.challenge.challenge_id
    assert again.envelope.detail == {"kind": "soft", "expires_in_s": 35}


async def test_a_retry_whose_challenge_is_gone_is_charged_and_refused() -> None:
    rig = Rig()
    scenes, store = service(rig)
    question = asked(await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, FIRST))
    rig.challenges.cancel(question.challenge.challenge_id)

    answer = await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, yes(question))

    assert final(answer) == ("refused", "challenge_unknown")
    assert "charge" in rig.journal
    assert store.scenes == ()


async def test_a_retry_that_is_out_of_tokens_is_answered_rate_limited() -> None:
    rig = Rig()
    scenes, _ = service(rig)
    question = asked(await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, FIRST))
    rig.challenges.cancel(question.challenge.challenge_id)
    rig.guard.charge_refusal = ToolEnvelope.because(ReasonCode.RATE_LIMITED)

    answer = await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, yes(question))

    assert final(answer) == ("refused", "rate_limited")


async def test_without_a_synced_house_nothing_is_asked() -> None:
    rig = Rig()
    scenes, _ = service(rig)
    rig.house.replace(None)

    answer = await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, FIRST)

    assert final(answer) == ("unavailable", "house_not_synced")


async def test_a_transport_that_cannot_carry_the_question_cannot_save() -> None:
    rig = Rig()
    scenes, _ = service(rig)

    answer = await scenes.save_scene(
        ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, ConfirmationRound(supported=False)
    )

    assert final(answer) == ("refused", "confirmation_unsupported")


async def test_the_mint_cap_holds_for_the_question_of_a_save() -> None:
    rig = Rig()
    scenes, _ = service(rig)
    rig.limiter.mints_left = 0

    answer = await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, FIRST)

    assert final(answer) == ("refused", "challenge_mint_limited")


async def test_a_caller_with_no_room_must_name_one() -> None:
    rig = Rig()
    scenes, _ = service(rig)
    roomless = replace(voice_client("hall-panel", witness_areas=("lounge",)), area=None)

    nothing = await scenes.save_scene(
        ctx(EntryPoint.SAVE_SCENE, client=roomless), DATE_NIGHT, FIRST
    )
    named = await scenes.save_scene(
        ctx(EntryPoint.SAVE_SCENE, client=roomless), SaveSceneRequest("date night", "lounge"), FIRST
    )

    assert final(nothing) == ("miss", "no_match")
    assert asked(named).envelope.say == "Shall I save the Lounge as date night?"


async def test_the_tool_is_fixed_by_the_use_case_whatever_the_adapter_wrote() -> None:
    rig = Rig()
    scenes, _ = service(rig)

    await scenes.save_scene(ctx(EntryPoint.ACT), DATE_NIGHT, FIRST)

    (record,) = rig.records(AuditKind.CHALLENGE, AuditEvent.MINTED)
    assert record.tool is EntryPoint.SAVE_SCENE


async def test_a_call_admission_turns_away_is_concluded_and_asks_nobody() -> None:
    rig = Rig()
    scenes, _ = service(rig)
    rig.guard.refusal = ToolEnvelope.because(ReasonCode.RATE_LIMITED)

    answer = await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, FIRST)

    assert final(answer) == ("refused", "rate_limited")
    assert not rig.records(AuditKind.CHALLENGE)


async def test_a_house_that_lost_its_lights_meanwhile_is_answered_as_it_now_is() -> None:
    rig = Rig()
    scenes, store = service(rig)
    question = asked(await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, FIRST))
    rig.shows(
        *(
            replace(state, state="unavailable")
            for state in rig.house.snapshot().states.values()
            if state.entity_id.startswith("light.kitchen")
        )
    )

    answer = await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, yes(question))

    assert final(answer) == ("unavailable", "house_unavailable")
    assert store.scenes == ()


async def test_a_file_fuller_than_the_server_knew_is_full_at_the_yes() -> None:
    # Another writer filled the file since the poll last read it: the file's count rules.
    rig = Rig()
    scenes, store = service(rig)
    question = asked(await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, FIRST))
    kept = _five_other_scenes()
    store.edit(kept)

    answer = await scenes.save_scene(ctx(EntryPoint.SAVE_SCENE), DATE_NIGHT, yes(question))

    assert final(answer) == ("refused", "too_many_scenes")
    assert store.scenes == kept


async def test_undo_after_a_save_never_reaches_the_lights_set_before_it() -> None:
    # "Undone.", said of the lamp, reads as: the scene is not kept. It is.
    rig = Rig()
    rig.approves(Elm.kitchen_ceiling)
    await rig.control.act(ctx(), turn_on(Elm.kitchen_ceiling), FIRST)
    scenes, store = service(rig)
    undo = UndoRequest(IdempotencyKey("undo-1"))

    question = asked(await scenes.save_scene(ctx(), DATE_NIGHT, FIRST))
    declined = await scenes.save_scene(ctx(), DATE_NIGHT, yes(question, SoftAnswer.DECLINED))
    still = rig.deps.undo.last(kitchen_node().client_id, undo.idempotency_key)
    question = asked(await scenes.save_scene(ctx(), DATE_NIGHT, FIRST))
    saved = await scenes.save_scene(ctx(), DATE_NIGHT, yes(question))
    refused = await rig.control.undo(ctx(), undo, FIRST)

    assert final(declined) == ("refused", "confirmation_declined")
    assert still is not None, "nothing was saved, so the lamp is still the last action"
    assert final(saved) == ("ok", None)
    assert final(refused) == ("refused", "not_undoable")
    assert len(rig.runner.executed) == 1
    assert len(await store.load()) == 1


def _five_other_scenes() -> tuple[AgentScene, ...]:
    """Five scenes of other names, as another writer of the file could leave them."""
    light = (SceneLight(EntityRef("light", "hue", "elm-kitchen-table"), on=False),)
    return tuple(
        AgentScene(
            SceneId(f"sc-{name}"),
            name,
            AreaId("kitchen"),
            light,
            ELM_EPOCH,
            ClientId("kitchen-node"),
        )
        for name in ("one", "two", "three", "four", "five")
    )
