"""Cloud probing helpers for neo_tion.

`tion` swallows HTTP errors internally — both auth failures and network
failures surface as `False` from `get_data()` and `[]` from `get_devices()`.
The only deterministic way to tell them apart (per Phase 0 findings) is
to hit the cloud directly:

* `GET /location` without `Authorization` returns **401** when the cloud
  is reachable — auth failed.
* **429** — rate limited.
* Any network error / timeout / 5xx — cloud unreachable.

The probe is cheap: one GET, ~2s, no auth. Invoked only on the failure
path, never on success.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import requests

_LOGGER = logging.getLogger(__name__)

_LOCATION_URL = "https://api2.magicair.tion.ru/location"


@dataclass(frozen=True)
class ProbeResult:
    """Classification of a `get_data() == False` failure."""

    # "auth" | "rate_limited" | "network"
    status: str
    detail: str
    retry_after: int | None = None


def _parse_retry_after(response: requests.Response) -> int | None:
    """Extract Retry-After header as integer seconds, if present."""
    header = response.headers.get("Retry-After")
    if not header:
        return None
    try:
        return max(1, int(header))
    except (TypeError, ValueError):
        # Retry-After can also be HTTP-date — not worth parsing for
        # our purposes; fall back to default backoff.
        return None


def probe_cloud_auth(timeout: float = 5.0) -> ProbeResult:
    """Classify the last cloud failure.

    Returns a `ProbeResult` with one of these statuses:

    * `"auth"` — cloud reachable, credentials rejected (401).
    * `"rate_limited"` — cloud returned 429; `retry_after` populated
      from the `Retry-After` header if present.
    * `"network"` — unreachable, timeout, 5xx, or unexpected status.
    """
    try:
        response = requests.get(_LOCATION_URL, timeout=timeout)
    except requests.exceptions.Timeout:
        return ProbeResult("network", "cloud probe timeout")
    except requests.exceptions.ConnectionError as err:
        return ProbeResult("network", f"cloud unreachable: {err}")
    except requests.exceptions.RequestException as err:
        return ProbeResult("network", f"cloud probe error: {err}")

    if response.status_code == 401:
        return ProbeResult(
            "auth", "cloud returned 401 without token — auth failure"
        )

    if response.status_code == 429:
        retry_after = _parse_retry_after(response)
        return ProbeResult(
            "rate_limited",
            "cloud returned 429 — rate limited",
            retry_after=retry_after,
        )

    if response.status_code >= 500:
        return ProbeResult(
            "network",
            f"cloud probe returned {response.status_code} (5xx)",
        )

    return ProbeResult(
        "network",
        f"cloud probe returned unexpected {response.status_code}",
    )