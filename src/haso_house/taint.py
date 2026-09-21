"""The session taint mirror: the server's own, monotone view of which sessions are tainted.

A voice client says with every call whether its conversation session has consumed untrusted
content (a web page, a calendar entry, an announcement an automation templated). That claim comes
from the client, so it can only count AGAINST the client: this mirror remembers every session it
was told is tainted, or tainted itself, and answers "tainted" from then on whatever later claims
say. The way back to a clean state is a fresh session, which a wake word starts.

The mirror is bounded, and its bounds never work in a client's favour:

- a session nobody has mentioned for `retention_s` is forgotten, counted from its LAST observation;
- a client may hold `max_sessions_per_client` sessions. When that cap pushes out a session that is
  still TAINTED, the mirror can no longer tell that session from a new one, so for `retention_s`
  every session of that client it does not know counts as tainted. Flooding session ids is
  therefore not a way to launder a tainted session.

Keys are (client, session): the session id is chosen by the client and means nothing without the
authenticated client id, so one client can never touch another client's sessions.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field

from haso_house.domain.errors import InvalidValueError
from haso_house.domain.ids import ClientId, SessionId
from haso_house.domain.turn import TaintCause, TurnClaims
from haso_house.ports.clock import Clock
from haso_house.ports.telemetry import Telemetry
from haso_house.ports.telemetry_events import LogEvent
from haso_house.ports.telemetry_metrics import MetricName


@dataclass(slots=True)
class _Session:
    """What the mirror holds about one session.

    Attributes:
        last_seen: `Clock.monotonic()` of the latest `observe` that named this session.
        cause: Why the session is tainted, or None while it is clean. Set once, never cleared.
    """

    last_seen: float
    cause: TaintCause | None = None


@dataclass(slots=True)
class _ClientSessions:
    """The sessions of one client, and whether its unknown sessions are currently distrusted.

    Attributes:
        sessions: By session id, least recently observed first.
        distrust_until: Until this monotonic time an unknown session counts as tainted.
        distrust_cause: The cause of the tainted session the cap pushed out.
    """

    sessions: OrderedDict[SessionId, _Session] = field(
        default_factory=OrderedDict[SessionId, _Session]
    )
    distrust_until: float = 0.0
    distrust_cause: TaintCause | None = None

    def presumed_cause(self, now: float) -> TaintCause | None:
        """Return the taint an UNKNOWN session starts with at `now`, or None for a clean start."""
        return self.distrust_cause if now < self.distrust_until else None


class SessionTaint:
    """The taint ledger: monotone per (client, session), bounded, and never cleaned by forgetting.

    In-process state on one event loop; every method is synchronous and therefore atomic.
    """

    def __init__(
        self,
        clock: Clock,
        telemetry: Telemetry,
        *,
        retention_s: float = 3600.0,
        max_sessions_per_client: int = 64,
    ) -> None:
        """Create an empty mirror.

        Args:
            clock: Source of the monotonic time that retention is measured on.
            telemetry: Where `taint.raised` and `taint.claim.contradicted` are reported.
            retention_s: How long after its last observation a session is remembered.
            max_sessions_per_client: How many sessions one client may have remembered at once.

        Raises:
            InvalidValueError: A retention that is not positive, or a cap below one session.
        """
        if retention_s <= 0 or max_sessions_per_client < 1:
            raise InvalidValueError("taint retention must be positive and the session cap >= 1")
        self._clock = clock
        self._telemetry = telemetry
        self._retention_s = retention_s
        self._max_sessions = max_sessions_per_client
        self._clients: dict[ClientId, _ClientSessions] = {}

    def observe(self, client_id: ClientId, claims: TurnClaims) -> bool:
        """Fold this turn's claims in and return whether the session counts as tainted.

        An unusable claim names no session: it counts as tainted (`malformed_claim`), taints no
        remembered session and cleans none. Only ACTUATING use cases ask: a node's hello, acks
        and resource reads happen outside a turn, carry no claim by design and never come here.
        """
        session_id = claims.session_id
        if session_id is None or not claims.well_formed:
            self._raised(TaintCause.MALFORMED_CLAIM)
            return True
        now = self._clock.monotonic()
        held = self._clients.setdefault(client_id, _ClientSessions())
        self._forget_unseen(held, now)
        session = held.sessions.get(session_id)
        known = session is not None
        if session is None:
            session = _Session(last_seen=now, cause=held.presumed_cause(now))
            held.sessions[session_id] = session
            if session.cause is not None:
                self._raised(session.cause)
        else:
            session.last_seen = now
            held.sessions.move_to_end(session_id)
        self._fold(session, claims.tainted, known=known)
        self._enforce_cap(held, now)
        return session.cause is not None

    def taint_sessions_of(self, client_id: ClientId, cause: TaintCause) -> None:
        """Taint every session of `client_id` the mirror currently remembers.

        A session that begins afterwards is clean, and no other client is touched. Sweeping is not
        an observation: it does not extend how long a session is remembered.
        """
        held = self._clients.get(client_id)
        if held is None:
            return
        self._forget_unseen(held, self._clock.monotonic())
        for session in held.sessions.values():
            if session.cause is None:
                session.cause = cause
                self._raised(cause)

    def _fold(self, session: _Session, claimed_tainted: bool, *, known: bool) -> None:
        """Apply the monotone rule: a claim may taint a session and can never clean one."""
        if claimed_tainted:
            if session.cause is None:
                session.cause = TaintCause.CLAIMED
                self._raised(TaintCause.CLAIMED)
        elif known and session.cause is not None:
            # Only a session the mirror already HELD as tainted can be contradicted. A session
            # first seen inside a distrust window is presumed tainted, which its client cannot know.
            self._telemetry.event(LogEvent.TAINT_CLAIM_CONTRADICTED)
            self._telemetry.count(MetricName.TAINT_CONTRADICTIONS)

    def _forget_unseen(self, held: _ClientSessions, now: float) -> None:
        """Drop the sessions last observed `retention_s` or longer ago. This is the way back."""
        sessions = held.sessions
        while sessions:
            oldest = next(iter(sessions))
            if now - sessions[oldest].last_seen < self._retention_s:
                return
            del sessions[oldest]

    def _enforce_cap(self, held: _ClientSessions, now: float) -> None:
        """Push out the least recently observed sessions beyond the cap, without cleaning any."""
        while len(held.sessions) > self._max_sessions:
            _, dropped = held.sessions.popitem(last=False)
            if dropped.cause is not None:
                held.distrust_until = now + self._retention_s
                held.distrust_cause = dropped.cause

    def _raised(self, cause: TaintCause) -> None:
        self._telemetry.event(LogEvent.TAINT_RAISED, cause=cause)
        self._telemetry.count(MetricName.TAINT_RAISED, cause=cause)
