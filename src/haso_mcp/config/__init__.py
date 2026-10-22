"""Server settings, validated once at start-up into typed models for both deployment modes.

Import from here (`models` and `loader` are internal); every failure is a `ConfigError`.
"""

from haso_mcp.config.loader import (
    ConfigError,
    load_settings,
    load_yaml,
    read_ha_token,
    read_owner_text,
    report_config_error,
    unreadable,
)
from haso_mcp.config.models import Settings

__all__ = [
    "ConfigError",
    "Settings",
    "load_settings",
    "load_yaml",
    "read_ha_token",
    "read_owner_text",
    "report_config_error",
    "unreadable",
]
