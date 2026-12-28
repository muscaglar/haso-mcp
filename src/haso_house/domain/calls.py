"""One call as the server sees it: the entry point, the turn claims it carried, its context."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import cast

from haso_house.domain.clients import Client, ClientKind, Scope
from haso_house.domain.envelope import ReasonCode
from haso_house.domain.ids import KeyHash, RequestId, SessionId

# ------------------------------------------------------------------------------------------------
# The entry-point catalogue: everything a client can call, with its mount, scope and rate bucket.
# Resources are listed too: they pass the same admission and are counted under the same name,
# which is called `tool` on the wire, in log context and in metric labels.
# ------------------------------------------------------------------------------------------------


class Mount(StrEnum):
    """One separately served surface. Each mount has its own server object and tool registry."""

    VOICE = "voice"
    OPERATOR = "operator"
    HOUSEHOLD = "household"
    """Calendar, notes, mail and to-do lists: served only when a household.yaml is configured."""


MOUNT_CLIENT_KINDS: Mapping[Mount, frozenset[ClientKind]] = MappingProxyType(
    {
        Mount.VOICE: frozenset({ClientKind.VOICE}),
        Mount.OPERATOR: frozenset({ClientKind.OPERATOR}),
        Mount.HOUSEHOLD: frozenset({ClientKind.VOICE}),
    }
)
"""Which kind of client each mount serves; a key of any other kind is turned away with 403."""


class EntryKind(StrEnum):
    """What sort of entry point a catalogue entry is. Only TOOL entries are registered as tools."""

    TOOL = "tool"
    RESOURCE = "resource"


class RateBucket(StrEnum):
    """Which per-client token bucket a call, or an announcement for the client, is charged to."""

    HOUSE_ACT = "house_act"
    HOUSE_READ = "house_read"
    NODE_SELF = "node_self"
    OPERATOR = "operator"
    ANNOUNCE = "announce"
    """No entry point: charged for every announcement a client's `announce_from` helpers queue."""
    HOUSEHOLD_WRITE = "household_write"


class EntryPoint(StrEnum):
    """The name of every entry point: a tool's wire name, or the label of a resource."""

    HANDLE_UTTERANCE = "handle_utterance"
    ACT = "act"
    RUN_ROUTINE = "run_routine"
    UNDO = "undo"
    RUN_SCENE = "run_scene"
    SAVE_SCENE = "save_scene"
    FIND = "find"
    QUERY = "query"
    WEATHER = "weather"
    LOCATION = "location"
    NODE_HELLO = "node_hello"
    OUTBOX_ACK = "outbox_ack"
    REGISTRY_LIST = "registry_list"
    ENTITY_GET = "entity_get"
    HISTORY = "history"
    LOGBOOK = "logbook"
    SYSTEM_LOG = "system_log"
    AUDIT_TAIL = "audit_tail"
    POLICY_EXPLAIN = "policy_explain"
    AGENDA = "agenda"
    NOTES_SEARCH = "notes_search"
    NOTES_READ = "notes_read"
    NOTES_APPEND = "notes_append"
    TODO_LIST = "todo_list"
    TODO_ADD = "todo_add"
    TODO_DONE = "todo_done"
    SEND_TO_PHONE = "send_to_phone"
    SAY_IN_ROOM = "say_in_room"
    RESOURCE_CONTEXT = "resource_context"
    RESOURCE_OUTBOX = "resource_outbox"


