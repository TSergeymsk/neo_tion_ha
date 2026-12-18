"""Constants for the neo_tion integration."""
from __future__ import annotations

DOMAIN = "neo_tion"

CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_SCAN_INTERVAL = "scan_interval"

# Default polling interval in seconds. 0 disables periodic cloud polling.
DEFAULT_SCAN_INTERVAL = 120

# Minimum non-zero polling interval. Below this the cloud's rate limits
# become a real risk (60+ requests/min vs. the ~30 req/h at default).
# 0 is still allowed — it means "periodic polling disabled".
MIN_SCAN_INTERVAL = 30

# After this many consecutive failed cloud polls, initiate re-auth
# programmatically even if we could not classify the failure as auth.
CLOUD_AUTH_RETRY_THRESHOLD = 3

# External timeout for cloud I/O (executor jobs).
CLOUD_IO_TIMEOUT = 30

# Backoff on 429: double interval up to N× or MAX seconds, whichever
# is smaller. Reset on next successful poll.
CLOUD_BACKOFF_MAX_MULTIPLIER = 8
CLOUD_BACKOFF_MAX_INTERVAL = 3600

# Entity constants — used by climate.py and (potentially) by services
# validation in config_flow.py. Kept here to avoid a single source of
# truth being hidden inside an entity module.
SWING_MODES = ["indoor", "mixed", "outdoor"]
GATE_TO_SWING = {0: "indoor", 1: "mixed", 2: "outdoor"}
SWING_TO_GATE = {v: k for k, v in GATE_TO_SWING.items()}
ZONE_MODES = ["auto", "manual"]