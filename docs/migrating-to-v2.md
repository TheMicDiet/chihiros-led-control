# Migrating to v2.0

Version 2.0 removes entity-based schedule/curve draft editors and the `time` platform, moves schedule editing into the [dashboard card](dashboard-card.md) and family schedule services, and consolidates services from 26 to 20.

## Upgrade summary

- **Saved data is preserved:** Saved schedules, dosing totals, container levels, calibration timestamps, and master/slave links stay in Home Assistant storage.
- **Automatic cleanup:** On first startup, obsolete draft-editor entities are removed from the entity registry automatically.
- **What to update:** Automations, scripts, templates, or dashboards referencing removed draft entities, removed/merged services, or dosing `saved_schedule.days`.
- **Entry removal cleanup:** Removing a dosing pump or magnetic stirrer config entry now deletes its dosing totals, programming, calibration, and legacy container store files.

## Removed entities & attribute changes

The `time` platform has been removed across all families.

| Family | Removed entities | Replacement & attribute changes |
| --- | --- | --- |
| **Heaters** (`DYHET`, `DYH1T`) | 16 entities: `button.*_heater_schedule_save`, `time.*_heater_scene_1..5_{start,end}`, `number.*_heater_scene_1..5_temperature` | Dashboard card or `chihiros.set_heater_schedule` (`periods: []` clears). `saved_heater_schedule` moved to `select.*_heater_mode`; `schedule_dirty` removed. |
| **Lights** (LEDs) | 13 entities: `time.*_light_{on,off}_time`, `number.*_light_{brightness,ramp_minutes}`, `button.*_light_schedule_apply`, `select.*_light_curve_{channel,point}`, `number.*_light_curve_{minutes,level}`, `button.*_light_curve_{add,remove,restore,apply}` | Dashboard card or `chihiros.set_schedule` / `chihiros.set_auto_curve`. `switch.*_auto_mode` exposes `saved_kind`, `saved_periods`, `saved_curve`, and `saved_point_count`. |
| **Dosing pumps** (`DYDOSE`, `DYDOSED`, `DYTDOS`, `DYNDOS`) | 19/channel: `button.*_schedule_save`, `select.*_schedule_{type,days}`, `time.*_dose_time`, `number.*_{daily_dose,hourly_minute}`, `time.*_timer_1..4_time`, `number.*_timer_1..4_ml`, `time.*_window_1..2_{start,end}`, `number.*_window_1..2_count` | Dashboard card or `chihiros.set_dosing_schedule`. On `switch.*_dosing_pump_N_schedule`, `saved_schedule.days` is replaced by Monday-first 7-bit `frequency` (`0x40` Mon … `0x01` Sun, `0x7F` everyday); `schedule_dirty` removed. Label `e) container size` → `container size` (unique ID unchanged). |
| **Classic CO₂** (`DYCO2`, `DYPCO2`, `DYAPRCO2`) | Per-window `time.*_co2_start*`, `time.*_co2_end*`, `switch.*_co2_schedule_2..5`, and **Configure → Add/Remove schedule** options steps | Single `switch.*_co2_schedule` (always present) with `periods` (`{row_id, start, end, enabled}`), `needs_recovery`, and APRO `override_until` / `override_on`. Edit via card or `chihiros.set_co2_schedule`. Linked `DYNCO2` / `DYNSCO2` keep `switch.*_co2_manual` and Configure flow. |

## Service changes

All 20 services use a `device_id` selector inside `data` (Hassfest forbids device-filtered `target` blocks). Programmatic callers may also pass `entry_id`, `address`, or a single-device `target: { device_id: ... }`, or omit them when only one Chihiros device exists. Multi-device targets are rejected.

| Removed / merged service | v2.0 replacement |
| --- | --- |
| `chihiros.update_light_draft` | Dashboard card or `chihiros.set_schedule` |
| `chihiros.update_light_curve_draft` | Dashboard card or `chihiros.set_auto_curve` |
| `chihiros.add_schedule` | `chihiros.set_schedule` (send full `periods` list) |
| `chihiros.remove_schedule` | `chihiros.set_schedule` (send remaining `periods` list) |
| `chihiros.reset_schedule` | `chihiros.set_schedule` with `periods: []` |
| `chihiros.co2_temporary_override` | `chihiros.co2_override` (`mode: "on"` or `"off"`, `minutes`, optional `seconds`) |
| `chihiros.co2_cancel_override` | `chihiros.co2_override` (`mode: cancel`) |
| `chihiros.co2_set_manual` | `switch.turn_on` / `switch.turn_off` on `switch.*_co2_manual` |
| `chihiros.set_container_remaining` | `number.set_value` on `number.*_dosing_pump_N_container_remaining` |

### Key YAML updates

Clear/replace a light schedule (replaces `add_schedule`, `remove_schedule`, `reset_schedule`):

```yaml
action: chihiros.set_schedule
data:
  device_id: YOUR_LIGHT_DEVICE_ID
  periods: [] # or full list of desired periods
```

Set/clear a heater schedule (replaces heater draft entities + `button.*_heater_schedule_save`):

```yaml
action: chihiros.set_heater_schedule
data:
  device_id: YOUR_HEATER_DEVICE_ID
  periods:
    - {start: "08:00", end: "20:00", temperature_c: 26.0} # [] clears & selects Auto
```

Set a CO₂ schedule (replaces per-window `time.set_value` calls):

```yaml
action: chihiros.set_co2_schedule
data:
  device_id: YOUR_CO2_DEVICE_ID
  expected:
    - {row_id: 1, start: "09:00", end: "17:00", enabled: true}
  periods:
    - {row_id: 1, start: "12:30", end: "19:00", enabled: true}
```

APRO CO₂ override & cancel (quote `"on"` / `"off"` so YAML parses them as strings):

```yaml
action: chihiros.co2_override
data:
  device_id: YOUR_CO2_DEVICE_ID
  mode: "on" # or "off", or cancel (omit minutes)
  minutes: 30
```

Native entity replacements:

```yaml
# Linked CO₂ manual switch (replaces chihiros.co2_set_manual)
action: switch.turn_on
target:
  entity_id: switch.chihiros_co2_co2_manual

# Container remaining (replaces chihiros.set_container_remaining)
action: number.set_value
target:
  entity_id: number.chihiros_dosing_pump_1_container_remaining
data:
  value: 320
```

## Card & contributor notes

- **Card-local drafts:** Unsaved edits stay in the browser session and are discarded on reload. Hard-refresh your browser or clear the companion app cache if an old card bundle remains cached.
- **Repository layout:** The Python library, `chihirosctl` CLI, and scripted BLE harness now live at `custom_components/chihiros/lib/chihiros_led_control/` (`src/` and `vendor/` were removed). CLI commands are unchanged.
