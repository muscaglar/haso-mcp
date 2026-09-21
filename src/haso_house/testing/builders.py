"""Builders for domain values, so a test states only what it cares about.

Every builder takes keyword arguments with sensible defaults and returns an ordinary frozen domain
value. None of them hides behaviour; read the domain class to know what you got.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from haso_house.domain.approved import ActuationRef, ApprovalMinter, ApprovalSeal, ApprovedAction
from haso_house.domain.client_keys import ClientEntry, ClientsDocument, KeyCredential, key_hash
from haso_house.domain.clients import Client, ClientKind, KeyAloneScope, WitnessScope
from haso_house.domain.context import CallContext
from haso_house.domain.entities import Entity, EntityRef, EntityState
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.evidence import ConfirmationProof
from haso_house.domain.ids import (
    AreaId,
    ArgsDigest,
    ClientId,
    DecisionId,
    EntityId,
    IdempotencyKey,
    LabelId,
    PolicyHash,
    RequestId,
    SessionId,
    parse_entity_id,
)
from haso_house.domain.json_types import JsonValue
from haso_house.domain.scopes import Scope
from haso_house.domain.services import ServiceCall
from haso_house.domain.tiers import Tier
from haso_house.domain.turn import TurnClaims
from haso_house.testing.fake_clock import ELM_EPOCH

VOICE_SCOPES = frozenset({Scope.HOUSE_ACT, Scope.HOUSE_READ, Scope.NODE_SELF})


def make_entity(
    entity_id: str,
    *,
    area: str | None = None,
    name: str | None = None,
    platform: str = "demo",
    unique_id: str | None = None,
    labels: Iterable[str] = (),
    device_class: str | None = None,
    supported_features: int = 0,
    aliases: tuple[str, ...] = (),
    device_id: str | None = None,
) -> Entity:
    """Build an entity. Name and unique id default to something derived from the entity id."""
    checked = parse_entity_id(entity_id)
    domain, _, object_id = checked.partition(".")
    return Entity(
        entity_id=checked,
        ref=EntityRef(domain, platform, unique_id or f"elm-{object_id.replace('_', '-')}"),
        name=name or object_id.replace("_", " ").title(),
        area_id=AreaId(area) if area else None,
        labels=frozenset(LabelId(label) for label in labels),
        aliases=aliases,
        device_class=device_class,
        supported_features=supported_features,
        device_id=device_id,
    )


def make_state(
    entity_id: str, state: str, at: datetime = ELM_EPOCH, **attributes: JsonValue
) -> EntityState:
    """Build a state that last changed, and was last updated, at `at`."""
    return EntityState(EntityId(entity_id), state, at, at, attributes)


def voice_client(
    client_id: str = "kitchen-node",
    *,
    area: str = "kitchen",
    shared: Iterable[EntityRef] = (),
    witness_areas: Iterable[str] = (),
    witness_labels: Iterable[str] = (),
    witness_pin: EntityRef | None = None,
    anchor: EntityRef | None = None,
    suspended: bool = False,
) -> Client:
    """Build a voice node whose key-alone reach is its own area plus `shared`."""
    return Client(
        client_id=ClientId(client_id),
        kind=ClientKind.VOICE,
        scopes=VOICE_SCOPES,
        area=AreaId(area),
        key_alone=KeyAloneScope(frozenset({AreaId(area)}), frozenset(shared)),
        witness_scope=WitnessScope(
            frozenset(AreaId(name) for name in witness_areas),
            frozenset(LabelId(label) for label in witness_labels),
        ),
        witness_pin=witness_pin,
        anchor=anchor,
        suspended=suspended,
    )


def operator_client(client_id: str = "laptop") -> Client:
    """Build a read-only operator."""
    return Client(ClientId(client_id), ClientKind.OPERATOR, frozenset({Scope.OPERATOR_READ}))


def automation_client(client_id: str = "house-automations") -> Client:
    """Build an automation that may call the announce hook and nothing else."""
    return Client(ClientId(client_id), ClientKind.AUTOMATION, frozenset({Scope.HOOKS_ANNOUNCE}))


def client_entry(
    client: Client, *plain_keys: str, not_after: datetime | None = None
) -> ClientEntry:
    """Pair a client with the hashes of `plain_keys`. Two keys imitate a rotation overlap."""
    return ClientEntry(client, tuple(KeyCredential(key_hash(key), not_after) for key in plain_keys))


def clients_document(*entries: ClientEntry, serial: int = 1) -> ClientsDocument:
    """Build the parsed form of a clients.yaml."""
    return ClientsDocument(serial, entries)


def clean_claims(
    session_id: str = "session-1", *, transcript: str = "", media_playing: bool = False
) -> TurnClaims:
    """Build the claims of an untainted turn that began with a wake word."""
    return TurnClaims(
        session_id=SessionId(session_id),
        wake_word=True,
        tainted=False,
        sources=(),
        transcript=transcript,
        media_playing=media_playing,
    )


def call_context(
    client: Client,
    tool: EntryPoint,
    *,
    claims: TurnClaims | None = None,
    request_id: str = "request-1",
    received_at: datetime = ELM_EPOCH,
) -> CallContext:
    """Build the context an adapter would hand a use case. Claims default to a clean turn."""
    return CallContext(
        request_id=RequestId(request_id),
        client=client,
        tool=tool,
        claims=claims if claims is not None else clean_claims(),
        received_at=received_at,
    )


def actuation_ref(
    idempotency_key: str = "turn-1-call-1",
    *,
    args_digest: str = "digest-1",
    request_id: str = "request-1",
) -> ActuationRef:
    """Build the reference that ties an approval to the call that asked for it."""
    return ActuationRef(
        RequestId(request_id), IdempotencyKey(idempotency_key), ArgsDigest(args_digest)
    )


def approval_authority() -> tuple[ApprovalSeal, ApprovalMinter]:
    """Create a seal and claim its minter, as the composition root does.

    Tests of an executor give it the seal and mint with the minter. This helper and the policy
    engine are the only places that may hold a minter; a meta-test enforces it.
    """
    seal = ApprovalSeal()
    return seal, seal.claim_minter()


def approved_action(
    minter: ApprovalMinter,
    calls: tuple[ServiceCall, ...],
    *,
    client_id: str = "kitchen-node",
    tier: Tier = Tier.KEY_ALONE,
    tool: EntryPoint = EntryPoint.ACT,
    proof: ConfirmationProof | None = None,
    idempotency_key: str = "turn-1-call-1",
    args_digest: str = "digest-1",
    decision_id: str = "decision-1",
    request_id: str = "request-1",
    approved_at: datetime = ELM_EPOCH,
) -> ApprovedAction:
    """Mint an approval for `calls` without running a policy engine."""
    return minter.mint(
        decision_id=DecisionId(decision_id),
        client_id=ClientId(client_id),
        tool=tool,
        tier=tier,
        calls=calls,
        ref=actuation_ref(idempotency_key, args_digest=args_digest, request_id=request_id),
        policy_hash=PolicyHash("policy-hash-1"),
        approved_at=approved_at,
        proof=proof,
    )
