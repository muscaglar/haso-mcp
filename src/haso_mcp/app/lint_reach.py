"""What `haso-mcp lint` says of labels, rules, groups and caps that do less than they seem to.

`label_problems` and `phone_problems` find errors. All the others yield warnings, read from one
snapshot of the house: the server does exactly what `docs/CONTRACTS.md` says, and the owner may
have meant it.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence

from haso_house.domain import (
    CRITICAL_LABEL,
    GROUP_PLATFORM,
    PRIVATE_LABEL,
    WITNESS_LABEL,
    Client,
    Entity,
    HouseSnapshot,
    LabelId,
    ManyWithoutWitness,
    NeverRules,
    PolicyDocument,
    Scope,
    Tier,
    covers,
)
from haso_house.policy import group_leaves, group_verdict
from haso_mcp.app.household import Household

_EVERYWHERE = frozenset({"climate", "cover", "light", "media_player", "vacuum"})
"""What a request about the whole house can be about; a scene or a script is asked for by name."""


def label_problems(clients: Sequence[Client], snapshot: HouseSnapshot) -> Iterator[str | None]:
    """One answer per label under `witness_scope`; None for one that something in the house wears.

    Not for `haso_witness`, which the examples list before anything wears it: `reach_warnings`.
    """
    worn = _worn(snapshot)
    for client in clients:
        for label in sorted(client.witness_scope.labels - {WITNESS_LABEL}):
            nothing = f"client {client.client_id}: witness_scope.labels {label} is on nothing"
            yield None if label in worn else f"{nothing} in the house, so it opens nothing"


def phone_problems(
    household: Household | None, phones: frozenset[str] | None
) -> Iterator[str | None]:
    """One answer per person of household.yaml, against `phones`; see `LintReport.of`."""
    config = None if household is None else household.config.phones
    if config is None or phones is None:
        return
    for person in config.people:
        gone = f"phones {person.name}: Home Assistant has no action notify.{person.notify}"
        yield None if person.notify in phones else gone


def reach_warnings(
    clients: Sequence[Client], policy: PolicyDocument, snapshot: HouseSnapshot
) -> list[str]:
    """Every warning of this module, as whole lines; those of one kind stand together, sorted."""
    never = NeverRules.with_additions(policy.never)
    acting = [c for c in clients if Scope.HOUSE_ACT in c.scopes and not c.suspended]
    kinds = (
        _left_out(snapshot),
        _short_of_the_cap(acting, policy),
        _without_a_room(acting, never, snapshot),
        _unworn(clients, snapshot),
        _labelled_areas(clients, policy, snapshot),
        _empty_rules(policy, snapshot),
        _open_members(never, snapshot),
        _shared_groups(clients, snapshot),
    )
    return [f"warning: {line}" for kind in kinds for line in sorted(kind)]


def _left_out(snapshot: HouseSnapshot) -> Iterator[str]:
    """What Home Assistant has and the server left out, so that no other check can name it."""
    if snapshot.unreadable:
        yield (
            "left out of the house, because Home Assistant gives no readable unique id for it or "
            "a device that is not in its device list, so its labels cannot be known; nobody can "
            "move or read it, and a scene that sets it does not run: "
            f"{', '.join(sorted(snapshot.unreadable))}"
        )


def _worn(snapshot: HouseSnapshot) -> frozenset[LabelId]:
    return frozenset(label for each in snapshot.entities.values() for label in each.labels)


def _short_of_the_cap(clients: Sequence[Client], policy: PolicyDocument) -> Iterator[str]:
    """A cap that a client with no button is refused below: a yes opens fewer things."""
    limits = policy.limits
    if limits.many_without_witness is not ManyWithoutWitness.ASK:
        return
    if limits.witness_max_entities <= limits.most_on_a_yes:
        return
    asked = sorted(c.client_id for c in clients if c.witness_pin is None)
    if asked:
        yield (
            f"limits.witness_max_entities {limits.witness_max_entities} holds for a press of the "
            f"button only: a yes opens {limits.most_on_a_yes} things at most, and more are refused "
            f"to a client with no witness: {', '.join(asked)}"
        )


def _without_a_room(
    clients: Sequence[Client], never: NeverRules, snapshot: HouseSnapshot
) -> Iterator[str]:
    """What `areas: all` leaves out, one of which refuses a whole "turn off all the lights"."""
    movable = [
        entity
        for entity in snapshot.entities.values()
        if entity.domain in _EVERYWHERE
        and entity.ref.platform != GROUP_PLATFORM  # its members stand here themselves
        and never.match(entity) is None
    ]
    for client in clients:
        scopes = [s for s in (client.key_alone, client.witness_scope) if s.all_areas]
        beyond = [
            entity
            for entity in movable
            if any(s.domains is None or entity.domain in s.domains for s in scopes)
            and not covers(client.key_alone, entity, snapshot.areas)
            and not covers(client.witness_scope, entity, snapshot.areas)
        ]
        if beyond:
            yield (
                f"client {client.client_id}: `areas: all` takes in nothing that stands in no room, "
                'and one such thing puts "turn off all the lights", or all of its kind, out of '
                f"scope as a whole; give each a room in Home Assistant: {_told(beyond)}"
            )


def _unworn(clients: Sequence[Client], snapshot: HouseSnapshot) -> Iterator[str]:
    listing = [c.client_id for c in clients if WITNESS_LABEL in c.witness_scope.labels]
    if listing and WITNESS_LABEL not in _worn(snapshot):
        yield (
            f"the label {WITNESS_LABEL}, listed under witness_scope.labels of "
            f"{', '.join(sorted(listing))}, is on nothing in the house: nothing asks for the press "
            "because of it"
        )


def _labelled_areas(
    clients: Sequence[Client], policy: PolicyDocument, snapshot: HouseSnapshot
) -> Iterator[str]:
    """A label that means something to this server, put where it means nothing."""
    telling = {CRITICAL_LABEL, PRIVATE_LABEL, WITNESS_LABEL}
    telling.update(rule.label for rule in policy.never if rule.label is not None)
    telling.update(label for client in clients for label in client.witness_scope.labels)
    for area in snapshot.areas.values():
        for label in area.labels & telling:
            yield (
                f"area {area.area_id}: the label {label} on an area does nothing: put it on the "
                "things in it, or on their devices"
            )


def _empty_rules(policy: PolicyDocument, snapshot: HouseSnapshot) -> Iterator[str]:
    """A `never` entry about a kind that fits nothing: no error, he may forbid what he has not."""
    for rule in policy.never:
        fits = any(rule.matches(entity) for entity in snapshot.entities.values())
        if rule.unique_id is None and not fits:  # a pin of one thing is `policy_problems`'
            yield f"never {rule.rule_id}: fits nothing in the house, so it forbids nothing now"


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
            yield f"{group.entity_id}: {what} on a group {does}; {mend}: {told}"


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
                    f"client {client.client_id}: key_alone.shared {group.entity_id} is a "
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
