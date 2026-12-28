"""What `Client.routines` takes out of the house for one client: the scripts it does not run.

A routine that is not on a client's list is one nobody declared, and so its script is one the
house does not have: whatever looks a thing up for a client looks in `house_known_to` it. Refused
only once it was found, it would tell by what it stands in the way of: a second script it takes
down with it, or a lamp of nearly the same name.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from types import MappingProxyType

from haso_house.domain.clients import Client
from haso_house.domain.entities import EntityRef, HouseSnapshot
from haso_house.domain.routine_names import Routine
from haso_house.domain.speech import SCRIPT_DOMAIN


def withheld_scripts(client: Client, routines: Iterable[Routine]) -> frozenset[EntityRef]:
    """The scripts no routine of `client` runs, of those `routines` (policy.yaml's) run."""
    if client.routines is None:
        return frozenset()
    declared = tuple(routines)
    runs = {each.script for each in declared if client.may_run(each.routine_id)}
    scripts = {each.script for each in declared if each.script.domain == SCRIPT_DOMAIN}
    return frozenset(scripts - runs)


def house_known_to(
    client: Client, snapshot: HouseSnapshot, routines: Iterable[Routine]
) -> HouseSnapshot:
    """`snapshot` without `withheld_scripts`; `snapshot` itself for a client with no list."""
    withheld = withheld_scripts(client, routines)
    if not withheld:
        return snapshot
    known = {key: each for key, each in snapshot.entities.items() if each.ref not in withheld}
    return replace(snapshot, entities=MappingProxyType(known))
