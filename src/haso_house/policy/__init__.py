"""The gate: what a client may do, decided server-side on resolved entities.

`document` parses policy.yaml into the domain's `PolicyDocument`; `blast_radius` applies the
entity-count limits that separate the tiers; `transforms` clamps values; `hashing` computes the
policy hash a confirmation is bound to; `engine` places a proposed action in a tier and is the
only code able to mint an `ApprovedAction`; `reach` generates the reviewable list of everything a
key can do with no witness. The NEVER list and the audited scripts and scenes are domain values
(`NeverRules`, `AuditedTargets`) that the composition root builds once and shares with the lowest
actuation layer. All of it is pure: no I/O, and time only from the injected clock.
"""
