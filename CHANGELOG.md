# Changelog

All notable changes are recorded here. Changes to a public contract (a tool schema, a configuration key,
a log event name or a metric name) are marked **contract**.

## Unreleased

- First public skeleton.
- **contract** Contract version 1 is frozen in `docs/CONTRACTS.md`: the `ToolEnvelope`, the turn claims under
  the request `_meta` key `io.github.voice-node/turn`, the tools of `/voice/mcp` and `/operator/mcp`, the
  resources, the confirmation rounds, `POST /hooks/announce`, and the schemas of `clients.yaml`,
  `policy.yaml` and the audit record.
- **contract** The telemetry catalogue of v0.1 is frozen in `docs/TELEMETRY.md` and mirrored in code; a
  meta-test keeps the two equal.
- The domain types, the ports, a test double for every port (`haso_house.testing`, with the fictional
  house "Elm Cottage") and the layer contracts are in place; `docs/ARCHITECTURE.md` describes them. The
  build now ships both import packages, `haso_house` and `haso_mcp`.
- **contract** The example `clients.yaml` and `policy.yaml` of `docs/CONTRACTS.md` ship as
  `tests/fixtures/elm_clients.yaml` and `tests/fixtures/elm_policy.yaml`. Entities are referenced by
  `{domain, platform, unique_id}`.
