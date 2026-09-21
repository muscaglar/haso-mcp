"""`policy.loaded`: the one log line of this package, and what it may and may not carry."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
import yaml

from haso_house.policy.document import PolicyDocumentError, PolicyDocumentParser
from haso_house.ports.telemetry_events import LogEvent, LogLevel
from haso_house.testing.elm_cottage import elm_policy
from haso_house.testing.recording_telemetry import RecordingTelemetry

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "elm_policy.yaml"


def elm_policy_file() -> dict[str, object]:
    return cast("dict[str, object]", yaml.safe_load(FIXTURE.read_text(encoding="utf-8")))


def test_a_parsed_document_is_returned_and_reported_once_with_counts_only() -> None:
    telemetry = RecordingTelemetry()

    document = PolicyDocumentParser(telemetry).parse(elm_policy_file())

    assert document == elm_policy()
    (loaded,) = telemetry.events
    assert (loaded.event, loaded.level) == (LogEvent.POLICY_LOADED, LogLevel.INFO)
    assert loaded.fields == {"serial": 7, "never_rules": 1, "clamps": 2, "routines": 2}
    assert telemetry.spans == []
    assert telemetry.metrics == []


def test_the_counts_are_the_documents_own_additions_not_the_built_in_never_list() -> None:
    telemetry = RecordingTelemetry()

    PolicyDocumentParser(telemetry).parse({"serial": 1})

    (loaded,) = telemetry.events_named(LogEvent.POLICY_LOADED)
    assert loaded.fields == {"serial": 1, "never_rules": 0, "clamps": 0, "routines": 0}


def test_a_refused_document_is_raised_to_the_caller_and_nothing_is_logged_here() -> None:
    telemetry = RecordingTelemetry()

    with pytest.raises(PolicyDocumentError, match=r"^challenge_ttl_s: "):
        PolicyDocumentParser(telemetry).parse({"serial": 1, "challenge_ttl_s": 600})

    assert telemetry.events == []
