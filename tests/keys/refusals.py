"""What the parser says when it refuses a document, for the tests that judge its wording."""

from __future__ import annotations

import pytest

from haso_house.domain.errors import InvalidValueError
from haso_house.keys import parse_clients
from haso_house.ports.stores import KeySourceError


def refusal_of(raw: object) -> str:
    """Parse something that must be refused and return what the refusal says, in both forms."""
    with pytest.raises(KeySourceError) as refusal:
        parse_clients(raw)  # type: ignore[arg-type]  # a file can hold anything at all
    assert refusal.value.__cause__ is None
    assert isinstance(refusal.value.__context__, InvalidValueError | None)  # never the validator's
    return f"{refusal.value} {refusal.value!r}"
