"""The entry-point catalogue: everything a client can call, with its mount, scope and rate bucket.

Most entry points are MCP tools. The context resources, the outbox resource and the announce hook
are listed too, because they pass the same admission (client kind, scope, suspension, rate limit)
and are accounted for under the same name. That name is called `tool` on the wire, in log context
and in metric labels, because that is what nearly all of them are.

The adapter registers exactly the TOOL entries; the use cases re-check the access rules on every
call. docs/CONTRACTS.md describes each entry point's arguments and results.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from haso_house.domain.clients import ClientKind
from haso_house.domain.scopes import Scope


class Mount(StrEnum):
    """One separately served surface. Each mount has its own server object and tool registry."""

    VOICE = "voice"
    """`/voice/mcp`: what a voice node may do."""

    OPERATOR = "operator"
    """`/operator/mcp`: read-only diagnostics."""

    HOOKS = "hooks"
    """Plain HTTP routes for Home Assistant automations."""


MOUNT_CLIENT_KINDS: Mapping[Mount, frozenset[ClientKind]] = MappingProxyType(
    {
        Mount.VOICE: frozenset({ClientKind.VOICE}),
        Mount.OPERATOR: frozenset({ClientKind.OPERATOR}),
        Mount.HOOKS: frozenset({ClientKind.AUTOMATION}),
    }
)
"""Which kind of client each mount serves. A key of any other kind is turned away with 403.

Frozen here, once, so that the two adapter packages and the call guard cannot disagree.
"""


class EntryKind(StrEnum):
    """What sort of entry point a catalogue entry is. Only TOOL entries are registered as tools."""

    TOOL = "tool"
    RESOURCE = "resource"
    HOOK = "hook"


class RateBucket(StrEnum):
    """Which per-client token bucket a call is charged to."""

    HOUSE_ACT = "house_act"
    HOUSE_READ = "house_read"
    NODE_SELF = "node_self"
    OPERATOR = "operator"
    HOOKS = "hooks"


class EntryPoint(StrEnum):
    """The name of every entry point: a tool's wire name, or the label of a resource or hook."""

    HANDLE_UTTERANCE = "handle_utterance"
    ACT = "act"
    RUN_ROUTINE = "run_routine"
    FIND = "find"
    QUERY = "query"
    NODE_HELLO = "node_hello"
    OUTBOX_ACK = "outbox_ack"
    REGISTRY_LIST = "registry_list"
    ENTITY_GET = "entity_get"
    HISTORY = "history"
    LOGBOOK = "logbook"
    SYSTEM_LOG = "system_log"
    AUDIT_TAIL = "audit_tail"
    POLICY_EXPLAIN = "policy_explain"
    HOOK_ANNOUNCE = "hook_announce"
    RESOURCE_CONTEXT = "resource_context"
    RESOURCE_OUTBOX = "resource_outbox"


@dataclass(frozen=True, slots=True)
class EntryPointSpec:
    """The access rules of one entry point.

    Attributes:
        name: Wire name.
        mount: The only mount that serves it; the caller's kind must be one that mount serves.
        scope: The scope a key needs. Checked by the use case, not only by the adapter.
        bucket: The rate bucket a call is charged to.
        actuates: True when the entry point can change the house; such tools need an idempotency
            key and are refused for a tainted session.
        harness_only: True when the tool is meant for a node's own code and must never be declared
            to a language model. The server cannot enforce this; it documents the contract.
        kind: TOOL, or RESOURCE / HOOK for an entry point that is not an MCP tool.
        audited: False for the two entry points a node polls every 30 seconds (`node_hello` and
            its outbox read): a successful call of those writes no TOOL_CALL audit record, so that
            heartbeats cannot fill the audit log. A refusal is ALWAYS audited.
    """

    name: EntryPoint
    mount: Mount
    scope: Scope
    bucket: RateBucket
    actuates: bool = False
    harness_only: bool = False
    kind: EntryKind = EntryKind.TOOL
    audited: bool = True


_ACT = (Mount.VOICE, Scope.HOUSE_ACT, RateBucket.HOUSE_ACT)
_READ = (Mount.VOICE, Scope.HOUSE_READ, RateBucket.HOUSE_READ)
_SELF = (Mount.VOICE, Scope.NODE_SELF, RateBucket.NODE_SELF)
_OPERATOR = (Mount.OPERATOR, Scope.OPERATOR_READ, RateBucket.OPERATOR)
_HOOKS = (Mount.HOOKS, Scope.HOOKS_ANNOUNCE, RateBucket.HOOKS)
_E = EntryPoint

_SPECS = (
    EntryPointSpec(_E.HANDLE_UTTERANCE, *_ACT, actuates=True, harness_only=True),
    EntryPointSpec(_E.ACT, *_ACT, actuates=True),
    EntryPointSpec(_E.RUN_ROUTINE, *_ACT, actuates=True),
    EntryPointSpec(_E.FIND, *_READ),
    EntryPointSpec(_E.QUERY, *_READ),
    EntryPointSpec(_E.NODE_HELLO, *_SELF, harness_only=True, audited=False),
    EntryPointSpec(_E.OUTBOX_ACK, *_SELF, harness_only=True),
    EntryPointSpec(_E.REGISTRY_LIST, *_OPERATOR),
    EntryPointSpec(_E.ENTITY_GET, *_OPERATOR),
    EntryPointSpec(_E.HISTORY, *_OPERATOR),
    EntryPointSpec(_E.LOGBOOK, *_OPERATOR),
    EntryPointSpec(_E.SYSTEM_LOG, *_OPERATOR),
    EntryPointSpec(_E.AUDIT_TAIL, *_OPERATOR),
    EntryPointSpec(_E.POLICY_EXPLAIN, *_OPERATOR),
    EntryPointSpec(_E.HOOK_ANNOUNCE, *_HOOKS, kind=EntryKind.HOOK),
    EntryPointSpec(_E.RESOURCE_CONTEXT, *_READ, kind=EntryKind.RESOURCE),
    EntryPointSpec(
        _E.RESOURCE_OUTBOX, *_SELF, harness_only=True, kind=EntryKind.RESOURCE, audited=False
    ),
)

ENTRY_POINTS: Mapping[EntryPoint, EntryPointSpec] = MappingProxyType(
    {spec.name: spec for spec in _SPECS}
)
"""Every entry point's access rules, by name. Complete: a test asserts each name is here."""


def tools_of(mount: Mount) -> tuple[EntryPointSpec, ...]:
    """Return the TOOLS a mount registers, in catalogue order (the order clients see them in).

    Resources and hooks are left out; look them up in `ENTRY_POINTS` by name.
    """
    return tuple(s for s in _SPECS if s.mount is mount and s.kind is EntryKind.TOOL)


def serves(mount: Mount, kind: ClientKind) -> bool:
    """Whether a key of this kind may use this mount at all."""
    return kind in MOUNT_CLIENT_KINDS[mount]
