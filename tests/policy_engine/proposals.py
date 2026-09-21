"""Hypothesis strategies: proposals and proofs drawn from Elm Cottage.

Two families. WILD cases combine anything with anything (any client, any tool, thirteen unrelated
entities, a NaN, a forged proof) and almost always end in a refusal: they show that nothing
raises. PLAUSIBLE cases are what a voice node really sends (targets of one domain, mostly within
the client's reach, a fitting action, mostly an honest proof), so that approvals and questions of
both tiers are reached as well and their limits can be checked.
"""

from __future__ import annotations

from datetime import timedelta

from hypothesis import strategies as st

from haso_house.domain.actions import ActionKind
from haso_house.domain.clients import Client
from haso_house.domain.decisions import EntityAction, ProposedAction, ProposedWork, RoutineRun
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.evidence import ConfirmationProof, EventOrigin
from haso_house.domain.ids import DecisionId, EntityId, RoutineId, SessionId
from haso_house.domain.turn import TurnClaims
from haso_house.testing.builders import (
    automation_client,
    clean_claims,
    operator_client,
    voice_client,
)
from haso_house.testing.elm_cottage import (
    KITCHEN_BUTTON,
    LOUNGE_BUTTON,
    elm_snapshot,
    kitchen_node,
    lounge_node,
)
from haso_house.testing.fake_clock import ELM_EPOCH, FakeClock
from tests.policy_engine.bench import button_press, soft_yes, unattended

type Case = tuple[ProposedAction, ConfirmationProof | None]

K = ActionKind
HOUSE = tuple(elm_snapshot(FakeClock()).entities.values())
ROAMING_NODE = voice_client(
    "roaming-node",
    area="hallway",
    witness_areas=["kitchen", "lounge", "study", "bedroom"],
    witness_pin=LOUNGE_BUTTON,
)
"""A node that reaches every room with a witness: all the lights, and the NEVER entities too."""

VOICE_NODES = (kitchen_node(), lounge_node(), ROAMING_NODE)
CLIENTS = (*VOICE_NODES, operator_client(), automation_client())
REQUESTS: tuple[tuple[str, ActionKind, float | str | None], ...] = (
    ("light", K.TURN_ON, None),
    ("light", K.TURN_OFF, None),
    ("light", K.SET_BRIGHTNESS, 40.0),
    ("scene", K.TURN_ON, None),
    ("media_player", K.SET_VOLUME, 90.0),
    ("media_player", K.MEDIA_PAUSE, None),
    ("climate", K.SET_TEMPERATURE, 28.0),
    ("climate", K.SET_TEMPERATURE, 23),
    ("climate", K.SET_HVAC_MODE, "heat"),
    ("cover", K.OPEN, None),
    ("cover", K.SET_POSITION, 30.0),
    ("vacuum", K.START, None),
    ("lock", K.TURN_ON, None),
    ("switch", K.TURN_OFF, None),
)
"""(domain, action, value): what a node asks for, the refused kinds included."""

_values = st.one_of(
    st.none(),
    st.booleans(),
    st.floats(allow_nan=True, allow_infinity=True),
    st.integers(min_value=-(10**400), max_value=10**400),
    st.sampled_from([21, 23.0, 28, 40, 150, "heat", "off", "28", "", "twenty"]),
)
_units = st.sampled_from([None, "", "%", "°C", "°F", "degrees", "furlongs"])
_transcripts = st.sampled_from(["", "set it to twenty three", "volume 55 please", "23", "?"])
_any_claims = st.one_of(
    st.just(TurnClaims.untrusted()),
    st.builds(
        TurnClaims,
        session_id=st.just(SessionId("session-1")),
        wake_word=st.booleans(),
        tainted=st.booleans(),
        sources=st.just(()),
        transcript=_transcripts,
        media_playing=st.booleans(),
        well_formed=st.booleans(),
    ),
)
_usual_claims = st.sampled_from(
    [
        clean_claims(),
        clean_claims(transcript="make it twenty three"),
        clean_claims(media_playing=True),
        unattended(),
        TurnClaims.untrusted(),
    ]
)
_routines = st.builds(
    RoutineRun, routine=st.sampled_from(["goodnight", "welcome_home", "party"]).map(RoutineId)
)
_moments = st.integers(min_value=-120, max_value=30).map(
    lambda seconds: ELM_EPOCH + timedelta(seconds=seconds)
)
"""Around the bench's "now": stale, fresh and from the future."""

