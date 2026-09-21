"""The MCP and HTTP adapter of haso-mcp, plus its composition root.

This package translates between the Model Context Protocol (and a few plain HTTP routes) and the
application services of `haso_house`: it authenticates keys, builds a `CallContext`, publishes
the documented input schemas and validates arguments into domain values itself, maps confirmation
rounds onto the protocol, and wraps every result in the `ToolEnvelope` wire shape. It holds no
house logic, so a break in the MCP SDK costs a weekend, not a rewrite. The layers are drawn in
docs/ARCHITECTURE.md and enforced by import-linter.
"""

__version__ = "0.1.0"
