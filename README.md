# Neo Tion

Custom Home Assistant integration for **Tion breezers** and **MagicAir** air quality sensors, controlled through the Tion (MagicAir) cloud API.

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)

> **Note:** this is a custom integration — not part of Home Assistant Core. It is not tested by the HA team. Install at your own discretion.

---

## Features

- **Climate entities** for each Tion breezer: on/off, fan speed, target temperature, heater, air intake gate.
- **Zone management**: switch the zone between `auto` / `manual`, set target CO₂ — via `set_zone` service.
- **Sensors** per breezer: fan speeds (min / current / max), zone mode, heater state, swing mode, target CO₂, target temperature, temperature in / out.
- **Sensors** per MagicAir: CO₂, temperature, humidity.
- **Binary sensor** per breezer: filter replacement indicator.
- **Configurable polling interval** — changeable from the UI without reloading the integration or HA. `0` disables periodic polling.
- **Auto re-authentication** — when the password changes, HA shows a re-auth dialog automatically.
- **Dynamic device discovery** — new devices added to the account appear without restarting HA; removed devices are cleaned up.
- **Diagnostics download** with credential exclusion and field whitelist.
- **Optional services**: `set_zone`, `set_breezer`, `force_refresh`.

---

## Requirements

- Home Assistant **2024.1.0** or newer
- A MagicAir account (email + password) — the same credentials as the [MagicAir mobile app](https://magicair.ru/)
- Internet access — the integration uses the **cloud API**, not a local protocol

---

## Installation

### Via HACS (recommended)

1. Open HACS → **Integrations** → ⋮ → **Custom repositories**
2. Add URL `https://github.com/TSergeymsk/neo_tion_ha`, category **Integration**
3. Find **Neo Tion** in the list, install it
4. **Restart Home Assistant**

### Manual

1. Copy the `custom_components/neo_tion` folder into your HA `<config>/custom_components/` directory
2. **Restart Home Assistant**

---

## Configuration

1. **Settings → Devices & Services → + Add Integration → Neo Tion**
2. Enter:
   - **Email** — MagicAir account email
   - **Password** — MagicAir account password
   - **Polling interval** — seconds (default **120**; `0` disables periodic polling entirely)
3. Submit. Devices from the account will be added automatically — typically within one poll cycle.

### Changing the polling interval

**Settings → Devices & Services → Neo Tion → Configure**.

The new interval takes effect immediately — **no reload, no restart**. If you change `120 → 30`, the next poll will happen in 30 s. If you change `30 → 0`, periodic polling stops after one final refresh. If you change `0 → 120`, polling resumes with one immediate refresh followed by 120 s cadence.

---

## Entities

### Climate (`climate.<breezer_name>`)

| Field | Meaning |
|---|---|
| `hvac_mode` | `off` or `fan_only` |
| `hvac_action` | `off` / `fan` / `heating` (based on `heater_enabled`, see limitations) |
| `target_temperature` | Target temperature, °C |
| `current_temperature` | Exhaust air temperature (`t_out`) — the air actually delivered into the room |
| `fan_mode` | Current speed (1..`speed_limit`); `None` when off |
| `swing_mode` | Air intake gate: `indoor` / `mixed` / `outdoor` |
| `extra_state_attributes` | `speed_min_set`, `speed_max_set`, `zone_mode`, `target_co2`, `filter_need_replace` |

### Sensors (per breezer)

`sensor.<breezer_name>_fan_speed_min` · `_fan_speed_current` · `_fan_speed_max` · `_mode` · `_heater_state` · `_swing_mode` · `_target_co2` · `_target_temperature` · `_temperature_in` · `_temperature_out`

### Sensors (per MagicAir)

`sensor.<magicair_name>_co2` · `_temperature` · `_humidity`

### Binary sensor (per breezer)

`binary_sensor.<breezer_name>_filter_needs_replacement` — `problem` class, `on` means the filter needs replacing.

---

## Services

### `neo_tion.set_zone`

Configure the zone attached to a breezer. Missing fields fall back to the last polled value.

``yaml
service: neo_tion.set_zone
target:
  entity_id: climate.flat_bedroom
data:
  mode: auto          # "auto" | "manual"
  target_co2: 800     # ppm, 400..2000
``
Behavior notes:

When switching the zone to auto, the cloud forces the breezer's gate to outdoor — this is a cloud-side side effect, not under integration control.

In auto mode the cloud controls fan speed according to CO₂; the integration displays the current speed but doesn't override it.

send() is verified by state after refresh; if the cloud didn't apply the change, one retry is performed.

neo_tion.set_breezer
Configure the breezer itself. Missing fields fall back to the last polled value.

yaml
service: neo_tion.set_breezer
target:
  entity_id: climate.flat_bedroom
data:
  speed: 2               # 0 = off (zeros min/max unless passed explicitly), 1..6 = on
  t_set: 22              # target temperature, °C, 10..30
  heater_enabled: true
  gate: 1                # 0=indoor, 1=mixed, 2=outdoor
  speed_min_set: 1       # auto-mode minimum speed, 0..6
  speed_max_set: 3       # auto-mode maximum speed, 0..6
Behavior notes:

Setting speed: 0 (or pressing OFF on the climate card) sends speed=0, speed_min_set=0, speed_max_set=0. This guarantees the cloud's auto algorithm cannot restart the fan when CO₂ exceeds the target. turn_on restores all three from the last known non-zero values.

Changing gate when the zone is auto first switches the zone to manual automatically (per tion spec).

speed is validated against the device's speed_limit before sending.

send() is verified by state after refresh; one retry on mismatch.

neo_tion.force_refresh
Re-poll the Tion cloud for all devices in this config entry.

yaml
service: neo_tion.force_refresh
target:
  entity_id: climate.flat_bedroom
Behavior note: the underlying cloud API does not support partial refresh — the get_data() call always returns the full account. A "targeted" refresh is not possible; the service description says so explicitly.

Polling behavior / API request count
Per poll cycle:

One get_data(force=True) call → one HTTP request (GET /location).

Per-device load(force=False) calls reuse the library's internal cache (no extra HTTP within min_update_interval_sec = 10).

Total: 1 HTTP request per poll cycle, regardless of device count.

At the default 120 s interval this is 30 requests per hour to the Tion cloud.

Changing the interval from the UI immediately updates the cadence — no restart, no reload.

Logging
To see every cloud request and response in DEBUG, add to configuration.yaml:

yaml
logger:
  logs:
    custom_components.neo_tion: debug
With custom_components.neo_tion at debug, the integration automatically raises the tion and urllib3.connectionpool loggers to DEBUG (unless you set them explicitly in configuration.yaml). This gives you the full picture:

CLOUD REQUEST: ... — what we're about to send

CLOUD RESPONSE: ... — how the cloud replied

Breezer '...' (guid): is_on=... speed=... — state after each poll

ACTION set_breezer ...: raw={...} changes={...} — what the user sent

CLOUD RESPONSE: breezer.send() for ... -> True (post-send={...}) — what the library object held at send() time

urllib3 lines — HTTP method, URL, status code, response size

Sample sequence on a set_breezer call:

text
ACTION set_breezer for 791bf1a7-...: raw={'speed': None, 't_set': 21, ...} changes={'t_set': 21, ...}
CLOUD REQUEST: breezer.send() for 791bf1a7-... with changes={'t_set': 21} (before={'t_set': 22.0})
POST /device/791bf1a7-.../mode HTTP/1.1 200 227
CLOUD RESPONSE: breezer.send() for 791bf1a7-... -> True (post-send={'t_set': 21})
CLOUD RESPONSE: get_data(force=True) -> True in 2.11s
BREEZER 'Bedroom' (791bf1a7-...): ... t_set=21.0 ...
Troubleshooting
"Invalid email or password"
The cloud rejected the credentials. The integration distinguishes auth from network failures by probing GET /location — if the cloud is reachable and returns 401, you get "Invalid email or password". If the cloud is unreachable, you get "Cannot connect to the Tion cloud. Check your network.".

"Cannot connect to the Tion cloud"
Network problem, timeout, or the Tion cloud is temporarily unavailable. Check your network — the integration will retry on the next poll cycle.

Integration stopped updating after password change
HA should show a re-authentication dialog automatically. If it didn't appear, open Settings → Devices & Services → Neo Tion → ⋮ → Re-authenticate.

After 3 consecutive failed polls the integration also initiates a re-auth prompt programmatically — in case the failure was auth-related but could not be classified.

"Device is unavailable" or sensors are missing
Check the DEBUG log for lines like Failed to load breezer <guid>: .... A single device failing does not stop the entire poll cycle — other devices continue updating. If a device consistently fails, its guid is likely not returned by the cloud anymore. Remove it from the account or reload the integration.

"Cannot assign attribute on non-namespace object" (old versions)
Fixed in 0.2.0 — internal autotest script moved to HA counter helpers.

Download diagnostics
Settings → Devices & Services → Neo Tion → ⋮ → Download diagnostics.

The download contains entry/coordinator summary and device state, filtered through an explicit whitelist — if the tion library ever includes a token or password inside a device dict, it will not leak into the file. Credentials (email / password) live only in entry.data and are excluded.

Limitations
Cloud-only. No local protocol. If the Tion cloud is down, the integration is down.

Undocumented API. The Tion cloud API is not publicly documented. Behavior may change without notice.

hvac_action semantics. hvac_action returns HEATING when heater_enabled=True, FAN otherwise, OFF when speed=0. It does not reflect whether the target temperature has actually been reached — the API does not publish that signal.

speed in auto mode is controlled by the cloud based on CO₂. The integration displays the current value but does not try to override it (that's what auto means).

t_set drift. After toggling heater_enabled the cloud sometimes adjusts t_set on its own (e.g. 24 → 22). Observed empirically; not under integration control.

gate forced to outdoor when switching the zone to auto. Cloud-side behavior.

speed=0 zeros speed_min_set / speed_max_set unless you pass them explicitly in the same set_breezer call. This is intentional: it guarantees the cloud won't restart the fan in auto mode when CO₂ is above the target.

Version history
0.2.0
Configurable polling interval (scan_interval, default 120, 0 disables) — changeable without reload via Configure

Re-authentication flow (async_step_reauth) + ConfigEntryAuthFailed classification via GET /location probe

Dynamic device discovery: new devices added to the account appear without reload; removed devices are cleaned up (entity registry + caches)

Per-device error isolation — one broken device no longer breaks the whole poll

External timeout (CLOUD_IO_TIMEOUT = 30 s) on all cloud I/O

asyncio.Lock serializing polling vs. service calls on shared live objects

device.load / zone.load / get_devices signature fallbacks (tolerance to minor tion drift)

Service calls verified by state after refresh + one retry on mismatch

is_on write removed (read-only in tion); all writes go through speed

speed / speed_min_set / speed_max_set support for 0 — auto mode can fully stop the fan; "turn off" zeros all three

turn_on restores previous non-zero speed + min + max (symmetric OFF → ON)

Honest force_refresh description (full account refresh, not targeted)

Diagnostics whitelist — devices filtered by explicit field set

current_temperature in climate now shows exhaust air temperature (t_out)

CLOUD REQUEST / CLOUD RESPONSE DEBUG logging with pre-send / post-send attribute state

All fixes accumulated from code-review passes (critical + high + medium severities)

0.1.x
Initial release: climate + sensors + binary_sensor, three services, basic polling

Removal
Settings → Devices & Services → Neo Tion → Delete. Removes all entities and devices created by the integration. The stored credentials (entry.data) are removed with the entry.

License
See LICENSE in the repository (if present).

text

---

## Что изменилось

| Файл | Изменение |
|---|---|
| `coordinator.py` | `_safe_attr` helper; В1 — все чтения полей breezer/magicair через `getattr`; `guid` — `continue` + warning при отсутствии; `_cleanup_stale(result)` — чистка `_devices` и `_last_nonzero_*` от пропавших guid |
| `README.md` | Новый. Честное описание запросов (1 HTTP на цикл), services, logging, troubleshooting, limitations, version history |

## Что НЕ трогалось

`climate.py`, `sensor.py`, `binary_sensor.py`, `config_flow.py`, `diagnostics.py`, `probe.py`, `const.py`, `__init__.py`, `manifest.json`, `services.yaml`, `strings.json`, `translations/*.json`, `scripts.yaml`, `hacs.json`.

## Проверка

1. `ruff check custom_components/neo_tion` — чисто.
2. Перезагрузить интеграцию.
3. **Тест 20/20** через `script.neo_tion_autotest` — должен пройти (в логе значения полей те же, что были — `_safe_attr` возвращает те же объекты, только через `getattr`).
4. **Сценарий удалённого устройства:** если раньше в аккаунте было 2 бризера и один удалили — после следующего поллинга в DEBUG-логе будет `Dropping _devices entries for disappeared guids: {'<guid>'}`, `Dropping _last_nonzero_* for disappeared guids: {'<guid>'}`, а в HA исчезнет сущность.
5. **Сценарий отсутствующего поля:** если в `tion` у бризера нет какого-то поля (`t_in` условно) — в `data` оно будет `None`, устройство продолжит работать. В логе будет виден полный BREEZER-лог с этим полем `None`, но не будет `Failed to load breezer`.
