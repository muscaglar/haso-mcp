"""The three policy tiers and the hard limits that separate them."""

from __future__ import annotations

from enum import StrEnum

KEY_ALONE_MAX_ENTITIES = 6
"""Most entities one call may touch on the strength of the key alone."""

WITNESS_MAX_ENTITIES = 12
"""Most entities one call may touch at all. A larger target set is refused, never truncated."""


class Tier(StrEnum):
    """How much evidence an action needs, decided server-side on resolved entity ids.

    Tiers are ordered KEY_ALONE < WITNESS < NEVER. Anything a client says about itself can only
    move a request up this order, never down.
    """

    KEY_ALONE = "key_alone"
    """The client's key is enough: its own area, reversible domains, bounded harm."""

    WITNESS = "witness"
    """Needs evidence the server observes itself through Home Assistant."""

    NEVER = "never"
    """Refused for every client, operators included."""

    @property
    def rank(self) -> int:
        """Position in the order KEY_ALONE < WITNESS < NEVER."""
        return _RANK[self]


_RANK = {Tier.KEY_ALONE: 0, Tier.WITNESS: 1, Tier.NEVER: 2}


def strictest(first: Tier, *others: Tier) -> Tier:
    """Return the highest of the given tiers; the tier of a set of entities is its strictest."""
    return max((first, *others), key=lambda tier: tier.rank)
