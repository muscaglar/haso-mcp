"""What `haso-mcp lint` checks: that everything the owner's files name exists in the house.

`HouseLint` holds one snapshot of the house and answers each check. `LintReport` gathers them
into the lines the command prints. A finding never quotes a key, a hash or a token.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import astuple, dataclass

from haso_house.domain import (
    CRITICAL_LABEL,
    GROUP_PLATFORM,
    Client,
    Entity,
    EntityRef,
    HouseSnapshot,
    PolicyDocument,
)
from haso_house.household import resolve_calendars
from haso_house.ports import HouseView
from haso_mcp.app.household import Household
from haso_mcp.config import Settings

SHARED_NOTES = (
    "warning: notes.directory of household.yaml can be written by its group or by others, and "
    "whoever writes there puts text in front of the language model: `chmod go-w` it unless "
    "that is meant"
)
"""What `lint` says where the server logs `household.notes.shared_directory`."""

_SHOWN_AS = "switch_as_x"
"""Home Assistant's platform behind a switch's "Show as light" (cover, fan, ...)."""


def counted(count: int, noun: str, plural: str | None = None) -> str:
    """`count` and the noun, plural when it is not one: "1 client", "3 references"."""
    return f"{count} {noun if count == 1 else plural or noun + 's'}"


class HouseLint:
    """The checks of one snapshot of the house. Each yields None for a reference that resolves."""

    def __init__(self, snapshot: HouseSnapshot) -> None:
        """Check against `snapshot`, the first complete load of the house."""
        self._snapshot = snapshot

    def client_problems(self, clients: Sequence[Client]) -> Iterator[str | None]:
        """One answer per entity and area that clients.yaml names."""
        for client in clients:
            entry = f"client {client.client_id}:"
            references = [
                ("witness", client.witness_pin),
                ("anchor", client.anchor),
                *(
                    ("key_alone.shared", ref)
                    for ref in sorted(client.key_alone.shared, key=astuple)
                ),
                *(("announce_from", source.entity) for source in client.announce_from),
            ]
            for field, ref in references:
                if ref is not None:
                    yield self._resolved(f"{entry} {field}", ref)
            areas = [
                ("area", client.area),
                *(("key_alone.areas", area) for area in sorted(client.key_alone.areas)),
                *(("witness_scope.areas", area) for area in sorted(client.witness_scope.areas)),
            ]
            for field, area in areas:
                if area is not None:
                    missing = f"{entry} {field} {area} is not an area of the house"
                    yield None if area in self._snapshot.areas else missing

    def policy_problems(self, policy: PolicyDocument) -> Iterator[str | None]:
        """One answer per entity that policy.yaml names, under its rule's id."""
        references = [
            *((f"routine {r.routine_id}: script", r.script) for r in policy.routines),
            *(("audited_scenes:", scene) for scene in sorted(policy.audited_scenes, key=astuple)),
            *((f"clamp {clamp.clamp_id}: entity", clamp.entity) for clamp in policy.clamps),
            ("weather: entity", None if policy.weather is None else policy.weather.entity),
        ]
        for field, ref in references:
            if ref is not None:
                yield self._resolved(field, ref)
        for clamp in policy.clamps:  # only its members are ever set to a number
            if clamp.entity is not None and clamp.entity.platform == GROUP_PLATFORM:
                yield (
                    f"clamp {clamp.clamp_id}: entity {_written(clamp.entity)} is a group, so it "
                    "bounds nothing: pin it to each member"
                )
        entities = self._snapshot.entities.values()
        for rule in policy.never:
            if rule.unique_id is not None:
                pins = any(rule.matches(entity) for entity in entities)
                nothing = (
                    f"never {rule.rule_id}: pins no entity of the house, so it protects nothing"
                )
                yield None if pins else nothing

    def household_problems(
        self, household: Household | None, house: HouseView
    ) -> Iterator[str | None]:
        """One answer per calendar, to-do list and speech script that household.yaml names."""
        config = None if household is None else household.config
        if config is not None and config.calendar is not None:
            listed = config.calendar.calendars
            _, missing = resolve_calendars(listed, house)
            for ref in listed:
                yield _unresolved("calendar", ref) if ref in missing else None
        if config is not None and config.todo is not None:
            for todo in config.todo.lists:
                yield self._resolved(f"todo list {todo.name}:", todo.entity)
        if config is not None and config.speech is not None:
            yield self._resolved("speech script:", config.speech.script)

    def unclassified_covers(self) -> list[str]:
        """Covers with no device class, which the NEVER list treats as a door or a gate."""
        return sorted(
            f"warning: {entity.entity_id}: a cover with no device class is treated as NEVER "
            "until you give it one (in Home Assistant: Show as blind, shade, curtain, ...)"
            for entity in self._snapshot.entities.values()
            if entity.domain == "cover" and entity.device_class is None
        )

    def ignored_anchors(self, clients: Sequence[Client]) -> list[str]:
        """Anchors that resolve, but that the fast path ignores all the same.

        The planner's rule: an anchor must stand in the client's own `area` and belong to a device.
        """
        warnings: list[str] = []
        for client in clients:
            anchor = None if client.anchor is None else self._snapshot.by_ref(client.anchor)
            if anchor is None:  # none, or one that does not resolve: `client_problems` says so
                continue
            if client.area is None:
                why = "the client has no `area`"
            elif anchor.area_id != client.area:
                why = f"it stands in {anchor.area_id or 'no area'}, not in {client.area}"
            elif anchor.device_id is None:
                why = "it has no device"
            else:
                continue
            warnings.append(
                f"warning: client {client.client_id}: anchor {anchor.entity_id} is ignored: "
                f"{why}; a sentence that names no area will miss on the fast path"
            )
        return sorted(warnings)

    def groups(self, clients: Sequence[Client]) -> list[str]:
        """Pins and labels on a Home Assistant GROUP that do less than they seem to.

        A group is judged as its members: one `shared` names gives no reach, and one labelled
        `critical_power` leaves each member to a request that names it, or its room.
        """
        shared = (
            f"warning: client {client.client_id}: key_alone.shared {_written(ref)} is a group, so "
            "it gives no reach: pin each member"
            for client in clients
            for ref in client.key_alone.shared
            if ref.platform == GROUP_PLATFORM
        )
        critical = (
            f"warning: {group.entity_id}: critical_power on a group refuses only a request that "
            f"goes through the group; label its members, or their devices, too: {open_members}"
            for group in self._snapshot.entities.values()
            if group.ref.platform == GROUP_PLATFORM and CRITICAL_LABEL in group.labels
            if (open_members := self._members_without(group))
        )
        return sorted((*shared, *critical))

    def unprotected_twins(self) -> list[str]:
        """Switches shown as a light (or a cover, a fan) beside a switch labelled `critical_power`.

        Home Assistant makes the second entity on the switch's own device and gives it no label, so
        the label on the switch, which voice cannot move anyway, leaves open the one it can.
        """
        labelled = {
            entity.device_id: entity.entity_id
            for entity in self._snapshot.entities.values()
            if entity.domain == "switch" and CRITICAL_LABEL in entity.labels and entity.device_id
        }
        return sorted(
            f"warning: {twin.entity_id}: a switch shown as a {twin.domain}, on the device of "
            f"{labelled[twin.device_id]}, which is labelled critical_power while this is not: "
            "label the device, or this too if it is the same switch"
            for twin in self._snapshot.entities.values()
            if twin.ref.platform == _SHOWN_AS and twin.device_id in labelled
            if CRITICAL_LABEL not in twin.labels
        )

    def _members_without(self, group: Entity) -> str:
        """The members of `group` that `critical_power` does not protect; empty when it does all."""
        state = self._snapshot.state(group.entity_id)
        listed = None if state is None else state.attributes.get("entity_id")
        if not isinstance(listed, Sequence) or isinstance(listed, str) or not listed:
            return "it lists none now"
        labelled = {
            e for e, each in self._snapshot.entities.items() if CRITICAL_LABEL in each.labels
        }
        return ", ".join(str(member) for member in listed if member not in labelled)

    def _resolved(self, field: str, ref: EntityRef) -> str | None:
        return None if self._snapshot.by_ref(ref) is not None else _unresolved(field, ref)


