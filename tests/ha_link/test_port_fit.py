"""Ports are structural: assigning an object to a variable of the port's type is the check."""

from __future__ import annotations

from haso_house.ha.link import WsHaLink
from haso_house.ha.testing.fake_ha import ScriptedTransport
from haso_house.ha.transport import WebsocketsTransport, WsTransport
from haso_house.ports.ha_link import HaLink
from tests.ha_link.harness import Harness


def test_the_websocket_link_is_a_ha_link(harness: Harness) -> None:
    link: HaLink = harness.link

    assert isinstance(link, WsHaLink)
    assert link.connection_id is None


def test_both_transports_are_transports() -> None:
    transports: list[WsTransport] = [ScriptedTransport(), WebsocketsTransport()]

    assert len(transports) == 2
