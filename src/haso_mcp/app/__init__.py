"""The composition root: the only place that knows every concrete class.

`container` builds the object graph and owns every background task; `cli` is the `haso-mcp`
command (`serve`, `keygen`, `policy-explain`, `reach`, `lint`).
"""
