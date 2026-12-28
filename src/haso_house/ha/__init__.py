"""The Home Assistant client: one connection, and ten narrow facades over it.

Only the composition root imports this package, and only the names in `__all__`; the map of its
modules is in docs/ARCHITECTURE.md.
"""

from haso_house.ha.facades import (
    HouseholdHa,
    LocationHa,
    OperatorHa,
    PhoneHa,
    TodoHa,
    VoiceHa,
    WeatherHa,
    WitnessHa,
)
from haso_house.ha.link import LinkSettings, WsHaLink
from haso_house.ha.notify_actions import NotifyActionsHa
from haso_house.ha.speech import SpeechHa
from haso_house.ha.transport import (
    PeerClosedError,
    TransportError,
    WebsocketsTransport,
    WsConnection,
    WsTransport,
)

__all__ = [
    "HouseholdHa",
    "LinkSettings",
    "LocationHa",
    "NotifyActionsHa",
    "OperatorHa",
    "PeerClosedError",
    "PhoneHa",
    "SpeechHa",
    "TodoHa",
    "TransportError",
    "VoiceHa",
    "WeatherHa",
    "WebsocketsTransport",
    "WitnessHa",
    "WsConnection",
    "WsHaLink",
    "WsTransport",
]
