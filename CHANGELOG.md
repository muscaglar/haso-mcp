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
- **contract** `docs/CONTRACTS.md` 1: clarified with no wire change. Every status is `isError: false`; absent fields are omitted, never `null`; every `refused`, `unavailable` and `partial` envelope carries `say`; `needs_confirmation` is never a tool result; a crash is `isError: true` with a fixed text and no structured content; which `contract` is stamped once a version 2 exists.
- **contract** `docs/CONTRACTS.md` 2: turn claims accompany calls made inside a turn. `node_hello`, `outbox_ack` and resource reads carry none, which raises no warning and no taint metric; `sources` are opaque labels; a `session_id` must not repeat after a node restart.
- **contract** `docs/CONTRACTS.md` 3: no tool publishes an `outputSchema` and no schema uses `x-mcp-header`; unknown request `_meta` keys are ignored; the idempotency key is identical across the rounds of one call and unique otherwise.
- **contract** `handle_utterance` recognises first: `refused / tainted_session` is answered only for a recognised actionable sentence, and any other sentence is a silent miss even in a tainted session.
- **contract** `node_hello`: `manifest.name` is the node software's name; a `contract_unsupported` refusal has no `detail`; `outbox_uri` lives as long as the server process and is adopted from every hello. `outbox_ack`: any accepted acknowledgement removes the item; `outbox_item_unknown` is final.
- **contract** `docs/CONTRACTS.md` 4: an outbox read answers one JSON text item; the item fields are tabled; contract 1 has no `kind` and no `expires_in_s`; delivery is at least once; every refused read is "Unknown resource"; every read that returns a tainted item taints the client's sessions.
- **contract** `docs/CONTRACTS.md` 5: the exact JSON of a confirmation round and of its retry. The elicitation capability is not required; any tool result ends the rounds; clients need a request timeout above 25 s; reporting a decline is optional.
- **contract** `docs/CONTRACTS.md` 11 (new): which failures are HTTP statuses, which are JSON-RPC errors and which are envelopes.
