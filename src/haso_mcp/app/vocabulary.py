"""The vocabulary's one place in the composition: what policy.yaml says, and the trail it counts.

`house://vocabulary` says the routines and names the audited scenes of the policy in force, and
orders what each caller ran from the audit trail that the server itself writes. Its `run`, which
counts the trail, is one of the background services the lifespan starts and stops.
"""

from __future__ import annotations

from haso_house import usecases
from haso_house.domain import PolicyDocument
from haso_house.ports import AuditSink, Clock


def wire_vocabulary(policy: PolicyDocument, audit: AuditSink, clock: Clock) -> usecases.Vocabulary:
    """Return the vocabulary for `ReadService`: the policy's routines, in order, and its scenes."""
    return usecases.Vocabulary(audit, clock, routines=policy.routines, scenes=policy.audited_scenes)
