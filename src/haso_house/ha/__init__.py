"""The Home Assistant client: one connection, and three narrow facades over it.

    transport   JSON frames over a WebSocket: the connection port and its `websockets` adapter
    commands    the ONLY code with Home Assistant command strings: typed requests <-> frames
    link        `WsHaLink`: authentication (standalone or supervisor), reply correlation, time
                limits, reconnection and resubscription, behind the `HaLink` port
    facades     `VoiceHa`, `OperatorHa`, `WitnessHa`: the role ports. Enforcement sits lowest in
                `VoiceHa`, the only code that can build the actuating request
    testing     `ScriptedTransport`, a scripted Home Assistant for frame-level tests of this package

Only the composition root imports this package, and only the names below.
"""

from haso_house.ha.facades import OperatorHa, VoiceHa, WitnessHa
from haso_house.ha.link import LinkSettings, WsHaLink
from haso_house.ha.transport import (
    PeerClosedError,
    TransportError,
    WebsocketsTransport,
    WsConnection,
    WsTransport,
)

__all__ = [
    "LinkSettings",
    "OperatorHa",
    "PeerClosedError",
    "TransportError",
    "VoiceHa",
    "WebsocketsTransport",
    "WitnessHa",
    "WsConnection",
    "WsHaLink",
    "WsTransport",
]
