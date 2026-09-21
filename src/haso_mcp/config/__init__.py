"""Server settings: validated once at start-up into typed models, for both deployment modes.

`models` defines the settings (mode `standalone` or `supervisor`, the Home Assistant URL and the
credential FILE, the bind address, the paths of policy.yaml, clients.yaml, the audit log and the
outbox store, telemetry options); `loader` reads the environment and the settings file and returns
them or fails with a clear message. Nothing below the composition root reads an environment
variable or a configuration file.
"""
