"""`node_hello`: a node introduces itself, and keeps saying so every 30 seconds.

The call checks that the node and this server share at least one envelope contract, tells the
node where its outbox is and which policy document is in force, and doubles as the node's
liveness heartbeat: each admitted hello is one `node.hello` log line and one count of
`haso_node_hellos_total`. The outbox URI goes into the answer and NOWHERE else; it is never logged.
"""

from __future__ import annotations

from dataclasses import replace

from haso_house.domain.context import CallContext
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import CONTRACT_MIN, CONTRACT_VERSION, ToolEnvelope
from haso_house.domain.ids import ClientId
from haso_house.domain.node import HelloReply, NodeManifest
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.actuation_path import PolicyDecider
from haso_house.ports.admission import CallGuard
from haso_house.ports.announcements import AnnouncementQueue
from haso_house.ports.clock import Clock
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_metrics import MetricName


class HelloService:
    """The handshake half of `NodeUseCase`: contract range, outbox URI, policy serial, heartbeat."""

    def __init__(
        self,
        guard: CallGuard,
        policy: PolicyDecider,
        queue: AnnouncementQueue,
        clock: Clock,
        telemetry: Telemetry,
    ) -> None:
        """Compose the service.

        Args:
            guard: Admits and concludes every hello. A successful one leaves no audit record.
            policy: Asked only for the serial of the policy document in force.
            queue: Asked only for the caller's outbox URI.
            clock: Times the call for the guard's accounting.
            telemetry: Where the heartbeat is reported.
        """
        self._guard = guard
        self._policy = policy
        self._queue = queue
        self._clock = clock
        self._telemetry = telemetry

    async def hello(self, ctx: CallContext, manifest: NodeManifest) -> ToolEnvelope:
        """Check the contract range and answer with the outbox URI and the policy serial."""
        # Admitted and accounted for as the tool this IS, whatever an adapter wrote into `ctx`.
        ctx = replace(ctx, tool=EntryPoint.NODE_HELLO)
        started = self._clock.monotonic()
        envelope = self._guard.admit(ctx)
        if envelope is None:
            envelope = self._greeted(ctx.client.client_id, manifest)
        return await self._guard.conclude(ctx, envelope, started)

    def _greeted(self, client_id: ClientId, manifest: NodeManifest) -> ToolEnvelope:
        compatible = manifest.is_compatible
        # The manifest's two words are the only client-supplied strings that reach a log line;
        # `NodeManifest` has already restricted them to a token alphabet.
        self._telemetry.event(
            LogEvent.NODE_HELLO,
            node_name=manifest.name,
            node_version=manifest.version,
            contract_min=manifest.contract_min,
            contract_max=manifest.contract_max,
            compatible=compatible,
        )
        self._telemetry.count(MetricName.NODE_HELLOS, client_id=client_id, compatible=compatible)
        if not compatible:
            return ToolEnvelope.because(ReasonCode.CONTRACT_UNSUPPORTED)
        # The outbox is the CALLER's, named by its key and by nothing the node sent.
        reply = HelloReply(
            contract_min=CONTRACT_MIN,
            contract_max=CONTRACT_VERSION,
            outbox_uri=self._queue.uri_for(client_id),
            policy_serial=self._policy.serial,
        )
        return ToolEnvelope.ok(detail=reply.to_wire())
