"""A demo of haso-mcp with no Home Assistant: Elm Cottage, the fictional test house.

The real server, wired to an in-memory house. Nothing in `haso_house` or `haso_mcp` imports this
package; it is the one place outside the tests that uses `haso_house.testing`.
"""

from haso_demo.cli import main

__all__ = ["main"]
