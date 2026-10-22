"""The reach generator: whom it asks about, what it asks, and that asking is all it can do."""

from __future__ import annotations

import dataclasses

import pytest

from haso_house.domain import (
    ENTRY_POINTS,
    SERVICE_DATA,
    ActionKind,
    AreaId,
    Client,
    ClientId,
    ClientKind,
    EntityAction,
    EntryPoint,
    HouseService,
    HouseSnapshot,
    LookPart,
    Mount,
    PolicyExplanation,
    ProposedAction,
    RoutineRun,
    Scope,
    TurnClaims,
    VerdictRule,
)
from haso_house.policy import KeyAloneReach, reach
from haso_house.testing import (
    Elm,
    FakeClock,
    SequentialIdSource,
    elm_clients,
    elm_policy,
    elm_snapshot,
    kitchen_node,
)
from tests.policy_document_reach.reach_script import generate_with, within_reach

SNAPSHOT = elm_snapshot(FakeClock())
DOCUMENT = elm_policy()
_, _, WHITE = DOCUMENT.clamps
KITCHEN = kitchen_node()
EVERY_CLIENT = tuple(entry.client for entry in elm_clients().entries)
ACTUATABLE_DOMAINS = {service.domain for service in HouseService}


def _asked_by_the_kitchen() -> list[ProposedAction]:
    _, policy = generate_with({}, (KITCHEN,), DOCUMENT, SNAPSHOT)
    return policy.explained


def _entity_questions(proposals: list[ProposedAction]) -> list[tuple[ProposedAction, EntityAction]]:
    return [(p, p.work) for p in proposals if isinstance(p.work, EntityAction)]


def test_every_question_is_a_clean_attended_turn_outside_any_session() -> None:
    proposals = _asked_by_the_kitchen()

    assert proposals
    assert {proposal.claims for proposal in proposals} == {TurnClaims.attended()}
    assert {proposal.session_tainted for proposal in proposals} == {False}
    assert {proposal.client for proposal in proposals} == {KITCHEN}


def test_nothing_is_ever_evaluated_so_no_approval_can_exist() -> None:
    # `evaluate` is the only call that can answer with an approval. The generator only explains.
    _, policy = generate_with({}, (KITCHEN,), DOCUMENT, SNAPSHOT)

    assert policy.explained
    assert policy.evaluations == []


def test_every_entity_a_service_could_target_is_asked_about_with_every_action_kind() -> None:
    questions = _entity_questions(_asked_by_the_kitchen())
    asked = {(work.entities[0].entity_id, work.kind, work.look) for _, work in questions}
    looks = {work.look for _, work in questions if work.kind is ActionKind.SET_LIGHT}

    expected = {
        (entity.entity_id, kind, look)
        for entity in SNAPSHOT.entities.values()
        if entity.domain in ACTUATABLE_DOMAINS
        for kind in ActionKind
        for look in (looks if kind is ActionKind.SET_LIGHT else {None})
    }
    assert asked == expected
    assert len(questions) == len(expected), "a question was asked twice"
    # A look is asked about part by part, so that a line says which part a key reaches alone.
    parts = {look.parts for look in looks if look is not None}
    assert parts == {frozenset({LookPart.COLOR_TEMP}), frozenset({LookPart.COLOR})}
    # The client's own scopes are NOT consulted first: the engine decides what is out of scope,
    # and a generator that filtered would hide the day the engine got it wrong.
    about = {entity_id for entity_id, _, _ in asked}
    assert {Elm.lounge_lamp, Elm.door_release, Elm.garage_door, Elm.goodnight} <= about
    # What no service of the frozen table can target is not asked about at all.
    assert not {Elm.front_door, Elm.server_rack, Elm.kitchen_button} & about


def test_an_entity_question_is_one_entity_named_outright_through_act() -> None:
    for proposal, work in _entity_questions(_asked_by_the_kitchen()):
        (entity,) = work.entities
        assert proposal.tool is EntryPoint.ACT
        assert work.named_ids == {entity.entity_id}
        assert SNAPSHOT.entities[entity.entity_id] is entity


def test_every_routine_of_the_document_is_asked_as_a_routine_run() -> None:
    routines = [p for p in _asked_by_the_kitchen() if isinstance(p.work, RoutineRun)]

    assert [(p.tool, p.work) for p in routines] == [
        (EntryPoint.RUN_ROUTINE, RoutineRun(routine.routine_id)) for routine in DOCUMENT.routines
    ]


def test_a_kind_that_needs_a_value_is_asked_with_one_the_frozen_service_table_accepts() -> None:
    questions = _entity_questions(_asked_by_the_kitchen())
    values = {work.kind: work.value for _, work in questions}
    field = {
        ActionKind.SET_BRIGHTNESS: SERVICE_DATA[HouseService.LIGHT_TURN_ON]["brightness_pct"],
        ActionKind.SET_TEMPERATURE: SERVICE_DATA[HouseService.CLIMATE_SET_TEMPERATURE][
            "temperature"
        ],
        ActionKind.SET_HVAC_MODE: SERVICE_DATA[HouseService.CLIMATE_SET_HVAC_MODE]["hvac_mode"],
        ActionKind.SET_POSITION: SERVICE_DATA[HouseService.COVER_SET_POSITION]["position"],
    }

    for kind, spec in field.items():
        assert spec.accepts(values[kind]), kind
    volume = values[ActionKind.SET_VOLUME]
    assert isinstance(volume, float)
    assert SERVICE_DATA[HouseService.MEDIA_VOLUME_SET]["volume_level"].accepts(volume / 100)
    assert values[ActionKind.TURN_ON] is None


