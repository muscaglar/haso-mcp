"""The gate: decides server-side, on resolved entities, what a client may do.

Parses policy.yaml, places a proposed action in a tier, mints approvals and lists what a key can
do with no witness. Pure: no I/O, and time only from the injected clock.
"""

from haso_house.policy.document import PolicyDocumentParser, parse_policy
from haso_house.policy.engine import PolicyEngine
from haso_house.policy.problems import PolicyDocumentError
from haso_house.policy.reach import (
    ANY_COLOR,
    KeyAloneReach,
    ReachError,
    own_rules,
    render_reach,
    request_caps,
)
from haso_house.policy.rules import group_leaves, group_verdict, switched_behind, verdict_behind

__all__ = [
    "ANY_COLOR",
    "KeyAloneReach",
    "PolicyDocumentError",
    "PolicyDocumentParser",
    "PolicyEngine",
    "ReachError",
    "group_leaves",
    "group_verdict",
    "own_rules",
    "parse_policy",
    "render_reach",
    "request_caps",
    "switched_behind",
    "verdict_behind",
]
