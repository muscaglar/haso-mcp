# haso-mcp

A policy-enforcing Model Context Protocol server for Home Assistant.

Each client gets its own revocable, scoped API key. The server alone holds the Home Assistant credential,
decides server-side which entities a key may touch, asks for a confirmation it can verify itself when an
action is wide or irreversible, refuses a hard-coded NEVER list for every client, and keeps an audit trail.

This README is a placeholder; the real one lands with the first release. Until then:

- `docs/ARCHITECTURE.md`: how it is put together, and the threat model
- `docs/CONTRACTS.md`: what clients, operators and automations can depend on
- `docs/TELEMETRY.md`: every log event, span and metric
- `docs/ENGINEERING.md`: the coding standard that CI enforces
