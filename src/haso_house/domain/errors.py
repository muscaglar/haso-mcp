"""Errors the domain itself raises; a port's errors live next to that port in `haso_house.ports`."""

from __future__ import annotations


class HasoError(Exception):
    """Base class of every error this project raises on purpose."""


class InvalidValueError(HasoError, ValueError):
    """A domain value was built from data that breaks its invariants.

    Adapters translate it into a `refused` envelope with reason `invalid_arguments`.
    """


class ForgedApprovalError(HasoError):
    """Something other than a policy engine tried to create or alter an `ApprovedAction`."""


class SealAlreadyClaimedError(HasoError):
    """The minting right of an `ApprovalSeal` was claimed a second time."""


class EnvelopeFormatError(HasoError, ValueError):
    """A wire object is not a valid `ToolEnvelope` for a contract version this build understands."""
