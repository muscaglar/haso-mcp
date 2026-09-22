"""Property tests over proposals drawn from Elm Cottage: nothing raises, and every limit holds."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from haso_house.domain import (
    EVIDENCE_CLOCK_TOLERANCE_S,
    KEY_ALONE_SERVICES,
    MAX_CHALLENGE_TTL_S,
    ActionKind,
    Approved,
    Client,
    ClientId,
    ConfirmationProof,
    DecisionId,
    EntityAction,
    EntityId,
    EntityLimits,
    EntryPoint,
    EventOrigin,
    Evidence,
    HouseService,
    KeyAloneScope,
    ManyWithoutWitness,
    NeedsConfirmation,
    NeverRules,
    PolicyDocument,
    ProposedAction,
    ProposedWork,
    Refused,
    Routine,
    RoutineId,
    RoutineRun,
    SessionId,
    SoftConfirmation,
    Tier,
    TurnClaims,
    outcome_of,
)
from haso_house.testing import (
    ELM_EPOCH,
    HALLWAY_CEILING,
    KITCHEN_BUTTON,
    LOUNGE_BUTTON,
    FakeClock,
    clean_claims,
    elm_policy,
    elm_snapshot,
    kitchen_node,
    lounge_node,
    operator_client,
    voice_client,
)
from tests.policy_engine.bench import REF, Bench, button_press, soft_yes, unattended

# ------------------------------------------------------------------------------------------------
# Hypothesis strategies: proposals and proofs drawn from Elm Cottage.
#
# Two families. WILD cases combine anything with anything (any client, any tool, thirteen unrelated
# entities, a NaN, a forged proof) and almost always end in a refusal: they show that nothing
# raises. PLAUSIBLE cases are what a voice node really sends (targets of one domain, mostly within
# the client's reach, a fitting action, mostly an honest proof), so that approvals and questions of
# both tiers are reached as well and their limits can be checked.
# ------------------------------------------------------------------------------------------------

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

EVERY_LIGHT_NODE = replace(
    lounge_node(),
    client_id=ClientId("every-light-node"),
    key_alone=KeyAloneScope(all_areas=True, domains=frozenset({"light"})),
)
"""All areas, lights only, on the key alone: the door release is a light, and in an area."""

VOICE_NODES = (kitchen_node(), lounge_node(), ROAMING_NODE, EVERY_LIGHT_NODE)
CLIENTS = (*VOICE_NODES, operator_client())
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


# ------------------------------------------------------------------------------------------------
# Properties over the proposals drawn above.
#
# `evaluate` and `explain` never raise for a well-typed proposal. A wrong mint would raise
# `ForgedApprovalError`, so this also shows that the engine never asks for an approval the domain
# would refuse. The two always agree, and whatever is approved stays inside every limit of its tier.
# ------------------------------------------------------------------------------------------------

PROPERTY = settings(derandomize=True, database=None, deadline=None, max_examples=600)
PARTY = Routine(RoutineId("party"), HALLWAY_CEILING, "Done.", key_alone=True)
"""A routine whose reference is a LIGHT: the type allows what the file parser refuses."""

MISFILED = replace(elm_policy(), routines=(*elm_policy().routines, PARTY))
TIGHT = replace(elm_policy(), limits=EntityLimits(2, 3))
"""Caps low enough for the generated requests to cross: asked about with `ask`, refused below."""
STRICT = replace(elm_policy(), limits=EntityLimits(2, 3, ManyWithoutWitness.REFUSE))
DOCUMENTS = st.sampled_from([elm_policy(), PolicyDocument(serial=1), MISFILED, TIGHT, STRICT])
KEY_ALONE_REACH = KEY_ALONE_SERVICES | {HouseService.SCRIPT_TURN_ON}


@PROPERTY
@given(case=cases, document=DOCUMENTS)
def test_evaluate_never_raises_and_whatever_it_allows_stays_inside_every_limit(
    case: Case, document: PolicyDocument
) -> None:
    proposal, proof = case
    bench = Bench.build(document)

    decision = bench.engine.evaluate(proposal, REF, bench.snapshot, proof)

    if not proposal.claims.well_formed:  # an unusable claim: tainted, and no wake word
        assert isinstance(decision, Refused)
    if isinstance(decision, Refused):
        work = proposal.work
        named = work.named_ids if isinstance(work, EntityAction) else frozenset[EntityId]()
        assert set(decision.blocked) <= named
        return
    ids = decision.action.entity_ids if isinstance(decision, Approved) else decision.entity_ids
    tier = decision.action.tier if isinstance(decision, Approved) else decision.tier
    targets = [bench.snapshot.entities[entity_id] for entity_id in ids]
    assert 0 < len(ids) <= document.limits.witness_max_entities
    assert tier in (Tier.KEY_ALONE, Tier.WITNESS)
    never = NeverRules.with_additions(document.never)
    assert all(never.match(target) is None for target in targets)
    if isinstance(proposal.work, EntityAction):
        readable = bench.engine.readable(proposal.client, targets, bench.snapshot)
        assert len(readable) == len(targets)
    if isinstance(decision, Approved):
        check_approval(decision, proposal, proof, bench, document.limits)


def check_approval(
    decision: Approved,
    proposal: ProposedAction,
    proof: ConfirmationProof | None,
    bench: Bench,
    limits: EntityLimits,
) -> None:
    action = decision.action
    services = {call.service for call in action.calls}
    assert bench.seal.covers(action)
    assert (action.client_id, action.tool) == (proposal.client.client_id, proposal.tool)
    assert (action.proof, action.ref) == (proof, REF)
    if proof is not None:
        # Only evidence may be ahead of the server's clock: Home Assistant's clock dated it.
        if isinstance(proof, Evidence):
            stamped, ahead = proof.observed_at, timedelta(seconds=EVIDENCE_CLOCK_TOLERANCE_S)
        else:
            stamped, ahead = proof.accepted_at, timedelta(0)
        age = bench.clock.now() - stamped
        assert -ahead <= age <= timedelta(seconds=MAX_CHALLENGE_TTL_S)
    if HouseService.SCRIPT_TURN_ON in services:
        assert isinstance(proposal.work, RoutineRun)
        assert proposal.tool is EntryPoint.RUN_ROUTINE
    if action.tier is Tier.KEY_ALONE:
        # More than the key-alone cap only ever runs on the key after a YES, for a client with no
        # witness set up, and never more than a key-alone approval holds.
        asked = (
            isinstance(proof, SoftConfirmation)
            and proposal.client.witness_pin is None
            and limits.many_without_witness is ManyWithoutWitness.ASK
        )
        own = limits.lowered_to(proposal.client.key_alone.max_entities)
        most = own.most_on_a_yes if asked else own.key_alone_max_entities
        assert len(action.entity_ids) <= most
        assert services <= KEY_ALONE_REACH
    else:
        assert isinstance(proof, Evidence)
        assert proof.client_id == proposal.client.client_id
        assert proof.witness == proposal.client.witness_pin
        assert proof.origin is EventOrigin.LOCAL


@PROPERTY
@given(case=cases, document=DOCUMENTS)
def test_explain_never_raises_and_always_agrees_with_evaluate(
    case: Case, document: PolicyDocument
) -> None:
    proposal, _ = case
    bench = Bench.build(document)

    explanation = bench.engine.explain(proposal, bench.snapshot)
    decision = bench.engine.evaluate(proposal, REF, bench.snapshot)

    assert explanation.outcome is outcome_of(decision)
    assert explanation.policy_serial == document.serial
    if isinstance(decision, Refused):
        assert (explanation.reason, explanation.tier) == (decision.reason, decision.tier)
        assert (explanation.services, explanation.adjustment) == ((), None)
    elif isinstance(decision, NeedsConfirmation):
        assert (explanation.confirmation, explanation.tier) == (decision.kind, decision.tier)
        assert {verdict.entity_id for verdict in explanation.verdicts} == set(decision.entity_ids)
    else:
        action = decision.action
        assert (explanation.confirmation, explanation.tier) == (None, action.tier)
        assert set(explanation.services) == {call.service for call in action.calls}
        assert explanation.adjustment == decision.adjustment
