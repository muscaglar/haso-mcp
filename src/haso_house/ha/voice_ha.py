"""VoiceHa: the role a voice client's requests get, and the last check before the house changes.

Three jobs share this one facade because they share one consumer, the voice mount: making a
service call, asking what a sentence WOULD do, and the slow recorder reads behind `query`.

Actuation is why the class exists. It is the only code that builds `CallService`, the one request
that changes the house, and it does not trust what it is handed. Before a frame leaves it looks
every target up in the CURRENT snapshot and checks, on its own, the NEVER list and (for a script
or a scene, which can do anything) the owner's audited list. They are the same `NeverRules` and
`AuditedTargets` objects the policy engine holds, so a refusal here means the two layers disagree:
it is logged at `error`, counted under `layer="facade"`, and should page someone.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ha_requests import (
    CallService,
    FetchHistory,
    FetchStatistics,
    HaRequest,
    RecogniseSentence,
)
from haso_house.domain.ids import EntityId
from haso_house.domain.json_types import JsonValue
from haso_house.domain.never import NeverRules
from haso_house.domain.policy_rules import AuditedTargets
from haso_house.domain.readings import NumericSummary, RecorderWindow, StateSample
from haso_house.domain.recognition import Recognition
from haso_house.domain.services import HouseService, ServiceCall
from haso_house.domain.snapshot import HouseSnapshot
from haso_house.ports.actuation_path import HouseNotSyncedError, HouseView
from haso_house.ports.clock import Clock
from haso_house.ports.ha_link import HaLink, HaRequestTimeoutError
from haso_house.ports.ha_roles import ActuationBlockedError, NeverTierError, UnauditedTargetError
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_labels import PolicyLayer
from haso_house.ports.telemetry_metrics import MetricName

UNKNOWN_TARGET: Final = "unknown_target"
"""Rule id of a target the snapshot does not hold: it cannot be checked, so it is refused."""

MALFORMED_CALL: Final = "malformed_call"
"""Rule id, in telemetry, of a call that breaks the invariants of `ServiceCall` itself."""

_UNAUDITED_RULE_IDS: Final[Mapping[HouseService, str]] = MappingProxyType(
    {
        HouseService.SCRIPT_TURN_ON: "unaudited_script",
        HouseService.SCENE_TURN_ON: "unaudited_scene",
    }
)
_UNAUDITED_FALLBACK: Final = "unaudited_target"

_SHORTEST_USEFUL_READ_S: Final = 0.25
"""A recorder read whose turn comes with less than this left of its budget is not sent.

