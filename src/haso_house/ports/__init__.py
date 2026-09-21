"""Ports: the frozen interfaces between the parts of haso-mcp, as small `typing.Protocol`s.

Three groups live here. DRIVEN ports are what the core needs from the outside world (`clock`,
`ids`, `telemetry`, `ha_link`, `stores`). COLLABORATOR ports are what one core module offers
another (`ha_roles`, `witness`, `actuation_path`, `challenges`, `client_state`, `announcements`,
`admission`); they let each module be built and tested alone. DRIVING ports (`application`) are
what the core offers an adapter. Every port has one planned production implementation and a test
double that ALREADY exists in `haso_house.testing` (a test asserts that each double fits its
port), so every work package tests against the same reading of the semantics. Protocols are
structural, so an implementation never needs to import its port: a test asserts the fit
instead. Errors are defined next to the port that raises them. Names are imported from the
defining module, never from here.
"""
