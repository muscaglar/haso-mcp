"""A malformed claim is tainted, for the double AND the real SessionTaint.

Whether a session counts as tainted decides the tier of every actuation, and the use cases are
tested on the double: where it is kinder than SessionTaint, those tests prove nothing. Here it
once was (CHANGELOG.md, Fixed). SessionTaint's own tests hold everything else.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from haso_house.domain import ClientId
from haso_house.ports import TaintLedger
from haso_house.taint import SessionTaint
from haso_house.testing import FakeClock, RecordingTaintLedger, RecordingTelemetry, clean_claims

KITCHEN = ClientId("kitchen-node")


@pytest.fixture(params=["double", "real"])
def ledger(request: pytest.FixtureRequest) -> TaintLedger:
    if request.param == "double":
        return RecordingTaintLedger()
    return SessionTaint(FakeClock(), RecordingTelemetry())


def test_a_malformed_claim_counts_as_tainted_even_when_it_names_a_session(
    ledger: TaintLedger,
) -> None:
    malformed = replace(clean_claims("s-1"), well_formed=False)

    assert ledger.peek(KITCHEN, malformed)
    assert ledger.observe(KITCHEN, malformed)
    assert not ledger.observe(KITCHEN, clean_claims("s-1")), "and it taints no session"
