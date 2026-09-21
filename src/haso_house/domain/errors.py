"""Errors the domain itself can raise.

Errors that belong to a port (the house being unreachable, a challenge being unknown) are defined
next to that port in `haso_house.ports`. Everything this project raises on purpose derives from
`HasoError`, so a caller can tell a deliberate refusal from a bug.
"""

from __future__ import annotations


class HasoError(Exception):
    """Base class of every error this project raises on purpose."""


class InvalidValueError(HasoError, ValueError):
    """A domain value was constructed from data that breaks its invariants.

    Raised by `__post_init__` checks and by parsers. It always means the caller passed bad data;
    adapters translate it into a `refused` envelope with reason `invalid_arguments`.
    """


class ForgedApprovalError(HasoError):
    """Something other than a policy engine tried to create or alter an `ApprovedAction`."""


class SealAlreadyClaimedError(HasoError):
    """The minting right of an `ApprovalSeal` was claimed a second time.

    The composition root claims it exactly once and hands it to the policy engine. A second claim
    means some other component is trying to approve actions.
    """


class EnvelopeFormatError(HasoError, ValueError):
    """A wire object is not a valid `ToolEnvelope` for a contract version this build understands."""
