"""Test doubles for every port, the fictional house "Elm Cottage" and builders for domain values.

Shipped inside the package so that a downstream project can test against the same doubles.
"""

from haso_house.testing.builders import (
    VOICE_SCOPES,
    actuation_ref,
    approval_authority,
    approved_action,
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
    DOOR_RELEASE,
    GOODNIGHT_SCRIPT,
    HALLWAY_CEILING,
    HOUSE_NOTICE,
    KITCHEN_BUTTON,
    KITCHEN_COOKING_SCENE,
    KITCHEN_NODE_KEY,
    KITCHEN_NODE_NEXT_KEY,
    KITCHEN_SPEAKER,
    KITCHEN_SPEAKER_DEVICE,
    LAPTOP_KEY,
    LOUNGE_BUTTON,
    LOUNGE_NODE_KEY,
    RESTART_QUESTION,
    RESTART_SCRIPT,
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
    FakeConfirmedWords,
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
from haso_house.testing.location import (
    ELM_LATITUDE,
    ELM_LOCATION,
    ELM_LONGITUDE,
    ELM_PLACE,
    HouseLocationReader,
    elm_core_config,
)
from haso_house.testing.memory_stores import (
    InMemoryAnnouncementQueue,
    InMemoryAuditSink,
    InMemoryKeySource,
    InMemoryOutboxStore,
    InMemorySceneStore,
    RecordingOutboxCue,
)
from haso_house.testing.recording_telemetry import RecordingTelemetry
from haso_house.testing.weather import ELM_WEATHER, WEATHER_HOME, HouseWeather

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
    "call_context", "clean_claims", "client_entry", "clients_document", "make_entity",
    "make_state", "operator_client", "voice_client",
    # Elm Cottage
    "DOOR_RELEASE", "ELM_LATITUDE", "ELM_LOCATION", "ELM_LONGITUDE", "ELM_PLACE",
    "ELM_WEATHER", "GOODNIGHT_SCRIPT", "HALLWAY_CEILING", "HOUSE_NOTICE",
    "KITCHEN_BUTTON", "KITCHEN_COOKING_SCENE", "KITCHEN_NODE_KEY", "KITCHEN_NODE_NEXT_KEY",
    "KITCHEN_SPEAKER", "KITCHEN_SPEAKER_DEVICE", "LAPTOP_KEY", "LOUNGE_BUTTON",
    "LOUNGE_NODE_KEY", "RESTART_QUESTION", "RESTART_SCRIPT", "RETIRED_NODE_KEY", "WEATHER_HOME",
    "WELCOME_SCRIPT", "Elm",
    "HouseLocationReader", "HouseWeather", "elm_clients", "elm_core_config", "elm_cottage",
    "elm_policy", "elm_snapshot", "kitchen_node", "lounge_node",
    # the actuation path
    "FakeChallengeLedger", "FakeConfirmedWords", "RecordingRunner", "ScriptedPlanner",
    "ScriptedPolicy", "ScriptedWitnessSource", "SimpleLookup", "StaticHouseView",
    # client state and admission
    "OpenLimiter", "RecordingCallGuard", "RecordingTaintLedger", "StaticClientDirectory",
    # stores and the announcement queue
    "InMemoryAnnouncementQueue", "InMemoryAuditSink", "InMemoryKeySource",
    "InMemoryOutboxStore", "InMemorySceneStore", "RecordingOutboxCue",
]  # fmt: skip
