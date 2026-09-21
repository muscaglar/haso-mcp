# Changelog

A change to a public contract (a tool schema, a configuration key, the audit record, a log event name or
a metric name) is marked **contract**.

## 0.1.0 (unreleased)

The first version, so everything is new and nothing is marked.

- Contract version 1, fixed in `docs/CONTRACTS.md`: the `ToolEnvelope`, the turn claims in request `_meta`,
  the tools and resources of `/voice/mcp` and `/operator/mcp`, the confirmation rounds,
  `POST /hooks/announce`, the schemas of `clients.yaml` and `policy.yaml`, the audit record and the settings.
- The three tiers (KEY_ALONE, WITNESS, NEVER) decided on resolved entities; soft and entity-edge witness
  confirmation; the NEVER list enforced in the policy engine and again in the lowest layer, which can emit
  only a frozen table of (domain, service) pairs.
- Per-client keys with scopes, stored as hashes; revocation within seconds; rate limits and a mint cap.
- The fast path (`handle_utterance`): recognise without executing, then policy.
- The announcement outbox, the JSONL audit log with rotation, and the telemetry catalogue of
  `docs/TELEMETRY.md`: structured logs, spans and Prometheus metrics.
- The commands `serve`, `keygen`, `lint`, `reach` and `policy-explain`; `standalone` and `supervisor` modes.
- The key-alone reach list of the example house is checked in as
  `tests/integration_core/golden/key_alone_reach.txt`; a difference fails a test and is reviewed line by line.

What v0.1 has not been verified against is listed in `README.md` under Status.
