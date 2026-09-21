"""Architecture rules that imports alone cannot express (see docs/ARCHITECTURE.md).

Every rule is a pure function over source text, tested twice: against a synthetic offender, so
that a rule which stops biting is itself caught, and against the real source tree.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from pathlib import Path

from tests.meta.source_scan import (
    REPO,
    SRC,
    called_attributes,
    called_names,
    imported_modules,
    is_inside,
    module_name,
    referenced_names,
    source_files,
    string_literals,
)

_HA_WORDS = frozenset(
    {
        "call_service", "get_states", "get_services", "get_config", "subscribe_events",
        "unsubscribe_events", "subscribe_trigger", "fire_event", "render_template",
        "auth_required", "auth_ok", "auth_invalid", "state_changed", "entity_registry_updated",
        "device_registry_updated", "area_registry_updated", "label_registry_updated",
    }
)  # fmt: skip
_HA_PATH = re.compile(
    r"^(config|history|recorder|logbook|system_log|conversation|homeassistant|hassio|supervisor"
    r"|trace|todo|calendar|assist_pipeline|search|backup)/[a-z_/]+$"
)
_MINTING_NAMES = frozenset({"_MINT_PERMIT", "claim_minter", "ApprovalMinter"})
_TEST_DOUBLES = ("haso_house.testing", "haso_house.ha.testing")
_PUBLIC_SURFACES = frozenset({"haso_house.domain", "haso_house.ports", "haso_house.testing"})


def home_assistant_command_strings(source: str) -> list[str]:
    """String literals that are Home Assistant command or event names."""
    return [text for text in string_literals(source) if text in _HA_WORDS or _HA_PATH.match(text)]


def service_calls(source: str) -> list[str]:
    """Calls of a method named `call_service`."""
    return [name for name in called_attributes(source) if name == "call_service"]


def actuating_request_mentions(source: str) -> list[str]:
    """Mentions of the one request type that changes the house."""
    return [name for name in referenced_names(source) if name == "CallService"]


def minting_mentions(source: str) -> list[str]:
    """Mentions of anything that can lead to a minted approval, plus `.mint(` calls.

    `.mint(` is reserved for `ApprovalMinter`, whatever the receiver is called, which is why the
    challenge ledger's method is named `issue`.
    """
    mentions = [name for name in referenced_names(source) if name in _MINTING_NAMES]
    return mentions + [name for name in called_attributes(source) if name == "mint"]


def evidence_constructions(source: str) -> list[str]:
    """Places where witnessed `Evidence` is built, as opposed to passed along or type-checked."""
    return [name for name in called_names(source) if name == "Evidence"]


def imports_of_test_doubles(source: str) -> list[str]:
    """Imports of a package of test doubles."""
    return [
        module
        for module in imported_modules(source)
        if any(module == double or module.startswith(double + ".") for double in _TEST_DOUBLES)
    ]


def inner_module_imports(source: str, own_package: str = "") -> list[str]:
    """Imports that reach INSIDE a shared package. Only the package itself may do that."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
        else:
            continue
        found += [name for name in names if _is_inner_module(name, own_package)]
    return found


def _is_inner_module(name: str, own_package: str) -> bool:
    package = ".".join(name.split(".")[:2])
    if package not in _PUBLIC_SURFACES or package in {own_package, name}:
        return False
    # Listed, not probed: `ports/Clock.py` "exists" on a case-insensitive file system.
    return name.split(".")[2] in {
        path.stem for path in (SRC / Path(*package.split("."))).glob("*.py")
    }


