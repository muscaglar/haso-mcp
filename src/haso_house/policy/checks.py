"""Pure checks the policy engine makes of one target and of one confirmation proof.

No I/O, no clock and no telemetry: each takes everything it judges as an argument.
"""

from __future__ import annotations

from collections.abc import Container, Iterable
from datetime import datetime, timedelta

from haso_house.domain import (
    EVIDENCE_CLOCK_TOLERANCE_S,
    GROUP_PLATFORM,
    KEY_ALONE_SERVICES,
    MAX_CHALLENGE_TTL_S,
    OCCUPANCY_PLATFORMS,
    SCRIPT_DOMAIN,
    WITNESS_LABEL,
    AreaId,
    AuditedTargets,
    Client,
    ConfirmationKind,
    ConfirmationProof,
    Entity,
    EntityId,
    EntityVerdict,
    EntryPoint,
    EventOrigin,
    HouseService,
    HouseSnapshot,
    NeverRules,
    ProposedAction,
    ReasonCode,
    Routine,
    SoftConfirmation,
    SoftConfirmPolicy,
    Tier,
    VerdictRule,
    covers,
    withheld_scripts,
)
from haso_house.policy.rules import Leaves, group_verdict, switched_behind, verdict_behind

_R = ReasonCode
_V = VerdictRule

_SCENE = HouseService.SCENE_TURN_ON.domain
_SETTING = "config"
"""The entity category of a device's settings. A `diagnostic` (a battery) is a reading."""

REFUSALS: tuple[tuple[VerdictRule, ReasonCode], ...] = (
    (_V.OUT_OF_SCOPE, _R.OUT_OF_SCOPE),
    (_V.NEVER_RULE, _R.NEVER_TIER),
    (_V.UNAUDITED_SCENE, _R.OUT_OF_SCOPE),
    (_V.SCENE_CHANGED, _R.OUT_OF_SCOPE),
    (_V.UNDECLARED_SCRIPT, _R.UNKNOWN_ROUTINE),
    (_V.NOT_IN_SERVICE_TABLE, _R.UNSUPPORTED_ACTION),
)
"""The verdicts that refuse a WHOLE request, in the order they are looked for across its targets.
Scope precedes NEVER, so a NEVER refusal only ever concerns what the caller may already see.

`volume_unknown` is not one of them: that target is sent nothing, and the others go ahead."""

AS_IF_ABSENT = frozenset({_R.OUT_OF_SCOPE, _R.UNKNOWN_ROUTINE})
"""The refusals that a caller hears as "there is no such thing". `/metrics` takes no key, so what
it counted of one would tell a key what its answer withheld: the log has it, the page does not."""

MAX_PROOF_AGE = timedelta(seconds=MAX_CHALLENGE_TTL_S)
"""A proof older than one challenge lifetime proves nothing about THIS request."""

CLOCK_TOLERANCE = timedelta(seconds=EVIDENCE_CLOCK_TOLERANCE_S)
"""How far ahead of the server's clock a press may be stamped by Home Assistant's."""


def reach_of(
    client: Client, entity: Entity, areas: Container[AreaId], routines: Iterable[Routine]
) -> VerdictRule | None:
    """The scope that puts `entity` within the client's reach. None denies: the default.

    `covers` decides; this only names the scope, for the verdict and the reach list. The script
    of a routine (`routines` are policy.yaml's) that there is not for this client is in no scope:
    in a room the client may read, its name would tell of the routine.
    """
    if entity.domain == SCRIPT_DOMAIN and entity.ref in withheld_scripts(client, routines):
        return None
    if covers(client.key_alone, entity, areas):
        pinned = entity.ref in client.key_alone.shared
        return _V.KEY_ALONE_SHARED if pinned else _V.KEY_ALONE_AREA
    if covers(client.witness_scope, entity, areas):
        return _V.WITNESS_SCOPE
    return None


