"""The frame that starts the owner's speech script; it has no reply worth reading.

`script.turn_on` starts a script and answers at once, without waiting for it to end. Calling the
script by its own service would wait for it, and a sentence said in another room can take longer
than a caller should hold a turn. UNVERIFIED against a real Home Assistant.
"""

from __future__ import annotations

from haso_house.domain import JsonObject, StartSpeechScript


def speech_frames(request: StartSpeechScript) -> tuple[JsonObject, ...]:
    """Encode `StartSpeechScript`: ONE service call, on the one script, with its two variables.

    The household's own narrow path, outside the frozen table. Domain and service are written
    HERE, the one target is the script the request was built for, and nothing but the two
    variables is ever sent along.
    """
    return (
        {
            "type": "call_service",
            "domain": "script",
            "service": "turn_on",
            "target": {"entity_id": [request.entity_id]},
            "service_data": {"variables": request.variables},
        },
    )
