"""Elm Cottage, the fictional test house, wired into the REAL server.

Everything but Home Assistant is the production code: the gate, the keys, the policy engine, the
confirmations, the executor and an audit trail written to a real `data_dir`. Home Assistant is
`FakeHouse`, an in-memory house of five rooms that answers service calls as the real one does.
The keys below are the test house's own and open nothing anywhere else.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from haso_house.ports import Clock, LogLevel, Telemetry
from haso_house.testing import (
    KITCHEN_NODE_KEY,
    LAPTOP_KEY,
    LOUNGE_NODE_KEY,
    FakeHaLink,
    FakeHouse,
    InMemoryKeySource,
    elm_clients,
    elm_cottage,
    elm_policy,
)
from haso_mcp.app.container import Container, Overrides, Serve
from haso_mcp.config import Settings

_NOWHERE = Path("elm-cottage-is-in-memory")
"""Stands for the files the demo does not read: clients.yaml, policy.yaml and the token."""


@dataclass(frozen=True, slots=True)
class DemoKey:
    """One client of Elm Cottage and its key."""

    client: str
    key: str
    mount: str
    about: str


DEMO_KEYS = (
    DemoKey(
        "kitchen-node",
        KITCHEN_NODE_KEY,
        "/voice/mcp",
        "the kitchen speaker: its own room alone, the lounge and hallway with its confirm button",
    ),
    DemoKey("lounge-node", LOUNGE_NODE_KEY, "/voice/mcp", "the lounge speaker: no confirm button"),
    DemoKey("laptop", LAPTOP_KEY, "/operator/mcp", "an operator: read-only diagnostics"),
)
"""The keys a demo client may use. They are test fixtures, printed for anyone to copy."""


def demo_settings(
    data_dir: Path, *, port: int = 8765, log_level: LogLevel = LogLevel.WARNING
) -> Settings:
    """Settings for Elm Cottage on 127.0.0.1:`port`, writing its audit trail to `data_dir`."""
    return Settings(
        mode="standalone",
        ha_url="wss://homeassistant.invalid/api/websocket",
        ha_token_file=_NOWHERE / "ha-token",
        policy_file=_NOWHERE / "policy.yaml",
        clients_file=_NOWHERE / "clients.yaml",
        data_dir=data_dir,
        bind_port=port,
        log_format="console",
        log_level=log_level,
    )


@dataclass(frozen=True, slots=True)
class DemoCottage:
    """The wired server over Elm Cottage, and the house behind it, for the demo to press on."""

    container: Container
    house: FakeHouse

    @classmethod
    def build(
        cls,
        settings: Settings,
        clock: Clock,
        *,
        telemetry: Telemetry | None = None,
        serve: Serve | None = None,
    ) -> DemoCottage:
        """Wire the server. Nothing runs until its app starts.

        `telemetry` None logs as the real server does; `serve` None serves with uvicorn.
        """
        house = elm_cottage(clock)
        overrides = Overrides(
            ha_link=FakeHaLink(house, clock),
            clock=clock,
            telemetry=telemetry,
            key_source=InMemoryKeySource(elm_clients()),
            policy=elm_policy(),
            serve=serve,
        )
        return cls(Container(settings, overrides), house)