def witness_rule(
    reach: VerdictRule, service: HouseService, entity: Entity, unbounded: VerdictRule | None
) -> VerdictRule | None:
    """The rule that makes one supported, in-scope target need a witness, if any does.

    `unbounded` is the planner's: a number no clamp bounds, a colour the owner did not open.
    """
    if reach is _V.WITNESS_SCOPE:
        return reach
    if service not in KEY_ALONE_SERVICES:
        return _V.WITNESS_SERVICE
    if WITNESS_LABEL in entity.labels:
        return _V.WITNESS_LABEL
    return unbounded


def audit_rule(
    audited: AuditedTargets,
    service: HouseService,
    entity: Entity,
    snapshot: HouseSnapshot,
    never: NeverRules,
) -> VerdictRule | None:
    """The rule that refuses a scene (or a script) the owner has not reviewed as it is now."""
    if not audited.permits(service, entity):
        return _V.UNAUDITED_SCENE
    if service is HouseService.SCENE_TURN_ON and audited.unreviewed(entity, snapshot, never) != ():
        return _V.SCENE_CHANGED
    return None


def said_beside(
    never: NeverRules, snapshot: HouseSnapshot, targets: Leaves, behind: Leaves
) -> tuple[EntityVerdict, ...]:
    """What the owner said of the things a request moves BESIDE its targets, each by itself.

    That is of the groups among `targets` that were taken apart, of what is switched `behind` a
    light that shows a switch group, and of what a scene sets now: NEVER, or `haso_witness`. A
    NEVER thing in a scene is no verdict of its own, for it refuses the scene (`audit_rule`).
    """
    said = [group_verdict(never, group) for group in targets.groups]
    said += [verdict_behind(never, each) for each in (*behind.groups, *behind.members)]
    said += [
        EntityVerdict(entity.entity_id, Tier.WITNESS, _V.WITNESS_LABEL)
        for entity in _set_by_scenes(snapshot, targets.members)
        if WITNESS_LABEL in entity.labels
    ]
    return tuple(verdict for verdict in said if verdict is not None)


def _set_by_scenes(snapshot: HouseSnapshot, targets: Iterable[Entity]) -> tuple[Entity, ...]:
    """What the scenes among `targets` set NOW, by entity id.

    A group stands there and so do its members, and beside a light that shows a switch that switch.
    What a list names and the house has not is passed over: Home Assistant moves nothing there.
    """
    queue = [EntityId(m) for t in targets if t.domain == _SCENE for m in _listed(snapshot, t)]
    found: dict[EntityId, Entity] = {}
    while queue:
        entity = snapshot.entities.get(queue.pop())
        while entity is not None and entity.entity_id not in found:
            found[entity.entity_id] = entity
            if entity.ref.platform == GROUP_PLATFORM:
                queue += [EntityId(member) for member in _listed(snapshot, entity)]
            entity = entity.shows
    return tuple(found[entity_id] for entity_id in sorted(found))


def _listed(snapshot: HouseSnapshot, entity: Entity) -> tuple[str, ...]:
    return snapshot.members_of(entity.entity_id) or ()


def may_read(
    client: Client,
    entity: Entity,
    snapshot: HouseSnapshot,
    routines: Iterable[Routine],
    never: NeverRules,
) -> bool:
    """Whether `client` may READ `entity`: it is within its reach, and nothing withholds it.

    Withheld from every client is what is NEVER, and a light that no request can move, because of
    what it switches (`_is_shut`): offered as a thing of the room it would be one that never works.

    What its entry does not name under `shared` is withheld from a client where it tells of a
    PERSON, not of the room it stands in: labelled `haso_private`, or of a platform that follows
    phones. And a device put in a room brings its SETTINGS along (`entity_category: config`): what
    a phone's or a panel's device remembers for somebody is no reading of the room. One of those a
    label under `witness_scope` names too. To ACT on any of them is `reach_of`'s, as ever.
    """
    reach = reach_of(client, entity, snapshot.areas, routines)
    if reach is None or never.match(entity) is not None or _is_shut(entity, snapshot, never):
        return False
    if reach is _V.KEY_ALONE_SHARED:
        return True
    if entity.is_private or entity.ref.platform in OCCUPANCY_PLATFORMS:
        return False
    return entity.entity_category != _SETTING or bool(entity.labels & client.witness_scope.labels)


