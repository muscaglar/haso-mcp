"""Driving ports: the application services an adapter calls, one method per tool.

`haso_house.usecases` implements them; `haso_mcp` calls them and knows nothing else about the
core. Every method follows the same contract:

- The adapter authenticates first and passes a `CallContext` whose `client` came from the key.
  The use case still re-checks scope, suspension and rate limit itself, so that a mistake in an
  adapter cannot open a tool.
- Arguments arrive as validated domain values. Turning raw arguments into them, and answering
  `invalid_arguments` when that fails, is the adapter's job.
- The result is always a `ToolEnvelope` (or a `PendingConfirmation` for actuating tools). A use
  case NEVER raises for an expected condition: a refusal, a house that is down and a missing
  entity are all envelopes. An exception escaping a use case is a bug and is reported as one.
- Every call is audited and measured inside the use case, whoever the adapter is.
"""

from __future__ import annotations

from typing import Protocol

from haso_house.domain.actions import ActRequest, RoutineRequest, UtteranceRequest
from haso_house.domain.confirmation import ConfirmationRound, ToolOutcome
from haso_house.domain.context import CallContext
from haso_house.domain.diagnostics import (
    ExplainRequest,
    HistoryRequest,
    ListingRequest,
    TailRequest,
)
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.errors import HasoError
from haso_house.domain.ids import EntityId
from haso_house.domain.node import NodeManifest
from haso_house.domain.outbox import AnnouncementDraft, OutboxAck, OutboxItem
from haso_house.domain.readings import ReadQuery
from haso_house.domain.reasons import ReasonCode
from haso_house.domain.resolution import FindRequest
from haso_house.domain.resources import ContextDocument


class ResourceRefusedError(HasoError):
    """A resource read was refused. Resources have no envelope, so this is how a use case says no.

    The adapter answers every refusal the same way, "unknown resource", so that nothing about
    what exists is revealed; `reason` is for the audit trail and the telemetry.

    Attributes:
        reason: The refusal code: `scope_missing`, `client_suspended`, `rate_limited`, or
            `out_of_scope` for an outbox URI that is unknown or belongs to somebody else.
    """

    def __init__(self, reason: ReasonCode) -> None:
        super().__init__(f"resource read refused: {reason.value}")
        self.reason = reason


