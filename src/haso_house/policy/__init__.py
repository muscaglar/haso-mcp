"""The gate: what a client may do, decided server-side on resolved entities.

`document` parses policy.yaml into the domain's `PolicyDocument`; `rules` holds the pure rules
(the entity-count limits that separate the tiers, the clamps, the policy hash a confirmation is
bound to); `engine` places a proposed action in a tier and is the only code able to mint an
`ApprovedAction`; `reach` generates the reviewable list of everything a key can do with no
witness. The NEVER list and the audited scripts and scenes are domain values (`NeverRules`,
`AuditedTargets`) that the composition root builds once and shares with the lowest actuation
layer. All of it is pure: no I/O, and time only from the injected clock.
"""

from haso_house.policy.document import PolicyDocumentError, PolicyDocumentParser, parse_policy
from haso_house.policy.engine import PolicyEngine
from haso_house.policy.reach import KeyAloneReach, ReachError, render_reach

__all__ = [
    "KeyAloneReach",
    "PolicyDocumentError",
    "PolicyDocumentParser",
    "PolicyEngine",
    "ReachError",
    "parse_policy",
    "render_reach",
]
