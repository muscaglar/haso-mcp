"""Each service fits its driving port, and the three modules see domain, ports and clock only."""

from __future__ import annotations

import ast
import inspect
import sys
from types import ModuleType

import pytest

from haso_house.domain.context import CallContext
from haso_house.domain.entry_points import EntryPoint
from haso_house.domain.envelope import ToolEnvelope
from haso_house.domain.node import NodeManifest
from haso_house.domain.outbox import AckResult, AnnouncementDraft, OutboxAck
from haso_house.ports.application import AnnounceUseCase, NodeUseCase, ReadUseCase
from haso_house.usecases import announcements, hello, reads
from haso_house.usecases.announcements import Greeter, NodeService
from tests.usecases_reads_node.rig import HOOKS, KITCHEN, as_kitchen, build_node_rig, build_read_rig

_ALLOWED = ("haso_house.domain", "haso_house.ports", "haso_house.clock")


def strangers(source: str) -> set[str]:
    """Imports that are neither the standard library nor domain, ports or clock. No exceptions."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            found.add("." * node.level + (node.module or ""))
    return {
        name
        for name in found
        if name.split(".")[0] not in sys.stdlib_module_names
        and not any(name == allowed or name.startswith(allowed + ".") for allowed in _ALLOWED)
    }


def test_the_import_rule_recognises_an_offender_when_it_sees_one() -> None:
    assert strangers("from haso_house.outbox import Outbox") == {"haso_house.outbox"}
    assert strangers("import haso_house.ha.voice_ha") == {"haso_house.ha.voice_ha"}
    assert strangers("from haso_house.testing.fake_clock import FakeClock")
    assert strangers("import structlog") == {"structlog"}
    assert strangers("from . import hello") == {"."}
    assert strangers("from haso_house.usecases.hello import HelloService")
    assert not strangers("from haso_house.clock import wait_at_most\nimport json")
    assert not strangers("from haso_house.domain.ids import EntityId")
    assert not strangers("from haso_house.ports.clock import Clock")


@pytest.mark.parametrize("module", [reads, hello, announcements], ids=lambda m: m.__name__)
def test_a_use_case_module_imports_only_domain_ports_and_clock(module: ModuleType) -> None:
    assert not strangers(inspect.getsource(module)), "not even another use case of this package"


def test_each_service_is_assignable_to_its_driving_port() -> None:
    read_rig, node_rig = build_read_rig(), build_node_rig()

    # pyright checks these assignments; a method that drifts from its port fails the build.
    read_port: ReadUseCase = read_rig.service
    node_port: NodeUseCase = node_rig.node
    announce_port: AnnounceUseCase = node_rig.announcements
    greeter: Greeter = node_rig.hello  # what lets the facade stand without importing `hello`
    assert inspect.iscoroutinefunction(greeter.hello)

    for port, service in (
        (ReadUseCase, read_port),
        (NodeUseCase, node_port),
        (AnnounceUseCase, announce_port),
    ):
        methods = [name for name in vars(port) if not name.startswith("_")]
        assert methods, port
        assert all(inspect.iscoroutinefunction(getattr(service, name)) for name in methods)


class CannedGreeter:
    """A `Greeter` that answers what it was given and remembers who said hello."""

    def __init__(self, answer: ToolEnvelope) -> None:
        self._answer = answer
        self.greeted: list[tuple[CallContext, NodeManifest]] = []

    async def hello(self, ctx: CallContext, manifest: NodeManifest) -> ToolEnvelope:
        self.greeted.append((ctx, manifest))
        return self._answer


async def test_the_node_facade_passes_a_hello_on_untouched_and_answers_what_it_is_told() -> None:
    greeter = CannedGreeter(ToolEnvelope.ok(detail={"policy_serial": 7}))
    facade = NodeService(greeter, build_node_rig().announcements)
    ctx = as_kitchen(EntryPoint.NODE_HELLO)
    manifest = NodeManifest("voice-node", "0.1.0", contract_min=1, contract_max=1)

    answer = await facade.hello(ctx, manifest)

    assert answer == ToolEnvelope.ok(detail={"policy_serial": 7})
    assert greeter.greeted == [(ctx, manifest)]


async def test_the_node_facade_hands_each_call_to_the_service_that_owns_it() -> None:
    rig = build_node_rig()
    item = await rig.queue.enqueue(AnnouncementDraft(KITCHEN, "Dinner is ready."), HOOKS)
    manifest = NodeManifest("voice-node", "0.1.0", contract_min=1, contract_max=1)

    greeted = await rig.node.hello(as_kitchen(EntryPoint.NODE_HELLO), manifest)
    assert greeted.detail is not None
    uri = str(greeted.detail["outbox_uri"])
    delivered = await rig.node.read_outbox(as_kitchen(EntryPoint.RESOURCE_OUTBOX), uri)
    acknowledged = await rig.node.acknowledge(
        as_kitchen(EntryPoint.OUTBOX_ACK), OutboxAck(item.item_id, AckResult.SPOKEN)
    )

    assert delivered == (item,), "the URI from the hello opens the caller's outbox"
    assert acknowledged.to_wire() == {"contract": 1, "status": "ok"}
    assert [done.ctx.tool for done in rig.guard.concluded] == [
        EntryPoint.NODE_HELLO,
        EntryPoint.RESOURCE_OUTBOX,
        EntryPoint.OUTBOX_ACK,
    ]
    assert await rig.node.read_outbox(as_kitchen(EntryPoint.RESOURCE_OUTBOX), uri) == ()