class ControlUseCase(Protocol):
    """Actuation a language model asks for (`haso_house.usecases.control`). Scope `house:act`."""

    async def act(
        self, ctx: CallContext, request: ActRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Resolve, decide and, if allowed, carry out one action.

        On a first call the outcome is final unless policy asks for a confirmation, in which case
        a challenge is minted and returned as `PendingConfirmation`. On a retry
        (`confirmation.is_retry`) the challenge is checked, a witness challenge long-polls for
        evidence for about ten seconds, and the action runs only after the challenge was consumed
        and a fresh resolution and evaluation gave the same ids and the same policy hash.
        """
        ...

    async def run_routine(
        self, ctx: CallContext, request: RoutineRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Run one routine declared in policy.yaml. WITNESS tier unless it is marked key-alone."""
        ...


class FastPathUseCase(Protocol):
    """The harness-only fast path (`haso_house.usecases.fast_path`). Scope `house:act`."""

    async def handle_utterance(
        self, ctx: CallContext, request: UtteranceRequest, confirmation: ConfirmationRound
    ) -> ToolOutcome:
        """Handle a sentence without a language model, or answer `miss` so the client falls through.

        Recognise FIRST, without executing, and filter the candidates; then policy and the
        executor exactly as `act`. Taint is one of the rules policy applies to the PLAN, so a
        sentence that was not recognised is a silent `miss` in a tainted session too. A tainted
        session is refused only when the turn had no wake word: speech that followed a wake word
        went from the recogniser to the matcher with no model in between.
        """
        ...


class ReadUseCase(Protocol):
    """Reads for a voice client (`haso_house.usecases.reads`). Scope `house:read`."""

    async def find(self, ctx: CallContext, request: FindRequest) -> ToolEnvelope:
        """Search for entities the caller may read."""
        ...

    async def query(self, ctx: CallContext, query: ReadQuery) -> ToolEnvelope:
        """Answer one question about state or history, for entities the caller may read."""
        ...

    async def context_document(self, ctx: CallContext, document: ContextDocument) -> str:
        """Return the text of a context resource. `ctx.tool` is `RESOURCE_CONTEXT`.

        Concluded through the call guard like a tool call, whether it is served or refused.

        Raises:
            ResourceRefusedError: Admission refused the read (scope, suspension, rate limit).
        """
        ...


class NodeUseCase(Protocol):
    """A node's housekeeping (`usecases.hello` and `usecases.announcements`). Scope `node:self`."""

    async def hello(self, ctx: CallContext, manifest: NodeManifest) -> ToolEnvelope:
        """Check the contract range and answer with the outbox URI and the policy serial.

        Nodes repeat it every 30 seconds; the call doubles as their liveness heartbeat. A range
        that does not overlap ours is `refused / contract_unsupported`, with no `detail`. Like
        every `node:self` entry point it is called outside a turn, so `ctx.claims` is normally
        the untrusted claim: never consult the taint ledger here, and never warn about it.
        """
        ...

    async def read_outbox(self, ctx: CallContext, uri: str) -> tuple[OutboxItem, ...]:
        """Return the caller's pending announcements, and taint its sessions if any is tainted.

        `ctx.tool` is `RESOURCE_OUTBOX`. Concluded through the call guard like a tool call.

        Raises:
            ResourceRefusedError: Admission refused the read, or the URI is unknown or is not the
                caller's own (`out_of_scope`).
        """
        ...

    async def acknowledge(self, ctx: CallContext, ack: OutboxAck) -> ToolEnvelope:
        """Record what the node did with an announcement and remove it from the queue."""
        ...


class AnnounceUseCase(Protocol):
    """The automation hook (`haso_house.usecases.announcements`). Scope `hooks:announce`."""

    async def announce(self, ctx: CallContext, draft: AnnouncementDraft) -> ToolEnvelope:
        """Queue an announcement for a voice client and cue it.

        `unknown_client` when no voice client has that id, `outbox_full` when it already has too
        many waiting, `house_unavailable` when the store could not be written.
        """
        ...


class OperatorUseCase(Protocol):
    """Read-only diagnostics (`haso_house.usecases.operator`). Scope `operator:read`.

    Every result passes the attribute allow-list, has token-bearing fields redacted, and marks
    third-party text as untrusted data. The history of people and device trackers is not served
    (`OCCUPANCY_DOMAINS`). Nothing here can write, and nothing here holds an executor.
    """

    async def registry_list(self, ctx: CallContext, request: ListingRequest) -> ToolEnvelope:
        """List entities, areas or clients from the server's own mirror."""
        ...

    async def entity_get(self, ctx: CallContext, entity_id: EntityId) -> ToolEnvelope:
        """Describe one entity: registry entry, state and allow-listed attributes."""
        ...

    async def history(self, ctx: CallContext, request: HistoryRequest) -> ToolEnvelope:
        """Return state changes of up to eight entities."""
        ...

    async def logbook(self, ctx: CallContext, request: HistoryRequest) -> ToolEnvelope:
        """Return logbook lines of up to eight entities."""
        ...

    async def system_log(self, ctx: CallContext, request: TailRequest) -> ToolEnvelope:
        """Return the newest entries of Home Assistant's system log."""
        ...

    async def audit_tail(self, ctx: CallContext, request: TailRequest) -> ToolEnvelope:
        """Return the newest records of this server's audit trail."""
        ...


class ExplainUseCase(Protocol):
    """`policy_explain` (`haso_house.usecases.operator`). Scope `operator:read`.

    A separate service on purpose: it is built from a `PolicyExplainer` and has no executor, no
    challenge ledger and no way to obtain an `ApprovedAction`.
    """

    async def explain(self, ctx: CallContext, request: ExplainRequest) -> ToolEnvelope:
        """Say what WOULD happen if the named client asked for this. Nothing is executed."""
        ...
