"""The scripts and scenes the owner has reviewed, and whether a scene is still the one reviewed.

A scene is reviewed once and edited afterwards, in the scene editor of Home Assistant, by whoever
may open it. So its entry in policy.yaml is a review of what KIND of thing it sets: lights, and
the domains its `holds` names. What it sets is read again for every run.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from haso_house.domain.entities import GROUP_PLATFORM, Entity, EntityRef, HouseSnapshot
from haso_house.domain.ids import EntityId
from haso_house.domain.policy import NeverRules, PolicyDocument
from haso_house.domain.services import HouseService

_LISTS_ITS_MEMBERS = "homeassistant"
"""The platform of Home Assistant's own scenes, whose state always lists what they set.

A scene of an integration (a lighting bridge) may list nothing. That one is believed as reviewed:
what it sets is kept by the bridge, where nothing but its own lights is within its reach.
"""


@dataclass(frozen=True, slots=True)
class AuditedTargets:
    """The scripts and scenes the owner has reviewed: the only ones that can ever be turned on.

    The composition root builds ONE object and hands it to both enforcement layers.
    """

    scripts: frozenset[EntityRef]
    scenes: frozenset[EntityRef]
    scenes_hold: Mapping[EntityRef, frozenset[str]] = field(default=MappingProxyType({}))

    @classmethod
    def of(cls, document: PolicyDocument) -> AuditedTargets:
        """Collect the reviewed scripts and scenes of a policy document."""
        scripts = frozenset(routine.script for routine in document.routines)
        return cls(scripts, document.audited_scenes, document.scenes_hold)

    def permits(self, service: HouseService, entity: Entity) -> bool:
        """Whether `service` may run on `entity`. Only scripts and scenes are restricted here."""
        if service is HouseService.SCRIPT_TURN_ON:
            return entity.ref in self.scripts
        if service is HouseService.SCENE_TURN_ON:
            return entity.ref in self.scenes
        return True

    def unreviewed(
        self, scene: Entity, snapshot: HouseSnapshot, never: NeverRules
    ) -> tuple[str, ...] | None:
        """What `scene` sets NOW that its review does not cover: `()` when that is nothing.

        A member of another domain than the reviewed ones, one on the NEVER list or one that could
        not be read (it may be on that list), a group's members included, and a light that shows a
        group of switches with such a one in it. None when a scene that must list its members
        lists none.
        """
        members = snapshot.members_of(scene.entity_id)
        if members is None:
            return None if scene.ref.platform == _LISTS_ITS_MEMBERS else ()
        reviewed = self.scenes_hold.get(scene.ref, frozenset({HouseService.LIGHT_TURN_ON.domain}))
        queue, seen, beyond = list(members), set[str](), set[str]()
        while queue:
            member = queue.pop()
            if member in seen:
                continue
            seen.add(member)
            entity = snapshot.entities.get(EntityId(member))
            pinned = entity is not None and (
                never.match(entity) is not None or _moves_a_never_switch(entity, snapshot, never)
            )
            unknown = member in snapshot.unreadable
            if pinned or unknown or member.partition(".")[0] not in reviewed:
                beyond.add(member)
            elif entity is not None and entity.ref.platform == GROUP_PLATFORM:
                queue.extend(snapshot.members_of(entity.entity_id) or ())
        return tuple(sorted(beyond))


def _moves_a_never_switch(light: Entity, snapshot: HouseSnapshot, never: NeverRules) -> bool:
    """Whether `light` SHOWS a group of switches with one in it that nobody may move.

    Home Assistant passes a call on to each of them, and the policy engine refuses the light when
    it is asked for by itself (`verdict_behind`). A rule for a whole kind ("never a switch") is not
    about them, as in `NeverRule.matches`.
    """
    pointed = [rule for rule in never.rules if rule.singles_out]
    queue, seen = [] if light.shows is None else [light.shows], set[EntityId]()
    while queue:
        switch = queue.pop()
        if switch.entity_id in seen:
            continue
        seen.add(switch.entity_id)
        if any(rule.matches(switch) for rule in pointed):
            return True
        if switch.ref.platform == GROUP_PLATFORM:
            listed = snapshot.members_of(switch.entity_id) or ()
            if not snapshot.unreadable.isdisjoint(listed):
                return True
            members = (snapshot.entities.get(EntityId(member)) for member in listed)
            queue += [member for member in members if member is not None]
    return False