@dataclass(frozen=True, slots=True)
class LintReport:
    """Everything `lint` found: errors fail the command, warnings do not."""

    errors: tuple[str, ...]
    warnings: tuple[str, ...]
    summary: str

    @classmethod
    def of(
        cls,
        settings: Settings,
        clients: Sequence[Client],
        policy: PolicyDocument,
        household: Household | None,
        house: HouseView,
        snapshot: HouseSnapshot,
    ) -> LintReport:
        """Check every file the server reads against `snapshot`."""
        lint = HouseLint(snapshot)
        checks = [
            *_located(settings.clients_file, lint.client_problems(clients)),
            *_located(settings.policy_file, lint.policy_problems(policy)),
            *_located(settings.household_file, lint.household_problems(household, house)),
        ]
        errors = tuple(problem for problem in checks if problem)
        covers = lint.unclassified_covers()
        wide = sorted(
            f"warning: client {client.client_id}: key_alone says `areas: all` with no `domains`, "
            "the widest reach a key alone can have; `haso-mcp reach` lists it"
            for client in clients
            if client.key_alone.all_areas and client.key_alone.domains is None
        )
        wide += [*lint.groups(clients), *lint.unprotected_twins()]
        notes = [SHARED_NOTES] if household is not None and household.notes_shared else []
        summary = (
            f"{counted(len(errors), 'problem') if errors else 'no problems'} found: "
            f"{counted(len(clients), 'client')}, {counted(len(checks), 'reference')} checked, "
            f"{counted(len(covers), 'cover')} without a device class"
        )
        warnings = (*covers, *wide, *lint.ignored_anchors(clients), *notes)
        return cls(errors, warnings, summary)

    def lines(self) -> list[str]:
        """What the command prints, errors first, the summary last."""
        return [*self.errors, *self.warnings, self.summary]


def _located(where: object, checks: Iterable[str | None]) -> Iterator[str | None]:
    """Each problem prefixed with the file it is in."""
    return (problem and f"{where}: {problem}" for problem in checks)


def _unresolved(field: str, ref: EntityRef) -> str:
    return f"{field} {_written(ref)} does not resolve to exactly one entity"


def _written(ref: EntityRef) -> str:
    return f"{ref.domain}/{ref.platform}/{ref.unique_id}"
