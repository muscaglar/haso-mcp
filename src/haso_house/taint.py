"""The session taint mirror: the server's own, monotone view of which sessions are tainted.

A client's claim can taint a session and never clean one. The mirror is bounded, and when its
per-client cap pushes out a TAINTED session, that client's unknown sessions count as tainted for
`retention_s`: flooding session ids does not launder a tainted session.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field

from haso_house.domain import ClientId, InvalidValueError, SessionId, TaintCause, TurnClaims
from haso_house.ports import Clock, LogEvent, MetricName, Telemetry


@dataclass(slots=True)
class _Session:
    """What the mirror holds about one session.

    `last_seen` is monotonic time; `cause` is None while clean, set once and never cleared.
    """

    last_seen: float
    cause: TaintCause | None = None


@dataclass(slots=True)
class _ClientSessions:
    """The sessions of one client, and whether its unknown sessions are currently distrusted.

    `sessions` is ordered least recently observed first; `distrust_until` is monotonic time.
    """

    sessions: OrderedDict[SessionId, _Session] = field(
        default_factory=OrderedDict[SessionId, _Session]
    )
    distrust_until: float = 0.0

    def presumed_cause(self, now: float) -> TaintCause | None:
        """Return the taint an UNKNOWN session starts with at `now`, or None for a clean start."""
        return TaintCause.FORGOTTEN_TAINT if now < self.distrust_until else None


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
        """Create an empty mirror; `retention_s` counts from a session's LAST observation.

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

        An unusable claim counts as tainted, but taints no remembered session and cleans none.
        """
        session_id = claims.session_id
        if session_id is None or not claims.well_formed:
            self._raised(TaintCause.MALFORMED_CLAIM)
            return True
        session, known = self._seen_now(client_id, session_id)
        self._fold(session, claims.tainted, known=known)
        return session.cause is not None

    def peek(self, client_id: ClientId, claims: TurnClaims) -> bool:
        """What `observe` would answer, with nothing folded in, remembered, pushed out or reported.

        A dry run asks this way: replayed sessions must not crowd the live ones out of the mirror.
        """
        session_id, held = claims.session_id, self._clients.get(client_id)
        if session_id is None or not claims.well_formed or claims.tainted:
            return True
        if held is None:
            return False
        now = self._clock.monotonic()
        session = held.sessions.get(session_id)
        if session is None or now - session.last_seen >= self._retention_s:
            return held.presumed_cause(now) is not None
        return session.cause is not None

    def taint_session(self, client_id: ClientId, session_id: SessionId, cause: TaintCause) -> None:
        """Taint one session, whether the mirror knew it or not. It stays tainted like any other."""
        session, _ = self._seen_now(client_id, session_id)
        if session.cause is None:
            session.cause = cause
            self._raised(cause)

    def taint_sessions_of(self, client_id: ClientId, cause: TaintCause) -> None:
        """Taint every session of `client_id` the mirror currently remembers.

        A session that begins afterwards is clean. This does not extend any session's retention.
        """
        held = self._clients.get(client_id)
        if held is None:
            return
        self._forget_unseen(held, self._clock.monotonic())
        for session in held.sessions.values():
            if session.cause is None:
                session.cause = cause
                self._raised(cause)

    def _seen_now(self, client_id: ClientId, session_id: SessionId) -> tuple[_Session, bool]:
        """The session, observed now, and whether the mirror already held it; the cap applied."""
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
        self._enforce_cap(held, now)
        return session, known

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

    def _raised(self, cause: TaintCause) -> None:
        self._telemetry.event(LogEvent.TAINT_RAISED, cause=cause)
        self._telemetry.count(MetricName.TAINT_RAISED, cause=cause)
