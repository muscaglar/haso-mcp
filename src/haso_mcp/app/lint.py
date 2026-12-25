"""What `haso-mcp lint` checks: that everything the owner's files name exists in the house.

`HouseLint` holds one snapshot of the house and answers each check. `LintReport` gathers them
into the lines the command prints. A finding never quotes a key, a hash or a token.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import astuple, dataclass

from haso_house.domain import (
    GROUP_PLATFORM,
    WITNESS_LABEL,
    AuditedTargets,
    Client,
    ClientConfirm,
    EntityRef,
    HouseSnapshot,
    NeverRules,
    PolicyDocument,
    Routine,
    Scope,
)
from haso_house.household import resolve_calendars
from haso_house.policy import own_rules
from haso_house.ports import HouseView
from haso_mcp.app.household import Household
from haso_mcp.app.lint_reach import label_problems, phone_problems, reach_warnings
from haso_mcp.config import Settings

SHARED_NOTES = (
    "warning: notes.directory of household.yaml can be written by its group or by others, and "
    "whoever writes there puts text in front of the language model: `chmod go-w` it unless "
    "that is meant"
)
"""What `lint` says where the server logs `household.notes.shared_directory`."""

UNSAID_MEDIA = (
    "warning: soft_confirm.when_media_playing is on (it is, unless policy.yaml says false) and "
    "counts only for a client that sends `media_playing`: the voice node does not send it yet, so "
    "there nobody is asked because something plays in the room"
)
"""An owner who reads the setting expects the question that a television should meet."""


def counted(count: int, noun: str, plural: str | None = None) -> str:
    """`count` and the noun, plural when it is not one: "1 client", "3 references"."""
    return f"{count} {noun if count == 1 else plural or noun + 's'}"


class HouseLint:
    """The checks of one snapshot of the house. Each yields None for a reference that resolves."""

    def __init__(self, snapshot: HouseSnapshot) -> None:
        """Check against `snapshot`, the first complete load of the house."""
        self._snapshot = snapshot

    def client_problems(
        self, clients: Sequence[Client], policy: PolicyDocument
    ) -> Iterator[str | None]:
        """One answer per entity, area and routine that clients.yaml names."""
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
            for routine in sorted(client.routines or ()):
                unknown = f"{entry} routines {routine} is not a routine of policy.yaml"
                yield None if policy.routine(routine) is not None else unknown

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
        yield from self._changed_scenes(policy)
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

    def _changed_scenes(self, policy: PolicyDocument) -> Iterator[str]:
        """The audited scenes that set more than they were reviewed for: the server refuses them."""
        audited, never = AuditedTargets.of(policy), NeverRules.with_additions(policy.never)
        for ref in sorted(policy.audited_scenes, key=astuple):
            scene = self._snapshot.by_ref(ref)
            beyond = () if scene is None else audited.unreviewed(scene, self._snapshot, never)
            if scene is not None and beyond is None:
                yield f"audited_scenes: {scene.entity_id} does not list what it sets"
            elif scene is not None and beyond:
                yield (
                    f"audited_scenes: {scene.entity_id} sets {', '.join(beyond)}, which its entry "
                    "does not cover: take that out of the scene, or name the domain under `holds` "
                    "(nothing on the NEVER list can be named)"
                )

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

    def narrowing(self, clients: Sequence[Client], policy: PolicyDocument) -> list[str]:
        """What a client's own `confirm` or `routines` says and cannot do."""
        found: list[str] = []
        for client in clients:
            entry = f"warning: client {client.client_id}:"
            acts = Scope.HOUSE_ACT in client.scopes
            runs = [r for r in policy.routines if acts and client.may_run(r.routine_id)]
            if client.confirm is ClientConfirm.ALWAYS:
                if not acts and Scope.HOUSEHOLD_WRITE not in client.scopes:
                    found.append(
                        f"{entry} confirm asks nothing: the client holds neither house:act nor "
                        "household:write"
                    )
            elif client.confirm is ClientConfirm.ROUTINES and not runs:
                why = "it has no routine to run" if acts else "the client holds no house:act"
                found.append(f"{entry} confirm: routines asks nothing: {why}")
            if client.routines is None or client.witness_pin is not None:
                continue
            found.extend(
                f"{entry} routines {routine.routine_id} needs the confirm button, and the client "
                "has no witness: it can never run it"
                for routine in runs
                if self._needs_a_press(routine)
            )
        return sorted(found)

    def _needs_a_press(self, routine: Routine) -> bool:
        script = self._snapshot.by_ref(routine.script)
        return not routine.key_alone or (script is not None and WITNESS_LABEL in script.labels)

    def _resolved(self, field: str, ref: EntityRef) -> str | None:
        return None if self._snapshot.by_ref(ref) is not None else _unresolved(field, ref)


@dataclass(frozen=True, slots=True)
class LintReport:
    """Everything `lint` found: errors fail the command, warnings do not.

    `own_rules` is no finding: what the `confirm` and `routines` of each client that has one say.
    """

    errors: tuple[str, ...]
    warnings: tuple[str, ...]
    own_rules: tuple[str, ...]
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
        phones: frozenset[str] | None = None,
    ) -> LintReport:
        """Check every file the server reads against `snapshot`.

        `phones` are the actions Home Assistant has under `notify`; None when nobody asked it, and
        then the phones of household.yaml are not checked.
        """
        lint = HouseLint(snapshot)
        checks = [
            *_located(settings.clients_file, lint.client_problems(clients, policy)),
            *_located(settings.policy_file, lint.policy_problems(policy)),
            *_located(settings.household_file, lint.household_problems(household, house)),
            *_located(settings.clients_file, label_problems(clients, snapshot)),
            *_located(settings.household_file, phone_problems(household, phones)),
        ]
        errors = tuple(problem for problem in checks if problem)
        covers = lint.unclassified_covers()
        wide = sorted(
            f"warning: client {client.client_id}: key_alone says `areas: all` with no `domains`, "
            "the widest reach a key alone can have; `haso-mcp reach` lists it"
            for client in clients
            if client.key_alone.all_areas and client.key_alone.domains is None
        )
        wide += reach_warnings(clients, policy, snapshot)
        notes = [SHARED_NOTES] if household is not None and household.notes_shared else []
        media = [UNSAID_MEDIA] if policy.soft_confirm.when_media_playing else []
        summary = (
            f"{counted(len(errors), 'problem') if errors else 'no problems'} found: "
            f"{counted(len(clients), 'client')}, {counted(len(checks), 'reference')} checked, "
            f"{counted(len(covers), 'cover')} without a device class"
        )
        narrowing = lint.narrowing(clients, policy)
        warnings = (*covers, *wide, *lint.ignored_anchors(clients), *narrowing, *notes, *media)
        own = sorted(
            f"client {client.client_id}: {rules}"
            for client in clients
            if (rules := own_rules(client))
        )
        return cls(errors, warnings, tuple(own), summary)

    def lines(self) -> list[str]:
        """What the command prints, errors first, the summary last."""
        return [*self.errors, *self.warnings, *self.own_rules, self.summary]


def _located(where: object, checks: Iterable[str | None]) -> Iterator[str | None]:
    """Each problem prefixed with the file it is in."""
    return (problem and f"{where}: {problem}" for problem in checks)


def _unresolved(field: str, ref: EntityRef) -> str:
    return f"{field} {_written(ref)} does not resolve to exactly one entity"


def _written(ref: EntityRef) -> str:
    return f"{ref.domain}/{ref.platform}/{ref.unique_id}"