def test_a_client_that_cannot_call_an_actuating_tool_is_never_asked_about() -> None:
    read_only = Client(
        ClientId("study-display"), ClientKind.VOICE, frozenset({Scope.HOUSE_READ}), AreaId("study")
    )
    clients = (*EVERY_CLIENT, read_only)
    assert {client.kind for client in clients} == set(ClientKind)

    _, policy = generate_with({}, clients, DOCUMENT, SNAPSHOT)

    # Not the operator, not the automation, not the suspended node, not the read-only display.
    assert {proposal.client.client_id for proposal in policy.explained} == {
        "kitchen-node",
        "lounge-node",
    }


def test_each_tool_is_asked_about_on_its_own_entry_of_the_catalogue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Today `act` and `run_routine` open with the same scope. The day they do not, a key that
    # holds only one of the two must keep its half of the list.
    own_scope = dataclasses.replace(ENTRY_POINTS[EntryPoint.RUN_ROUTINE], scope=Scope.NODE_SELF)
    monkeypatch.setattr(reach, "ENTRY_POINTS", {**ENTRY_POINTS, EntryPoint.RUN_ROUTINE: own_scope})
    runs_routines = Client(
        ClientId("hallway-panel"), ClientKind.VOICE, frozenset({Scope.NODE_SELF}), AreaId("hallway")
    )
    acts = Client(
        ClientId("study-node"), ClientKind.VOICE, frozenset({Scope.HOUSE_ACT}), AreaId("study")
    )

    _, policy = generate_with({}, (runs_routines, acts), DOCUMENT, SNAPSHOT)

    asked = {(proposal.client.client_id, type(proposal.work)) for proposal in policy.explained}
    assert asked == {("hallway-panel", RoutineRun), ("study-node", EntityAction)}


def test_a_tool_on_a_mount_that_does_not_serve_the_clients_kind_is_not_asked_about(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No scope a voice key may hold opens an operator tool today. The mount is checked all the
    # same, exactly as admission checks it, and not left to that coincidence.
    moved = dataclasses.replace(ENTRY_POINTS[EntryPoint.RUN_ROUTINE], mount=Mount.OPERATOR)
    monkeypatch.setattr(reach, "ENTRY_POINTS", {**ENTRY_POINTS, EntryPoint.RUN_ROUTINE: moved})

    _, policy = generate_with({}, (KITCHEN,), DOCUMENT, SNAPSHOT)

    assert {type(proposal.work) for proposal in policy.explained} == {EntityAction}


def test_asking_through_act_and_run_routine_covers_every_tool_that_can_change_the_house() -> None:
    # The fast path and `undo` propose the same entity actions as `act` (an undo only on targets
    # its caller has just changed), and an agent scene's run proposes `act` of each of its lights,
    # each part judged as that `act` (a scene a sentence names rides the fast path). The list
    # stays complete only while all three are admitted exactly as `act` is and no sixth
    # actuating tool exists; the day either changes, this goes red and the generator has to
    # learn the new question.
    act = ENTRY_POINTS[EntryPoint.ACT]

    for like_act in (EntryPoint.HANDLE_UTTERANCE, EntryPoint.UNDO, EntryPoint.RUN_SCENE):
        assert (ENTRY_POINTS[like_act].mount, ENTRY_POINTS[like_act].scope) == (
            act.mount,
            act.scope,
        )
    assert {spec.name for spec in ENTRY_POINTS.values() if spec.actuates} == {
        EntryPoint.ACT,
        EntryPoint.RUN_ROUTINE,
        EntryPoint.HANDLE_UTTERANCE,
        EntryPoint.UNDO,
        EntryPoint.RUN_SCENE,
    }


def test_operators_automations_and_suspended_nodes_have_no_reach_whatever_the_engine_says() -> None:
    class ApprovesEverything:
        """The worst engine imaginable: whatever it is asked about is within reach."""

        def explain(self, proposal: ProposedAction, snapshot: HouseSnapshot) -> PolicyExplanation:
            del snapshot
            work = proposal.work
            asked = Elm.goodnight if isinstance(work, RoutineRun) else work.entities[0].entity_id
            rule, light_on = VerdictRule.KEY_ALONE_AREA, HouseService.LIGHT_TURN_ON
            return within_reach(asked, rule, light_on, clamp=WHITE)  # a white bounded, at least

    generator = KeyAloneReach(ApprovesEverything(), SequentialIdSource())

    entries = generator.generate(EVERY_CLIENT, DOCUMENT, SNAPSHOT)

    assert {entry.client_id for entry in entries} == {"kitchen-node", "lounge-node"}
