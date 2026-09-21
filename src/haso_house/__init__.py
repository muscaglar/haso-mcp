"""The transport-agnostic core of haso-mcp: a policy-enforcing gateway in front of Home Assistant.

Everything that knows about the house lives here: the registry mirror, target resolution, the
policy tiers, the frozen service table, confirmation challenges, the outbox and the audit log.
This package imports neither the MCP SDK nor any web framework; `haso_mcp` adapts it to a
protocol. The layers are drawn in docs/ARCHITECTURE.md and enforced by import-linter.
"""