_any_yes = st.builds(soft_yes, accepted_at=_moments)
_any_press = st.builds(
    button_press,
    client_id=st.sampled_from([client.client_id for client in VOICE_NODES]),
    witness=st.sampled_from([KITCHEN_BUTTON, LOUNGE_BUTTON]),
    origin=st.sampled_from(EventOrigin),
    observed_at=_moments,
)

_few = st.lists(st.sampled_from(HOUSE), max_size=6)
_crowd = st.lists(st.sampled_from(HOUSE), min_size=11, max_size=15, unique=True)
"""Around the 12-target limit, on both sides of it."""


def _proposal(
    client: Client, tool: EntryPoint, claims: TurnClaims, tainted: bool, work: ProposedWork
) -> ProposedAction:
    return ProposedAction(DecisionId("decision-1"), client, tool, claims, tainted, work)


def _reaches(client: Client, area: str | None) -> bool:
    return area in client.key_alone.areas or area in client.witness_scope.areas


@st.composite
def wild_cases(draw: st.DrawFn) -> Case:
    """Anything with anything. Well-typed, and otherwise as wrong as a caller could get it."""
    entities = draw(st.one_of(_few, _few, _crowd))
    named = draw(st.frozensets(st.sampled_from([e.entity_id for e in HOUSE]), max_size=4))
    action = EntityAction(
        draw(st.sampled_from(ActionKind)), tuple(entities), draw(_values), draw(_units), named
    )
    work = draw(st.one_of(st.just(action), _routines))
    proposal = _proposal(
        draw(st.sampled_from(CLIENTS)),
        draw(st.sampled_from(EntryPoint)),
        draw(_any_claims),
        draw(st.booleans()),
        work,
    )
    return proposal, draw(st.one_of(st.none(), _any_yes, _any_press))


@st.composite
def plausible_cases(draw: st.DrawFn) -> Case:
    """What a voice node really sends, with the proof its own button would usually produce."""
    client = draw(st.sampled_from(VOICE_NODES))
    if draw(st.integers(min_value=0, max_value=4)) == 0:
        work: ProposedWork = draw(_routines)
        tool = EntryPoint.RUN_ROUTINE
    else:
        domain, kind, value = draw(st.sampled_from(REQUESTS))
        of_domain = [entity for entity in HOUSE if entity.domain == domain]
        nearby = [entity for entity in of_domain if _reaches(client, entity.area_id)]
        pool = nearby if nearby and draw(st.integers(min_value=0, max_value=5)) else of_domain
        entities = draw(st.lists(st.sampled_from(pool), min_size=1, max_size=14, unique=True))
        given = frozenset(entity.entity_id for entity in entities)
        named = given if draw(st.booleans()) else frozenset[EntityId]()
        work = EntityAction(kind, tuple(entities), value, None, named)
        tool = draw(st.sampled_from([EntryPoint.ACT, EntryPoint.HANDLE_UTTERANCE]))
    tainted = draw(st.integers(min_value=0, max_value=5)) == 0
    proposal = _proposal(client, tool, draw(_usual_claims), tainted, work)
    pin = client.witness_pin or KITCHEN_BUTTON
    honest = button_press(client.client_id, witness=pin)
    return proposal, draw(st.sampled_from([None, None, honest, honest, soft_yes()]))


cases: st.SearchStrategy[Case] = st.one_of(wild_cases(), plausible_cases(), plausible_cases())
"""Every case the property tests run on: one part wild, two parts plausible."""
