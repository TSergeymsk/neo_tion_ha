"""Constants for the Neo Tion integration."""
from __future__ import annotations

import re

DOMAIN = "neo_tion"
PLATFORMS = ["climate", "sensor"]

CONF_EMAIL = "email"
CONF_PASSWORD = "password"

# Увеличен интервал во избежание rate-limit от облака Tion
DEFAULT_SCAN_INTERVAL_SECONDS = 120

# ---- Маскирование секретов ----
_BEARER_RE = re.compile(r"(Bearer\s+)[^\s,\)\]\}\"']+")


def mask_secrets(value) -> str:
    """Mask Bearer tokens in debug logs."""
    if value is None:
        return ""
    return _BEARER_RE.sub(r"\1***", str(value))


# ---- Маппинг swing <-> gate ----
# Согласно coordinator.py: 0=indoor, 1=both, 2=outdoor
SWING_TO_GATE: dict[str, int] = {
    "indoor": 0,
    "both": 1,
    "outdoor": 2,
}
GATE_TO_SWING: dict[int, str] = {v: k for k, v in SWING_TO_GATE.items()}