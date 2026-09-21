"""Test doubles and builders that every package's tests share. Never imported by production code.

Here live the doubles of the outside-world ports (`FakeClock`, `SequentialIdSource`,
`RecordingTelemetry`, `FakeHaLink` over the in-memory house, the in-memory audit, outbox and key
stores) AND of every collaborator port between core modules: `StaticHouseView` and `SimpleLookup`,
`StaticClientDirectory`, `RecordingCallGuard`, `OpenLimiter`, `RecordingTaintLedger`,
`ScriptedPolicy`, `RecordingRunner`, `ScriptedPlanner`, `FakeChallengeLedger`,
`ScriptedWitnessSource`, `InMemoryAnnouncementQueue`, `UncheckedHa`. A work package tests against
these instead of writing its own, so that all of them share one reading of each port. The
fictional house "Elm Cottage" and small builders for domain values live here too. They ship inside
the package so that a downstream project can test against them. import-linter forbids every other
part of `haso_house` and all of `haso_mcp` from importing this package, so a double can never end
up wired into a running server.
"""
