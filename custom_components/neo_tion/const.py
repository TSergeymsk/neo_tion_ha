"""Constants for the neo_tion integration."""
from __future__ import annotations

DOMAIN = "neo_tion"

CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_SCAN_INTERVAL = "scan_interval"

# Default polling interval in seconds. 0 disables periodic cloud polling.
DEFAULT_SCAN_INTERVAL = 120