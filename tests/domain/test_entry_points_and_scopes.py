from __future__ import annotations

from haso_house.domain import (
    ENTRY_POINTS,
    KIND_SCOPES,
    MOUNT_CLIENT_KINDS,
    ClientKind,
    EntryKind,
    EntryPoint,
    Mount,
    RateBucket,
    Scope,
    serves,
    tools_of,
)


def test_every_tool_name_has_access_rules() -> None:
    assert set(ENTRY_POINTS) == set(EntryPoint)


def test_the_voice_mount_serves_the_eight_voice_tools_in_catalogue_order() -> None:
    assert [spec.name.value for spec in tools_of(Mount.VOICE)] == [
        "handle_utterance", "act", "run_routine", "undo", "find", "query", "node_hello",
        "outbox_ack",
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
    assert tools_of(Mount.HOOKS) == (), "the hook is an HTTP route, not a tool"


def test_resources_and_the_hook_pass_admission_but_are_never_registered_as_tools() -> None:
    not_tools = {name for name, spec in ENTRY_POINTS.items() if spec.kind is not EntryKind.TOOL}
    registered = {spec.name for mount in Mount for spec in tools_of(mount)}

    assert not_tools == {
        EntryPoint.HOOK_ANNOUNCE,
        EntryPoint.RESOURCE_CONTEXT,
        EntryPoint.RESOURCE_OUTBOX,
    }
    assert not registered & not_tools
    assert ENTRY_POINTS[EntryPoint.RESOURCE_CONTEXT].scope is Scope.HOUSE_READ
    assert ENTRY_POINTS[EntryPoint.RESOURCE_OUTBOX].scope is Scope.NODE_SELF
    assert ENTRY_POINTS[EntryPoint.HOOK_ANNOUNCE].kind is EntryKind.HOOK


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


def test_scopes_have_their_documented_wire_values() -> None:
    assert {scope.value for scope in Scope} == {
        "house:act", "house:read", "node:self", "operator:read", "operator:transcripts",
        "hooks:announce", "household:read", "household:write",
    }  # fmt: skip


def test_each_mount_serves_exactly_one_kind_of_client() -> None:
    assert set(MOUNT_CLIENT_KINDS) == set(Mount)
    assert serves(Mount.VOICE, ClientKind.VOICE)
    assert not serves(Mount.VOICE, ClientKind.OPERATOR)
    assert not serves(Mount.OPERATOR, ClientKind.VOICE)
    assert serves(Mount.HOOKS, ClientKind.AUTOMATION)
    assert not serves(Mount.HOOKS, ClientKind.VOICE)


def test_every_entry_point_is_reachable_by_a_kind_that_may_hold_its_scope() -> None:
    for name, spec in ENTRY_POINTS.items():
        kinds = MOUNT_CLIENT_KINDS[spec.mount]
        assert any(spec.scope in KIND_SCOPES[kind] for kind in kinds), name


def test_only_the_two_thirty_second_polls_skip_the_audit_trail_when_they_succeed() -> None:
    unaudited = {name for name, spec in ENTRY_POINTS.items() if not spec.audited}

    assert unaudited == {EntryPoint.NODE_HELLO, EntryPoint.RESOURCE_OUTBOX}
    assert not {name for name in unaudited if ENTRY_POINTS[name].actuates}