@dataclass(frozen=True, slots=True)
class EntryPointSpec:
    """The access rules of one entry point.

    Attributes:
        scope: Checked by the use case, not only by the adapter.
        actuates: Needs an idempotency key and is refused for a tainted session.
        harness_only: Never declared to a language model; a contract the server cannot enforce.
        audited: False for the two polled entry points: only their refusals are audited.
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
_HOUSEHOLD = (Mount.HOUSEHOLD, Scope.HOUSEHOLD_READ, RateBucket.HOUSE_READ)
_HOUSEHOLD_WRITE = (Mount.HOUSEHOLD, Scope.HOUSEHOLD_WRITE, RateBucket.HOUSEHOLD_WRITE)
_E = EntryPoint

_SPECS = (
    EntryPointSpec(_E.HANDLE_UTTERANCE, *_ACT, actuates=True, harness_only=True),
    EntryPointSpec(_E.ACT, *_ACT, actuates=True),
    EntryPointSpec(_E.RUN_ROUTINE, *_ACT, actuates=True),
    EntryPointSpec(_E.UNDO, *_ACT, actuates=True),
    EntryPointSpec(_E.RUN_SCENE, *_ACT, actuates=True),
    EntryPointSpec(_E.SAVE_SCENE, *_ACT),  # keeps the lights' look; changes nothing of the house
    EntryPointSpec(_E.FIND, *_READ),
    EntryPointSpec(_E.QUERY, *_READ),
    EntryPointSpec(_E.WEATHER, *_READ),
    EntryPointSpec(_E.LOCATION, *_READ),
    EntryPointSpec(_E.NODE_HELLO, *_SELF, harness_only=True, audited=False),
    EntryPointSpec(_E.OUTBOX_ACK, *_SELF, harness_only=True),
    EntryPointSpec(_E.REGISTRY_LIST, *_OPERATOR),
    EntryPointSpec(_E.ENTITY_GET, *_OPERATOR),
    EntryPointSpec(_E.HISTORY, *_OPERATOR),
    EntryPointSpec(_E.LOGBOOK, *_OPERATOR),
    EntryPointSpec(_E.SYSTEM_LOG, *_OPERATOR),
    EntryPointSpec(_E.AUDIT_TAIL, *_OPERATOR),
    EntryPointSpec(_E.POLICY_EXPLAIN, *_OPERATOR),
    EntryPointSpec(_E.AGENDA, *_HOUSEHOLD),
    EntryPointSpec(_E.NOTES_SEARCH, *_HOUSEHOLD),
    EntryPointSpec(_E.NOTES_READ, *_HOUSEHOLD),
    EntryPointSpec(_E.NOTES_APPEND, *_HOUSEHOLD_WRITE),
    EntryPointSpec(_E.TODO_LIST, *_HOUSEHOLD),
    EntryPointSpec(_E.TODO_ADD, *_HOUSEHOLD_WRITE),
    EntryPointSpec(_E.TODO_DONE, *_HOUSEHOLD_WRITE),
    EntryPointSpec(_E.SEND_TO_PHONE, *_HOUSEHOLD_WRITE),  # a push to a phone, not the house
    EntryPointSpec(_E.SAY_IN_ROOM, *_HOUSEHOLD_WRITE),  # the owner's script, not the actuation path
    EntryPointSpec(_E.RESOURCE_CONTEXT, *_READ, kind=EntryKind.RESOURCE),
    EntryPointSpec(
        _E.RESOURCE_OUTBOX, *_SELF, harness_only=True, kind=EntryKind.RESOURCE, audited=False
    ),
)

ENTRY_POINTS: Mapping[EntryPoint, EntryPointSpec] = MappingProxyType(
    {spec.name: spec for spec in _SPECS}
)
"""Every entry point's access rules, by name."""


def tools_of(mount: Mount) -> tuple[EntryPointSpec, ...]:
    """Return the TOOLS a mount registers, in the order clients see them; no resources."""
    return tuple(s for s in _SPECS if s.mount is mount and s.kind is EntryKind.TOOL)


def serves(mount: Mount, kind: ClientKind) -> bool:
    """Whether a key of this kind may use this mount at all."""
    return kind in MOUNT_CLIENT_KINDS[mount]


def door_refusal(client: Client, tool: EntryPoint) -> ReasonCode | None:
    """The refusal `client` meets at the door of `tool`, before any rate limit; None lets it in.

    Suspension is checked first, so that a suspended client is told the true reason.
    """
    spec = ENTRY_POINTS[tool]
    if client.suspended:
        return ReasonCode.CLIENT_SUSPENDED
    # The kind is checked on its own, although today no client can hold a scope of another
    # kind: this check is the one that counts, and must not lean on how clients are parsed.
    if not serves(spec.mount, client.kind) or not client.has_scope(spec.scope):
        return ReasonCode.SCOPE_MISSING
    return None


# ------------------------------------------------------------------------------------------------
# Turn claims: what a client says about the conversation turn that caused a call.
# Calls made outside a turn (`node_hello`, `outbox_ack`, resource reads) normally carry none;
# that is expected and not worth a warning or a taint metric.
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

    HOUSEHOLD_READ = "household_read"
    """The server answered a household read: titles, notes and list items are third-party text."""

    FORGOTTEN_TAINT = "forgotten_taint"
    """A tainted session was evicted early, so this client's unknown sessions count as tainted."""


@dataclass(frozen=True, slots=True)
class TurnClaims:
    """The client's description of the current turn; it can only raise a tier.

    Attributes:
        session_id: None when the claim was unusable.
        sources: Opaque labels of the session's untrusted content; never interpreted.
        transcript: The turn's verbatim words; the SERVER decides from it what the person stated.
        media_playing: Can only add a soft confirmation.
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
        """The claim of a clean wake-word turn, for hypothetical questions only.

        `policy_explain` and the reach generator use it; a real call's claims come from `from_meta`.
        """
        return cls(
            session_id=None, wake_word=True, tainted=False, sources=(), transcript=transcript
        )

    @classmethod
    def from_meta(cls, value: object) -> TurnClaims:
        """Parse the value found under `TURN_META_KEY`; never raises.

        Anything missing, mistyped or over its size limit yields `TurnClaims.untrusted()`.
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

    It carries no transport object and, deliberately, no speaker identity.
    """

    request_id: RequestId
    client: Client
    tool: EntryPoint
    claims: TurnClaims
    key: KeyHash | None = field(default=None, repr=False)
    """The stored HASH of the key it came with, never the key: a call that waited asks whether that
    key is still good. None where no key was checked, as in a command on the server itself."""