Reads that arrive a moment apart behind a dead recorder would otherwise each be sent with a
moment to live: a query Home Assistant runs for a caller who has already been told "too slow".
"""


class VoiceHa:
    """`ServiceCaller`, `SentenceRecogniser` and `RecorderReader` over the one `HaLink`.

    Args:
        link: The one connection to Home Assistant.
        house: The registry mirror. Every call is checked against the snapshot it serves NOW,
            not against whatever the policy engine looked at earlier.
        never: The NEVER list. The composition root passes the engine's own object.
        audited: The scripts and scenes the owner reviewed. Again the engine's own object.
        telemetry: Where a refusal of this layer is reported.
        call_timeout_s: How long the link may wait for Home Assistant to accept a service call.
        read_timeout_s: How long a recognition or a recorder read may take.
        clock: Measures how long a recorder read waited for its turn, so that `read_timeout_s`
            covers the whole read and not only the link's part of it. The composition root
            passes it. Without one the wait is not counted, a read can take as long as the
            reads ahead of it plus its own, and whoever calls `history` or `statistics` must
            bound that.
    """

    def __init__(
        self,
        link: HaLink,
        house: HouseView,
        never: NeverRules,
        audited: AuditedTargets,
        telemetry: Telemetry,
        *,
        call_timeout_s: float = 5.0,
        read_timeout_s: float = 3.0,
        clock: Clock | None = None,
    ) -> None:
        self._link = link
        self._house = house
        self._never = never
        self._audited = audited
        self._telemetry = telemetry
        self._call_timeout_s = call_timeout_s
        self._read_timeout_s = read_timeout_s
        self._clock = clock
        self._recorder_turn = asyncio.Lock()

    async def call_service(self, call: ServiceCall) -> None:
        """Re-check every target, then make the call. Nothing is sent unless ALL targets pass.

        The parts of `call` are copied once, checked, and the request is built from those same
        copies, so what was checked is what is sent. Building it runs the invariants of
        `ServiceCall` a second time: explicit ids of the service's own domain, and only the data
        keys the frozen table lists (a target key in the data would widen the call). Every
        refusal made here is reported as `ha.voice.blocked`, by rule and never by entity. What
        Home Assistant or the link refuses is NOT: that error reaches the caller as it is, and
        this method returns normally only when Home Assistant accepted the call.

        Raises:
            NeverTierError: A target is on the NEVER list, or is unknown to the snapshot.
            UnauditedTargetError: A script that is no routine, or a scene nobody audited.
            HouseNotSyncedError: The mirror is unsynced, or its snapshot predates the link's
                current connection.
            InvalidValueError: The call does not (or no longer does) satisfy its own invariants.
            HouseUnavailableError: Not connected, or the connection dropped (outcome unknown).
            HaRequestFailedError: Home Assistant refused the call.
            HaRequestTimeoutError: No reply within the call budget (outcome unknown).
        """
        request = CallService(self._checked(call))
        await self._link.ask(request, timeout_s=self._call_timeout_s)

    async def recognise(
        self, text: str, language: str, device_id: str | None = None
    ) -> Recognition:
        """Ask what Home Assistant WOULD do with `text`. Nothing is executed.

        This is safe only because `RecogniseSentence` is a recognise-only request: the codec in
        `haso_house.ha.commands` must map it to Home Assistant's sentence DEBUG command and never
        to the one that processes a sentence, which would act with the server's credential and no
        policy. The reply's targets are candidates; they reach the house through `call_service`
        like any other target, or not at all.

        Raises:
            InvalidValueError: Empty or over-long text.
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the request.
            HaRequestTimeoutError: No reply within the read budget.
        """
        request = RecogniseSentence(text, language, device_id)
        return await self._link.ask(request, timeout_s=self._read_timeout_s)

    async def history(self, window: RecorderWindow) -> tuple[StateSample, ...]:
        """Return the state changes inside `window`, oldest first. One recorder read at a time.

        Raises:
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the request.
            HaRequestTimeoutError: No turn at the recorder and no answer within the read budget.
        """
        return await self._read_recorder(FetchHistory(window))

    async def statistics(self, window: RecorderWindow) -> tuple[NumericSummary, ...]:
        """Return minimum, maximum and mean per numeric entity. One recorder read at a time.

        Raises:
            HouseUnavailableError: Not connected.
            HaRequestFailedError: Home Assistant refused the request.
            HaRequestTimeoutError: No turn at the recorder and no answer within the read budget.
        """
        return await self._read_recorder(FetchStatistics(window))

    async def _read_recorder[ReplyT](self, request: HaRequest[ReplyT]) -> ReplyT:
        # A recorder query is the most expensive thing a voice client can cause, so this server
        # keeps at most ONE voice read outstanding at the link. The turn belongs to the facade,
        # so every voice client shares it: the recorder is one database, whoever is asking.
        # That is no promise about Home Assistant's side. A read that runs out of time gives its
        # turn up while Home Assistant may still be working on it.
        #
        # The budget runs from the moment a read ARRIVES. Turns go in order of arrival, and the
        # link ends every read ahead within that read's budget, which began earlier. So a turn
        # comes before this read's time is up, and the wait needs no timer of its own. (A timer
        # here would fall due together with the link's. Whenever it won, the link would see a
        # cancellation, report no timeout, and a dead recorder would vanish from its telemetry.)
        clock, budget = self._clock, self._read_timeout_s
        arrived = 0.0 if clock is None else clock.monotonic()
        async with self._recorder_turn:
            # Without a clock the time spent queueing cannot be measured and counts as nothing.
            queued_for = 0.0 if clock is None else clock.monotonic() - arrived
            remaining = budget - queued_for
            if remaining < min(budget, _SHORTEST_USEFUL_READ_S):
                # Queued behind a recorder that does not answer. One more query only adds to it.
                raise HaRequestTimeoutError("the read budget ran out in the recorder queue")
            return await self._link.ask(request, timeout_s=remaining)

    def _checked(self, call: ServiceCall) -> ServiceCall:
        """Return `call` rebuilt from parts that passed every check of this layer, or raise.

        The NEVER list is consulted before the call's own invariants, so that a forged call on a
        lock is reported as what it is and not as a malformed value.
        """
        service = call.service
        if type(service) is not HouseService:
            raise self._malformed(None, "a service call must name a member of the frozen table")
        entity_ids, data = self._copied_once(call, service)
        snapshot = self._current_snapshot()
        for entity_id in entity_ids:
            refusal = self._refusal(service, entity_id, snapshot)
            if refusal is not None:
                self._report(refusal.rule_id, service)
                raise refusal
        try:
            return ServiceCall(service, entity_ids, data)
        except InvalidValueError:
            self._report(MALFORMED_CALL, service)
            raise

    def _copied_once(
        self, call: ServiceCall, service: HouseService
    ) -> tuple[tuple[EntityId, ...], dict[str, JsonValue]]:
        """Read the targets and the data of `call` ONCE, into objects nobody else holds.

        Everything after this works on the copies, so a part that answers differently the second
        time it is read cannot swap a target in behind the check. Targets and data keys decide
        WHERE a call lands, so each must be exactly a `str`: a subclass can compare equal to a
        harmless id in the snapshot's lookup and still be written to the wire as another.
        """
        try:
            entity_ids, data = tuple(call.entity_ids), dict(call.data)
        except (TypeError, ValueError) as error:
            raise self._malformed(service, "a call needs a target list and a data map") from error
        if any(type(part) is not str for part in (*entity_ids, *data)):
            raise self._malformed(service, "every target and every data key must be a plain string")
        return entity_ids, data

    def _current_snapshot(self) -> HouseSnapshot:
        snapshot = self._house.snapshot()
        connection_id = self._link.connection_id
        if connection_id is not None and connection_id != snapshot.connection_id:
            # Entity ids can change hands while the link is down. A picture loaded over an
            # earlier connection proves nothing about who answers to an id today.
            raise HouseNotSyncedError("the snapshot predates the current connection")
        return snapshot

    def _refusal(
        self, service: HouseService, entity_id: EntityId, snapshot: HouseSnapshot
    ) -> ActuationBlockedError | None:
        entity = snapshot.entity(entity_id)
        if entity is None:
            return NeverTierError(entity_id, UNKNOWN_TARGET)
        # The NEVER list covers scripts and scenes too: the owner's audit does not outrank it.
        rule = self._never.match(entity)
        if rule is not None:
            return NeverTierError(entity_id, rule.rule_id)
        if not self._audited.permits(service, entity):
            rule_id = _UNAUDITED_RULE_IDS.get(service, _UNAUDITED_FALLBACK)
            return UnauditedTargetError(entity_id, rule_id)
        return None

    def _malformed(self, service: HouseService | None, why: str) -> InvalidValueError:
        """Report a call that should never have been built, and return the error to raise."""
        self._report(MALFORMED_CALL, service)
        return InvalidValueError(why)

    def _report(self, rule_id: str, service: HouseService | None) -> None:
        # Whatever this layer refuses, the layers above should have refused first. The entity id
        # stays out of telemetry (docs/TELEMETRY.md section 6): whoever needs it finds it on the
        # error, and in the audit record the executor writes.
        self._telemetry.event(LogEvent.HA_VOICE_BLOCKED, rule_id=rule_id, service=service)
        self._telemetry.count(MetricName.NEVER_BLOCKS, layer=PolicyLayer.FACADE)
