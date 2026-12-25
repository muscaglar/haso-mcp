"""What `haso-mcp lint` warns of: names that resolve, and open or protect less than they seem to.

Every function returns whole lines, sorted, from one snapshot of the house. None of them is an
error: the server does exactly what `docs/CONTRACTS.md` says, and the owner may have meant it.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence

from haso_house.domain import (
    CRITICAL_LABEL,
    GROUP_PLATFORM,
    WITNESS_LABEL,
    Client,
    Entity,
    HouseSnapshot,
    NeverRules,
    PolicyDocument,
    Tier,
    covers,
)
from haso_house.policy import group_leaves, group_verdict


def group_warnings(
    clients: Sequence[Client], policy: PolicyDocument, snapshot: HouseSnapshot
) -> list[str]:
    """What the owner said of a Home Assistant GROUP, and its members do not answer to.

    A group is judged as its members: a label or a NEVER entry of its own holds for a request that
    goes through it, and a `shared` pin of it opens none of them.
    """
    never = NeverRules.with_additions(policy.never)
    return sorted((*_open_members(never, snapshot), *_shared_groups(clients, snapshot)))


def _open_members(never: NeverRules, snapshot: HouseSnapshot) -> Iterator[str]:
    """The members that a request can move by themselves although their group is held back."""
    pointed = NeverRules(tuple(rule for rule in never.rules if rule.singles_out))
    for group in snapshot.entities.values():
        said = group_verdict(pointed, group) if group.ref.platform == GROUP_PLATFORM else None
        if said is None:  # or a rule for the whole kind, which holds for each member anyway
            continue
        members = _members(group, snapshot)
        still_open = None if members is None else [m for m in members if never.match(m) is None]
        if said.tier is Tier.NEVER:
            labelled = CRITICAL_LABEL in group.labels
            what = "critical_power" if labelled else f"never {said.rule_id}"
            does = "refuses only a request that goes through the group"
            mend = "label its members, or their devices, too" if labelled else "pin its members too"
        else:
            if still_open is not None:
                still_open = [m for m in still_open if WITNESS_LABEL not in m.labels]
            what = "haso_witness"
            does = "asks for the press only when a request goes through the group"
            mend = "these move without it by name, by a room the group is not in and by `undo`"
        if still_open is None or still_open:
            told = _told(still_open)
            yield f"warning: {group.entity_id}: {what} on a group {does}; {mend}: {told}"


def _shared_groups(clients: Sequence[Client], snapshot: HouseSnapshot) -> Iterator[str]:
    """A `shared` pin of a group whose members the client's key alone does not reach."""
    for client in clients:
        for ref in client.key_alone.shared:
            group = snapshot.by_ref(ref) if ref.platform == GROUP_PLATFORM else None
            if group is None:  # no group, or one that is gone: `client_problems` says so
                continue
            members = _members(group, snapshot)
            beyond = [m for m in members or () if not covers(client.key_alone, m, snapshot.areas)]
            if members is None or beyond:
                told = _told(None if members is None else beyond)
                yield (
                    f"warning: client {client.client_id}: key_alone.shared {group.entity_id} is a "
                    "group: the pin lets the client find it, and opens none of its members; pin "
                    f"those that its key alone does not reach: {told}"
                )


def _members(group: Entity, snapshot: HouseSnapshot) -> tuple[Entity, ...] | None:
    leaves = group_leaves(snapshot, [group])
    return None if leaves is None else leaves.members


def _told(entities: Iterable[Entity] | None) -> str:
    """Entity ids in order; what stands there when a member list cannot be read."""
    if entities is None:
        return "it lists none now"
    return ", ".join(sorted(entity.entity_id for entity in entities))
