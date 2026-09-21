"""One call as the server sees it: the entry point, the turn claims it carried, its context."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import cast

from haso_house.domain.clients import Client, ClientKind, Scope
from haso_house.domain.ids import RequestId, SessionId

# ------------------------------------------------------------------------------------------------
# The entry-point catalogue: everything a client can call, with its mount, scope and rate bucket.
#
# Most entry points are MCP tools. The context resources, the outbox resource and the announce
# hook are listed too, because they pass the same admission (client kind, scope, suspension, rate
# limit) and are accounted for under the same name. That name is called `tool` on the wire, in log
# context and in metric labels, because that is what nearly all of them are.
#
# The adapter registers exactly the TOOL entries; the use cases re-check the access rules on every
# call. docs/CONTRACTS.md describes each entry point's arguments and results.
# ------------------------------------------------------------------------------------------------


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


# ------------------------------------------------------------------------------------------------
# Turn claims: what a client says about the conversation turn that caused a call.
#
# Claims arrive in the request `_meta` under `TURN_META_KEY`. They come from the client, so they
# are never evidence in the client's favour: a claim can only RAISE the tier of a request. A
# missing or malformed claim is read as the most suspicious one.
#
# A node sends claims with the calls it makes INSIDE a turn. `node_hello`, `outbox_ack` and
# resource reads are made outside any turn and normally carry none: that is expected, names no
# session, and is not worth a warning or a taint metric (docs/CONTRACTS.md section 2).
# ------------------------------------------------------------------------------------------------

TURN_META_KEY = "io.github.voice-node/turn"
"""The `_meta` key a client sends its turn claims under. A public contract; never rename it."""

MAX_SESSION_ID_LENGTH = 128
MAX_SOURCES = 16
MAX_SOURCE_LENGTH = 64
MAX_TRANSCRIPT_LENGTH = 2000


class TaintCause(StrEnum):
    """Why the server considers a session tainted. Bounded, so it is safe as a metric label."""

    CLAIMED = "claimed"
    """The client itself said so."""

    MALFORMED_CLAIM = "malformed_claim"
    """The claim was missing or unusable, which is read as the most suspicious claim."""

    OUTBOX_DELIVERY = "outbox_delivery"
    """The server delivered an announcement whose text it did not write itself."""

    FORGOTTEN_TAINT = "forgotten_taint"
    """A tainted session of this client was pushed out of the ledger early, so for a while its
    unknown sessions are presumed tainted: forgetting must never clean."""


@dataclass(frozen=True, slots=True)
class TurnClaims:
    """The client's description of the current turn.

    Attributes:
        session_id: The client's conversation session; None when the claim was unusable.
        wake_word: True when the turn began with a wake word heard by the node.
        tainted: True when the session has consumed untrusted content (a web page, a calendar).
        sources: Opaque labels for where the session's untrusted content came from (connector
            ids or tool names, as the client chooses). Never interpreted.
        transcript: The verbatim words of the turn. The SERVER decides from this whether a value
            was stated by the person; the client is never asked.
        media_playing: Optional claim that media is audible in the room; it can only add a soft
            confirmation.
        well_formed: False when the claim was missing or malformed and defaults were assumed.
    """

    session_id: SessionId | None
    wake_word: bool
    tainted: bool
    sources: tuple[str, ...]
    transcript: str
    media_playing: bool = False
    well_formed: bool = True

    @classmethod
    def untrusted(cls) -> TurnClaims:
        """The claim assumed when none usable was sent: tainted, no wake word, no transcript."""
        return cls(
            session_id=None,
            wake_word=False,
            tainted=True,
            sources=(),
            transcript="",
            well_formed=False,
        )

    @classmethod
    def attended(cls, transcript: str = "") -> TurnClaims:
        """The claim of a clean turn that began with a wake word, outside any session.

        Used ONLY to ask policy a hypothetical question (`policy_explain`, the reach generator), so
        that the answer shows the tier and not an incidental taint. Never built for a real call:
        those claims come from the client, through `from_meta`.
        """
        return cls(
            session_id=None, wake_word=True, tainted=False, sources=(), transcript=transcript
        )

    @classmethod
    def from_meta(cls, value: object) -> TurnClaims:
        """Parse the value found under `TURN_META_KEY`. Never raises.

        Every one of `session_id`, `wake_word`, `tainted`, `sources` and `transcript` must be
        present with the right type and within its size limit. Anything else, including a missing
        key (`value` is None), yields `TurnClaims.untrusted()`.
        """
        if not isinstance(value, Mapping):
            return cls.untrusted()
        claims = cast("Mapping[object, object]", value)
        session_id = claims.get("session_id")
        transcript = claims.get("transcript")
        sources = _sources(claims.get("sources"))
        flags = [claims.get("wake_word"), claims.get("tainted"), claims.get("media_playing", False)]
        if (
            not isinstance(session_id, str)
            or not 0 < len(session_id) <= MAX_SESSION_ID_LENGTH
            or not isinstance(transcript, str)
            or len(transcript) > MAX_TRANSCRIPT_LENGTH
            or sources is None
            or not all(isinstance(flag, bool) for flag in flags)
        ):
            return cls.untrusted()
        return cls(
            session_id=SessionId(session_id),
            wake_word=flags[0] is True,
            tainted=flags[1] is True,
            sources=sources,
            transcript=transcript,
            media_playing=flags[2] is True,
        )


def _sources(value: object) -> tuple[str, ...] | None:
    if isinstance(value, str) or not isinstance(value, Sequence):
        return None
    items = cast("Sequence[object]", value)
    if len(items) > MAX_SOURCES:
        return None
    names = [item for item in items if isinstance(item, str) and len(item) <= MAX_SOURCE_LENGTH]
    return tuple(names) if len(names) == len(items) else None


# ------------------------------------------------------------------------------------------------
# The call context: everything an application service needs to know about who is calling.
# ------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CallContext:
    """One authenticated call, as the adapter hands it to an application service.

    The adapter builds it after authentication and before any argument is looked at. It carries
    no transport object, so the application services stay protocol-agnostic. Speaker identity is
    deliberately absent: it is a personalisation hint and no decision may depend on it.

    Attributes:
        request_id: Minted by the adapter; bound to every log line and audit record.
        client: The authenticated principal, looked up from the key, never from an argument.
        tool: The tool being called.
        claims: The turn claims from `_meta`; `TurnClaims.untrusted()` when absent or malformed.
        received_at: When the adapter accepted the request (UTC).
    """

    request_id: RequestId
    client: Client
    tool: EntryPoint
    claims: TurnClaims
    received_at: datetime
