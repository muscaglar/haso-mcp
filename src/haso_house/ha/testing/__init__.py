"""A scripted, in-memory `WsTransport` for testing the Home Assistant client at frame level.

It replays Home Assistant-shaped frames: the authentication exchange, results, error frames,
events, and a connection that drops in the middle of a call. It is for the tests of
`haso_house.ha` only; every other package tests against the typed `FakeHaLink` in
`haso_house.testing`, which knows nothing about frames.
"""