def _offenders(rule: Callable[[str], list[str]], *allowed: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for path in source_files():
        # A public surface re-exports names and uses none; whoever imports one is still scanned.
        if is_inside(path, *allowed) or module_name(path) in _PUBLIC_SURFACES:
            continue
        hits = rule(Path(path).read_text(encoding="utf-8"))
        if hits:
            found[str(path)] = hits
    return found


def test_the_rules_recognise_an_offender_when_they_see_one() -> None:
    assert home_assistant_command_strings('frame = {"type": "get_states"}')
    assert home_assistant_command_strings('kind = "config/entity_registry/list"')
    assert not home_assistant_command_strings('"""Docs may say get_states in passing."""')
    assert not home_assistant_command_strings('kind = "system_log"; path = "a/b"')
    assert service_calls("await self._voice.call_service(call)")
    assert not service_calls("def call_service(self, call): ...")
    assert actuating_request_mentions("from x import CallService")
    assert actuating_request_mentions("link.ask(requests.CallService(call))")
    assert minting_mentions("minter = seal.claim_minter()")
    assert minting_mentions("action = self._minter.mint(decision_id=d)")
    assert minting_mentions("from haso_house.domain.decisions import _MINT_PERMIT")
    assert not minting_mentions("challenge = self._deps.challenges.issue(binding, prompt)")
    assert not minting_mentions("if not self._limiter.try_mint(client): ...")
    assert evidence_constructions("proof = Evidence(kind=k, client_id=c)")
    assert evidence_constructions("proof = evidence.Evidence(kind=k)")
    assert not evidence_constructions("if isinstance(proof, Evidence): ...")
    assert not evidence_constructions("def offer(self, evidence: Evidence) -> bool: ...")
    assert imports_of_test_doubles("from haso_house.testing import FakeClock")
    assert imports_of_test_doubles("from haso_house.ha.testing import ScriptedTransport")
    assert not imports_of_test_doubles("from haso_house.domain import EntityId")
    assert inner_module_imports("from haso_house.domain.ids import EntityId")
    assert inner_module_imports("from haso_house.ports import clock")
    assert inner_module_imports("import haso_house.testing.elm")
    assert not inner_module_imports("from haso_house.domain import EntityId")
    assert not inner_module_imports(
        "from haso_house.domain.ids import EntityId", "haso_house.domain"
    )


def test_home_assistant_command_strings_live_only_in_the_commands_module() -> None:
    # The scripted transport in ha.testing plays Home Assistant's side of the conversation, so it
    # has to speak its words; it is a test double and production code cannot import it.
    allowed = ("haso_house.ha.commands", "haso_house.ha.testing")

    assert not _offenders(home_assistant_command_strings, *allowed)


def test_only_the_executor_and_the_home_assistant_client_call_services() -> None:
    allowed = ("haso_house.executor", "haso_house.ha", "haso_house.testing")

    assert not _offenders(service_calls, *allowed)


def test_only_the_voice_facade_can_build_the_actuating_request() -> None:
    allowed = ("haso_house.domain.ha_messages", "haso_house.ha", "haso_house.testing")

    assert not _offenders(actuating_request_mentions, *allowed)


def test_only_the_policy_engine_and_the_composition_root_can_reach_a_minter() -> None:
    allowed = (
        "haso_house.domain.decisions",
        "haso_house.policy",
        "haso_mcp.app.container",
        "haso_house.testing",
    )

    assert not _offenders(minting_mentions, *allowed)


def test_only_the_witness_module_can_construct_evidence() -> None:
    # Evidence is what unlocks the WITNESS tier. A use case or an adapter that built its own
    # would turn "the server observed it" into "somebody said so".
    allowed = ("haso_house.witness", "haso_house.testing")

    assert not _offenders(evidence_constructions, *allowed)


def test_production_code_never_imports_a_test_double() -> None:
    assert not _offenders(imports_of_test_doubles, *_TEST_DOUBLES)


def test_a_shared_package_is_imported_whole_by_everyone_but_itself() -> None:
    # docs/ENGINEERING.md section 1. import-linter says the same for src/; this covers tests/ too.
    offenders: dict[str, list[str]] = {}
    for path in [*source_files(), *sorted((REPO / "tests").rglob("*.py"))]:
        own = ".".join(module_name(path).split(".")[:2]) if SRC in path.parents else ""
        hits = inner_module_imports(path.read_text(encoding="utf-8"), own)
        if hits and path != Path(__file__).resolve():
            offenders[str(path.relative_to(REPO))] = hits

    assert not offenders
