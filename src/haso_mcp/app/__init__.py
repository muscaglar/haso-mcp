"""The composition root: the only place that knows every concrete class.

`container` builds the object graph from validated settings (or from injected doubles, which is
how the end-to-end tests run against the in-memory house), owns every background task and shuts
them down in order; `cli` is the `haso-mcp` command: `serve`, `keygen`, `policy-explain`, `reach`
and `lint`.
"""
