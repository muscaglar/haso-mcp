"""The two ways the codec can fail. Neither message ever repeats what Home Assistant sent."""

from __future__ import annotations

from haso_house.ports.ha_link import HouseError

CODEC_REFUSED_REQUEST = "codec_refused_request"
UNDECODABLE_REPLY = "undecodable_reply"
"""The short codes a caller of the link sees when the codec, not Home Assistant, refused.

The link reports both as `HaRequestFailedError`, so that its callers meet three errors only.
"""


class HaEncodeError(HouseError):
    """The codec refused to write a frame for a request.

    For an actuating request this is a security refusal: the frame would not have been the call
    policy approved (a service outside the frozen table, a target that is not an explicit entity
    id, service data that Home Assistant would read as a wider target). Nothing was sent.
    """


class HaDecodeError(HouseError):
    """Home Assistant sent something that cannot be turned into a domain value.

    The message names the field that was wrong and never its content: replies are third-party
    data and must not travel in exception messages or logs.
    """