def _is_shut(light: Entity, snapshot: HouseSnapshot, never: NeverRules) -> bool:
    """Whether `light` shows a switch group with a NEVER switch in it, or one that lists nothing.

    The engine refuses it whenever it is asked for. It costs nothing for all other entities, and
    every one of the house is asked about.
    """
    if light.shows is None or light.shows.ref.platform != GROUP_PLATFORM:
        return False
    behind = switched_behind(snapshot, (light,))
    if behind is None:
        return True
    said = (verdict_behind(never, each) for each in (*behind.groups, *behind.members))
    return any(verdict is not None and verdict.tier is Tier.NEVER for verdict in said)


def objection_to(
    proposal: ProposedAction,
    snapshot: HouseSnapshot,
    proof: ConfirmationProof | None,
    tier: Tier,
    now: datetime,
) -> ReasonCode | None:
    """Steps 6 and 8: why an otherwise allowed proposal is refused after all, if it is."""
    claims = proposal.claims
    # A claim can only RAISE what the server already holds.
    tainted = proposal.session_tainted or claims.tainted
    # Speech that followed a wake word reached the fast path with no model in between.
    attended = proposal.tool is EntryPoint.HANDLE_UTTERANCE and claims.wake_word
    if tainted and not attended:
        return _R.TAINTED_SESSION
    pin = proposal.client.witness_pin
    if tier is Tier.WITNESS and (pin is None or snapshot.by_ref(pin) is None):
        return _R.WITNESS_UNAVAILABLE
    if proof is not None and not proof_is_enough(proof, proposal.client, tier, now):
        return _R.CHALLENGE_MISMATCH
    return None


def confirmation_owed(
    proposal: ProposedAction,
    proof: ConfirmationProof | None,
    tier: Tier,
    soft: SoftConfirmPolicy,
    always: bool,
) -> ConfirmationKind | None:
    """Step 8: which confirmation is still owed. A soft one is only ever asked for KEY_ALONE.

    `always`: a yes is owed whatever the turn claims: the count alone asked for a witness the
    client has not got, the routine asks its own question, or the client's `confirm` covers the
    request. A WITNESS tier still owes the press.
    """
    if proof is not None:
        return None
    if tier is Tier.WITNESS:
        return ConfirmationKind.WITNESS
    claims = proposal.claims
    unattended = soft.when_no_wake_word and not claims.wake_word
    over_media = soft.when_media_playing and claims.media_playing
    return ConfirmationKind.SOFT if unattended or over_media or always else None


def proof_is_enough(proof: ConfirmationProof, client: Client, tier: Tier, now: datetime) -> bool:
    """Whether `proof` is fresh, strong enough for `tier`, and bound to this client and its pin."""
    if isinstance(proof, SoftConfirmation):
        # A client's own yes never opens the WITNESS tier.
        return tier is Tier.KEY_ALONE and _is_fresh(proof.accepted_at, now)
    return (
        proof.client_id == client.client_id
        and proof.witness == client.witness_pin
        and proof.origin is EventOrigin.LOCAL
        and _is_fresh(proof.observed_at, now, ahead=CLOCK_TOLERANCE)
    )


def _is_fresh(stamped: datetime, now: datetime, *, ahead: timedelta = timedelta(0)) -> bool:
    """Whether a proof's time is zoned, at most `ahead` of `now` and one challenge lifetime old.

    Never wider than `ApprovedAction`'s own bounds, or minting would raise inside `evaluate`.
    """
    return stamped.utcoffset() is not None and -ahead <= now - stamped <= MAX_PROOF_AGE
