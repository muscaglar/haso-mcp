"""Test doubles and builders that every package's tests share. Never imported by production code.

One double for EVERY port, grouped by the area they fake, plus the fictional house "Elm Cottage"
and builders for domain values (docs/ARCHITECTURE.md section 13 has the table). They ship inside
the package so that a downstream project can test against them; import-linter keeps them out of
production code. Tests import from THIS package, never from its modules.
"""

from haso_house.testing.builders import (
    VOICE_SCOPES,
    actuation_ref,
    approval_authority,
    approved_action,
    automation_client,
    call_context,
    clean_claims,
    client_entry,
    clients_document,
    make_entity,
    make_state,
    operator_client,
    voice_client,
)
from haso_house.testing.elm import (
    AUTOMATIONS_KEY,
    DOOR_RELEASE,
    GOODNIGHT_SCRIPT,
    HALLWAY_CEILING,
    KITCHEN_BUTTON,
    KITCHEN_COOKING_SCENE,
    KITCHEN_NODE_KEY,
    KITCHEN_NODE_NEXT_KEY,
    KITCHEN_SPEAKER,
    KITCHEN_SPEAKER_DEVICE,
    LAPTOP_KEY,
    LOUNGE_BUTTON,
    LOUNGE_NODE_KEY,
    RETIRED_NODE_KEY,
    WELCOME_SCRIPT,
    Elm,
    elm_clients,
    elm_cottage,
    elm_policy,
    elm_snapshot,
    kitchen_node,
    lounge_node,
)
from haso_house.testing.fake_actuation_path import (
    FakeChallengeLedger,
    RecordingRunner,
    ScriptedPlanner,
    ScriptedPolicy,
    ScriptedWitnessSource,
    SimpleLookup,
    StaticHouseView,
)
from haso_house.testing.fake_admission import (
    OpenLimiter,
    RecordingCallGuard,
    RecordingTaintLedger,
    StaticClientDirectory,
)
from haso_house.testing.fake_clock import ELM_EPOCH, FakeClock, SequentialIdSource
from haso_house.testing.fake_ha_link import FakeHaLink, UncheckedHa
from haso_house.testing.fake_house import FakeHouse
from haso_house.testing.memory_stores import (
    InMemoryAnnouncementQueue,
    InMemoryAuditSink,
    InMemoryKeySource,
    InMemoryOutboxStore,
    RecordingOutboxCue,
)
from haso_house.testing.recording_telemetry import RecordingTelemetry

__all__ = [
    # clock and ids
    "ELM_EPOCH", "FakeClock", "SequentialIdSource",
    # telemetry
    "RecordingTelemetry",
    # the in-memory house
    "FakeHouse",
    # the link to it, and unchecked role ports
    "FakeHaLink", "UncheckedHa",
    # builders for domain values
    "VOICE_SCOPES", "actuation_ref", "approval_authority", "approved_action",
    "automation_client", "call_context", "clean_claims", "client_entry", "clients_document",
    "make_entity", "make_state", "operator_client", "voice_client",
    # Elm Cottage
    "AUTOMATIONS_KEY", "DOOR_RELEASE", "GOODNIGHT_SCRIPT", "HALLWAY_CEILING", "KITCHEN_BUTTON",
    "KITCHEN_COOKING_SCENE", "KITCHEN_NODE_KEY", "KITCHEN_NODE_NEXT_KEY", "KITCHEN_SPEAKER",
    "KITCHEN_SPEAKER_DEVICE", "LAPTOP_KEY", "LOUNGE_BUTTON", "LOUNGE_NODE_KEY",
    "RETIRED_NODE_KEY", "WELCOME_SCRIPT", "Elm", "elm_clients", "elm_cottage", "elm_policy",
    "elm_snapshot", "kitchen_node", "lounge_node",
    # the actuation path
    "FakeChallengeLedger", "RecordingRunner", "ScriptedPlanner", "ScriptedPolicy",
    "ScriptedWitnessSource", "SimpleLookup", "StaticHouseView",
    # client state and admission
    "OpenLimiter", "RecordingCallGuard", "RecordingTaintLedger", "StaticClientDirectory",
    # stores and the announcement queue
    "InMemoryAnnouncementQueue", "InMemoryAuditSink", "InMemoryKeySource",
    "InMemoryOutboxStore", "RecordingOutboxCue",
]  # fmt: skip
