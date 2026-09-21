"""The MCP and HTTP adapter of haso-mcp, plus its composition root.

It authenticates keys, validates tool arguments into domain values, maps confirmation rounds onto
the protocol and wraps every result in a `ToolEnvelope`; it holds no house logic.
"""

__version__ = "0.1.0"
