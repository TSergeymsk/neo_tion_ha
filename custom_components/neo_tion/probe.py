"""Cloud probing helpers for neo_tion.

`tion` swallows HTTP errors internally — both auth failures and network
failures surface as `False` from `get_data()` and `[]` from `get_devices()`.
The only deterministic way to tell them apart (per Phase 0 findings) is
to hit the cloud directly:

* `GET /location` without `Authorization` returns **401** when the cloud
  is reachable — meaning auth failed.
* Any network error / timeout / 5xx — meaning cloud is unreachable.

The probe is cheap: one GET, ~2s, no auth. It is invoked only on the
failure path, never on success.
"""
from __future__ import annotations

import logging

import requests

_LOGGER = logging.getLogger(__name__)

_LOCATION_URL = "https://api2.magicair.tion.ru/location"


def probe_cloud_auth(timeout: float = 5.0) -> tuple[bool, str]:
    """Classify the last failure: auth vs network.

    Returns `(is_auth, detail)`:
    * `(True, "...")`  — cloud reachable, credentials rejected
      (GET /location returned 401 as it does for any unauthenticated
      request).
    * `(False, "...")` — cloud unreachable, timeout, or 5xx.
    """
    try:
        response = requests.get(_LOCATION_URL, timeout=timeout)
    except requests.exceptions.Timeout:
        return False, "cloud probe timeout"
    except requests.exceptions.ConnectionError as err:
        return False, f"cloud unreachable: {err}"
    except requests.exceptions.RequestException as err:
        return False, f"cloud probe error: {err}"

    if response.status_code == 401:
        # Cloud is up but the current credentials are not accepted.
        return True, "cloud returned 401 without token — auth failure"

    if response.status_code >= 500:
        return False, f"cloud probe returned {response.status_code} (5xx)"

    # Any other status is ambiguous — conservatively treat as network.
    return False, f"cloud probe returned unexpected {response.status_code}"