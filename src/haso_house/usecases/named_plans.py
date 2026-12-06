"""How the fast path reports a sentence that names a routine or an agent scene whole.

Such a sentence is planned without asking Home Assistant, so the report says so. It never says
WHICH routine or scene: a name the owner chose stays out of logs and metrics.
"""

from __future__ import annotations

from haso_house.domain import RecognitionSource
from haso_house.ports import FastPathOutcome, FastPathRetry, LogEvent, MetricName, Telemetry


def report_named_plan(telemetry: Telemetry, outcome: FastPathOutcome) -> None:
    """Log `fast_path.planned` and count the plan, for a sentence that named a routine or scene."""
    telemetry.event(
        LogEvent.FAST_PATH_PLANNED,
        outcome=outcome,
        source=RecognitionSource.NONE,  # Home Assistant was not asked
        intent=None,
        candidates=0,
        kept=0,
        retry=FastPathRetry.NOT_ASKED,
    )
    telemetry.count(MetricName.FAST_PATH, outcome=outcome)
