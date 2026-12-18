"""Constants for the neo_tion integration."""
from __future__ import annotations

DOMAIN = "neo_tion"

CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_SCAN_INTERVAL = "scan_interval"

# Default polling interval in seconds. 0 disables periodic cloud polling.
DEFAULT_SCAN_INTERVAL = 120

# After this many consecutive failed cloud polls, initiate re-auth
# programmatically even if we could not classify the failure as auth.
CLOUD_AUTH_RETRY_THRESHOLD = 3

# External timeout for cloud I/O (executor jobs). `tion` internally uses
# `wait_for_task(max_time=5)` for send() and requests' default timeout for
# load(); 30s gives plenty of headroom while still bounding a hung request.
CLOUD_IO_TIMEOUT = 30