"""Ports stay small, documented and honest about their errors."""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from typing import Any, cast

import haso_house.ports
from haso_house.domain.errors import HasoError
from haso_house.domain.ids import EntityId
from haso_house.domain.reasons import ReasonCode
from haso_house.ports.actuation_path import HouseNotSyncedError
from haso_house.ports.application import ResourceRefusedError
from haso_house.ports.challenges import (
    ChallengeError,
    ChallengeExpiredError,
    ChallengeMismatchError,
    ChallengeRoundsExceededError,
    ChallengeUnknownError,
)
from haso_house.ports.ha_link import HaRequestFailedError, HouseError, HouseUnavailableError
from haso_house.ports.ha_roles import ActuationBlockedError, NeverTierError, UnauditedTargetError

MAX_MEMBERS = 6


def _protocols() -> dict[str, type[Any]]:
    found: dict[str, type[Any]] = {}
    for module_info in pkgutil.iter_modules(haso_house.ports.__path__):
        module = importlib.import_module(f"haso_house.ports.{module_info.name}")
        for name, member in inspect.getmembers(module, inspect.isclass):
            is_protocol = bool(getattr(member, "_is_protocol", False))
            if is_protocol and member.__module__ == module.__name__:
                found[name] = cast("type[Any]", member)
    return found


def _members(protocol: type[Any]) -> list[str]:
    return [name for name in vars(protocol) if not name.startswith("_")]


def test_the_expected_ports_exist() -> None:
    assert set(_protocols()) == {
        "Clock", "IdSource", "Telemetry", "Span",
        "HaLink", "ServiceCaller", "SentenceRecogniser", "RecorderReader", "DiagnosticsReader",
        "WitnessFeed", "WitnessSource",
        "AuditSink", "OutboxStore", "KeySource", "OutboxCue",
        "HouseView", "TargetLookup", "PolicyDecider", "PolicyExplainer", "ActionRunner",
        "UtterancePlanner",
        "ChallengeLedger", "EvidenceInbox", "TaintLedger", "RateLimiter", "ClientDirectory",
        "AnnouncementQueue",
        "CallGuard",
        "ControlUseCase", "FastPathUseCase", "ReadUseCase", "NodeUseCase", "AnnounceUseCase",
        "OperatorUseCase", "ExplainUseCase",
    }  # fmt: skip


def test_no_port_has_more_than_six_members() -> None:
    too_big = {
        name: _members(p) for name, p in _protocols().items() if len(_members(p)) > MAX_MEMBERS
    }

    assert not too_big, f"split these ports: {too_big}"


def test_every_port_and_every_member_says_what_it_is_for() -> None:
    undocumented: list[str] = []
    for name, protocol in _protocols().items():
        if not inspect.getdoc(protocol):
            undocumented.append(name)
        for member in _members(protocol):
            if not inspect.getdoc(getattr(protocol, member)):
                undocumented.append(f"{name}.{member}")

    assert not undocumented


def test_port_errors_are_project_errors_with_the_documented_hierarchy() -> None:
    assert issubclass(HouseError, HasoError)
    assert issubclass(HouseUnavailableError, HouseError)
    assert issubclass(ActuationBlockedError, HouseError)
    assert issubclass(NeverTierError, ActuationBlockedError)
    assert issubclass(UnauditedTargetError, ActuationBlockedError)
    # The mirror can lose its sync between two entities of one execution; the executor must be
    # able to report that as an unavailable house instead of crashing.
    assert issubclass(HouseNotSyncedError, HouseError)
    for error in (
        ChallengeUnknownError,
        ChallengeExpiredError,
        ChallengeMismatchError,
        ChallengeRoundsExceededError,
    ):
        assert issubclass(error, ChallengeError)


def test_a_home_assistant_refusal_carries_a_code_and_never_third_party_text() -> None:
    error = HaRequestFailedError("not_found")

    assert error.code == "not_found"
    assert str(error) == "Home Assistant refused the request: not_found"


def test_a_blocked_call_carries_the_target_and_the_rule_but_its_message_names_no_entity() -> None:
    error = NeverTierError(EntityId("lock.front_door"), "builtin.lock")

    assert (error.entity_id, error.rule_id) == ("lock.front_door", "builtin.lock")
    assert "builtin.lock" in str(error)
    assert "lock.front_door" not in str(error), "messages may be logged; entity ids may not"
    assert UnauditedTargetError(EntityId("script.anything"), "unaudited_script").rule_id


def test_the_watcher_can_offer_evidence_and_do_nothing_else() -> None:
    inbox = _protocols()["EvidenceInbox"]

    assert _members(inbox) == ["offer"]
    assert "offer" not in _members(_protocols()["ChallengeLedger"])


def test_a_refused_resource_read_carries_its_reason_for_the_audit_trail() -> None:
    error = ResourceRefusedError(ReasonCode.OUT_OF_SCOPE)

    assert error.reason is ReasonCode.OUT_OF_SCOPE
    assert issubclass(ResourceRefusedError, HasoError)
