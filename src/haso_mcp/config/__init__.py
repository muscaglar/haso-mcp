"""Server settings: validated once at start-up into typed models, for both deployment modes.

`Settings` holds every key of docs/CONTRACTS.md section 10; `load_settings` layers the environment
over the settings file and `read_ha_token` fetches the Home Assistant credential the way the mode
says. Every failure is a `ConfigError`, which `report_config_error` logs. Import these names from
here: `models` and `loader` are internal. Nothing below the composition root reads an environment
variable or a configuration file.
"""

from haso_mcp.config.loader import ConfigError, load_settings, read_ha_token, report_config_error
from haso_mcp.config.models import Settings

__all__ = ["ConfigError", "Settings", "load_settings", "read_ha_token", "report_config_error"]
