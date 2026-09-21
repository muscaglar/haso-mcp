"""Application services: one method per tool, composing the core in a fixed order.

Each service is admitted by the call guard (`admission`: client kind, scope, suspension, rate
limit), takes one snapshot, resolves, asks the policy engine, runs or refuses, audits and measures,
and always answers with a `ToolEnvelope`. They implement the
driving ports in `haso_house.ports.application`, depend only on ports (never on a concrete core
module) and know nothing about MCP or HTTP. `control`, `fast_path`, `reads`, `hello` and
`announcements` serve voice nodes and automations; `operator` serves read-only diagnostics.
"""
