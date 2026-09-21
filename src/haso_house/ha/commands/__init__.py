"""The codec between this project's typed requests and Home Assistant's WebSocket frames.

This package is the ONLY production code that contains Home Assistant command strings; a meta-test
enforces it. Everything in it is a pure function over JSON-shaped values: nothing here touches a
socket, a clock or telemetry, so every frame the server can emit is visible, and testable, in one
place.

    auth        the authentication exchange
    frames      numbering an outgoing frame, reading the envelope of an incoming one
    requests    `encode`: a typed request becomes frames (and refuses what policy never approved)
    replies     `decode`: results become domain values
    registries  the registries, merged the way Home Assistant inherits areas and labels
    recorder_replies   history, statistics, logbook and system log
    events      `subscription_frames` and `decode_event`
    states, json_fields, errors   shared readers and the two codec errors

Import from the module that holds what you need; packages in this project re-export nothing.
"""
