from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import (
    ENTRY_POINTS,
    KIND_SCOPES,
    MOUNT_CLIENT_KINDS,
    Client,
    ClientKind,
    EntryKind,
    EntryPoint,
    Mount,
    RateBucket,
    ReasonCode,
    Scope,
    door_refusal,
    serves,
    tools_of,
)
from haso_house.testing import (
    VOICE_SCOPES,
    kitchen_node,
    lounge_node,
    operator_client,
    voice_client,
)

_READ_ONLY = Scope.HOUSEHOLD_READ
_NO_SCOPE = ReasonCode.SCOPE_MISSING
_SUSPENDED = ReasonCode.CLIENT_SUSPENDED


def test_every_tool_name_has_access_rules() -> None:
    assert set(ENTRY_POINTS) == set(EntryPoint)


def test_the_voice_mount_serves_the_nine_voice_tools_in_catalogue_order() -> None:
    assert [spec.name.value for spec in tools_of(Mount.VOICE)] == [
        "handle_utterance", "act", "run_routine", "undo", "find", "query", "weather",
        "node_hello", "outbox_ack",
    ]  # fmt: skip


def test_the_operator_mount_is_read_only_and_needs_the_operator_scope() -> None:
    specs = tools_of(Mount.OPERATOR)

    assert [spec.name.value for spec in specs] == [
        "registry_list", "entity_get", "history", "logbook", "system_log", "audit_tail",
        "policy_explain",
    ]  # fmt: skip
    assert all(spec.scope is Scope.OPERATOR_READ and not spec.actuates for spec in specs)
    assert all(spec.bucket is RateBucket.OPERATOR for spec in specs)


def test_the_mounts_have_disjoint_tool_sets() -> None:
    voice = {spec.name for spec in tools_of(Mount.VOICE)}
    operator = {spec.name for spec in tools_of(Mount.OPERATOR)}

    assert not voice & operator


def test_resources_pass_admission_but_are_never_registered_as_tools() -> None:
    not_tools = {name for name, spec in ENTRY_POINTS.items() if spec.kind is not EntryKind.TOOL}
    registered = {spec.name for mount in Mount for spec in tools_of(mount)}

    assert not_tools == {EntryPoint.RESOURCE_CONTEXT, EntryPoint.RESOURCE_OUTBOX}
    assert {kind.value for kind in EntryKind} == {"tool", "resource"}
    assert not registered & not_tools
    assert ENTRY_POINTS[EntryPoint.RESOURCE_CONTEXT].scope is Scope.HOUSE_READ
    assert ENTRY_POINTS[EntryPoint.RESOURCE_OUTBOX].scope is Scope.NODE_SELF


def test_exactly_the_four_actuating_tools_actuate_and_all_need_house_act() -> None:
    actuating = {name for name, spec in ENTRY_POINTS.items() if spec.actuates}

    assert actuating == {
        EntryPoint.HANDLE_UTTERANCE,
        EntryPoint.ACT,
        EntryPoint.RUN_ROUTINE,
        EntryPoint.UNDO,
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


def test_each_mount_serves_exactly_one_kind_of_client() -> None:
    assert set(MOUNT_CLIENT_KINDS) == set(Mount)
    assert serves(Mount.VOICE, ClientKind.VOICE)
    assert not serves(Mount.VOICE, ClientKind.OPERATOR)
    assert not serves(Mount.OPERATOR, ClientKind.VOICE)
    assert {mount.value for mount in Mount} == {"voice", "operator", "household"}
    assert "announce" in {bucket.value for bucket in RateBucket}, "charged by the pull, no tool"


def test_every_entry_point_is_reachable_by_a_kind_that_may_hold_its_scope() -> None:
    for name, spec in ENTRY_POINTS.items():
        kinds = MOUNT_CLIENT_KINDS[spec.mount]
        assert any(spec.scope in KIND_SCOPES[kind] for kind in kinds), name


def test_only_the_two_thirty_second_polls_skip_the_audit_trail_when_they_succeed() -> None:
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
    }
    assert not {name for name, spec in specs.items() if spec.actuates}


_READER = replace(voice_client("study-node", area="study"), scopes=VOICE_SCOPES | {_READ_ONLY})
_RETIRED = voice_client("retired-node", area="study", suspended=True, household=True)

AT_THE_DOOR: dict[str, tuple[Client, EntryPoint, ReasonCode | None]] = {
    "a node acts in the house": (lounge_node(), EntryPoint.ACT, None),
    "a node without the household scopes": (lounge_node(), EntryPoint.AGENDA, _NO_SCOPE),
    "a node with both household scopes": (kitchen_node(), EntryPoint.NOTES_APPEND, None),
    "a read-only household key reads": (_READER, EntryPoint.NOTES_READ, None),
    "a read-only household key writes": (_READER, EntryPoint.NOTES_APPEND, _NO_SCOPE),
    "a read-only household key reads a list": (_READER, EntryPoint.TODO_LIST, None),
    "a read-only household key ticks an item": (_READER, EntryPoint.TODO_DONE, _NO_SCOPE),
    "a node at an operator tool": (kitchen_node(), EntryPoint.AUDIT_TAIL, _NO_SCOPE),
    "an operator reads": (operator_client(), EntryPoint.AUDIT_TAIL, None),
    "an operator acts": (operator_client(), EntryPoint.ACT, _NO_SCOPE),
    "an operator at a node's own outbox": (
        operator_client(),
        EntryPoint.RESOURCE_OUTBOX,
        _NO_SCOPE,
    ),
    "a suspended node, told the true reason": (_RETIRED, EntryPoint.ACT, _SUSPENDED),
    "a suspended node at a tool it never had": (_RETIRED, EntryPoint.AUDIT_TAIL, _SUSPENDED),
}


@pytest.mark.parametrize("case", AT_THE_DOOR)
def test_who_is_turned_away_at_the_door_of_a_tool_and_why(case: str) -> None:
    client, tool, refusal = AT_THE_DOOR[case]

    assert door_refusal(client, tool) is refusal
