"""Blast radius: how many entities one call touches decides how much evidence it needs.

The more a single call changes, the more harm a stolen key or a manipulated model could do with
it. So the COUNT of resolved entities alone places a request in a tier, before anything else about
it is known: a handful runs on the key, a roomful needs a witness, and more than that is refused
outright. The limits are the domain's (`haso_house.domain.tiers`); this module only applies them.
Other rules can raise the tier this gives (a cover, another area, a label). Nothing lowers it.
"""

from __future__ import annotations

from haso_house.domain.tiers import KEY_ALONE_MAX_ENTITIES, WITNESS_MAX_ENTITIES, Tier


def tier_for_count(count: int) -> Tier | None:
    """Return the lowest tier a call touching `count` resolved entities can be placed in.

    The count must be of EVERY entity the selector resolved to. The resolver never truncates, and
    neither may a caller of this function: trimming a list to fit a limit would turn "refused"
    into "did something else than asked".

    Returns:
        KEY_ALONE for 1 to 6 entities, WITNESS for 7 to 12, and None when no tier exists: nothing
        to act on, or more than 12, which is refused as `too_many_targets`.
    """
    if count < 1 or count > WITNESS_MAX_ENTITIES:
        return None
    return Tier.KEY_ALONE if count <= KEY_ALONE_MAX_ENTITIES else Tier.WITNESS
