from __future__ import annotations

from haso_house.domain import (
    ENTRY_POINTS,
    KIND_SCOPES,
    MOUNT_CLIENT_KINDS,
    EntryPoint,
    Mount,
    RateBucket,
    Scope,
    tools_of,
)


def test_every_tool_name_has_access_rules() -> None:
    assert set(ENTRY_POINTS) == set(EntryPoint)


def test_the_operator_mount_is_read_only_and_needs_the_operator_scope() -> None:
    specs = tools_of(Mount.OPERATOR)

    assert [spec.name.value for spec in specs] == [
        "registry_list", "entity_get", "history", "logbook", "system_log", "audit_tail",
        "policy_explain",
    ]  # fmt: skip
    assert all(spec.scope is Scope.OPERATOR_READ and not spec.actuates for spec in specs)
    assert all(spec.bucket is RateBucket.OPERATOR for spec in specs)


def test_the_tools_that_actuate_are_pinned_and_all_need_house_act() -> None:
    actuating = {name for name, spec in ENTRY_POINTS.items() if spec.actuates}

    assert actuating == {
        EntryPoint.HANDLE_UTTERANCE,
        EntryPoint.ACT,
        EntryPoint.RUN_ROUTINE,
        EntryPoint.UNDO,
        EntryPoint.RUN_SCENE,
    }
    assert all(ENTRY_POINTS[name].scope is Scope.HOUSE_ACT for name in actuating)
    assert all(ENTRY_POINTS[name].bucket is RateBucket.HOUSE_ACT for name in actuating)


def test_the_harness_only_tools_are_never_meant_for_a_language_model() -> None:
    harness_only = {name for name, spec in ENTRY_POINTS.items() if spec.harness_only}

    assert harness_only == {
        EntryPoint.HANDLE_UTTERANCE,
        EntryPoint.NODE_HELLO,
        EntryPoint.OUTBOX_ACK,
        EntryPoint.RESOURCE_OUTBOX,
    }


def test_every_entry_point_is_reachable_by_a_kind_that_may_hold_its_scope() -> None:
    for name, spec in ENTRY_POINTS.items():
        kinds = MOUNT_CLIENT_KINDS[spec.mount]
        assert any(spec.scope in KIND_SCOPES[kind] for kind in kinds), name


def test_only_the_thirty_second_polls_skip_the_audit_trail_when_they_succeed() -> None:
    unaudited = {name for name, spec in ENTRY_POINTS.items() if not spec.audited}

    assert unaudited == {EntryPoint.NODE_HELLO, EntryPoint.RESOURCE_OUTBOX}
    assert not {name for name in unaudited if ENTRY_POINTS[name].actuates}


def test_the_household_mount_reads_with_one_scope_and_writes_with_another() -> None:
    # Notes and list items are read back to a language model as third-party text: a key that may
    # only READ the household and could still write would be a stored prompt injection.
    specs = {spec.name: spec for spec in tools_of(Mount.HOUSEHOLD)}

    assert {name: (spec.scope, spec.bucket) for name, spec in specs.items()} == {
        EntryPoint.AGENDA: (Scope.HOUSEHOLD_READ, RateBucket.HOUSE_READ),
        EntryPoint.NOTES_SEARCH: (Scope.HOUSEHOLD_READ, RateBucket.HOUSE_READ),
        EntryPoint.NOTES_READ: (Scope.HOUSEHOLD_READ, RateBucket.HOUSE_READ),
        EntryPoint.NOTES_APPEND: (Scope.HOUSEHOLD_WRITE, RateBucket.HOUSEHOLD_WRITE),
        EntryPoint.TODO_LIST: (Scope.HOUSEHOLD_READ, RateBucket.HOUSE_READ),
        EntryPoint.TODO_ADD: (Scope.HOUSEHOLD_WRITE, RateBucket.HOUSEHOLD_WRITE),
        EntryPoint.TODO_DONE: (Scope.HOUSEHOLD_WRITE, RateBucket.HOUSEHOLD_WRITE),
        EntryPoint.SEND_TO_PHONE: (Scope.HOUSEHOLD_WRITE, RateBucket.HOUSEHOLD_WRITE),
        EntryPoint.SAY_IN_ROOM: (Scope.HOUSEHOLD_WRITE, RateBucket.HOUSEHOLD_WRITE),
    }
    assert not {name for name, spec in specs.items() if spec.actuates}
