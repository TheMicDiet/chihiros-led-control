# Migrating to v2.0

Version 2.0 removes Home Assistant entity-based schedule/curve draft editors across all device families, removes the `time` platform, consolidates overlapping services, and adopts native Home Assistant `target` selectors on all 20 remaining services.

## Upgrade summary

- **Your saved data is preserved.** Existing saved schedules, dosing daily/lifetime totals, container levels, calibration timestamps, and linked master/slave relationships stay in Home Assistant storage.
- **Obsolete entities are removed automatically.** On first startup after upgrading, the integration removes superseded draft-editor entities from the Home Assistant entity registry. You do not need to delete them manually.
- **What you need to update:** Only automations, scripts, templates, or custom dashboards that referenced removed draft entities, removed/merged services, or the old `saved_schedule.days` attribute on dosing pumps.
- **Removing a device entry now cleans up all of its storage.** Removing a dosing pump or magnetic stirrer config entry now deletes its dosing totals, programming, calibration, and legacy container store files.

## Removed schedule & curve draft entities

The Home Assistant `time` platform has been removed. All schedule and custom-curve editing now happens in the [Chihiros dashboard card](dashboard-card.md) or via the family schedule services.

### Heaters (`DYHET`, `DYH1T`)

- **Removed (16 entities):** `button.*_heater_schedule_save`, `time.*_heater_scene_1..5_start`, `time.*_heater_scene_1..5_end`, and `number.*_heater_scene_1..5_temperature`.
- **Replacement:** Edit scenes in the dashboard card or call `chihiros.set_heater_schedule` (pass `periods: []` to clear).
- **Attribute changes:** `saved_heater_schedule` moved from `button.*_heater_schedule_save` to `select.*_heater_mode`. The `schedule_dirty` attribute was removed.

### Lights (LEDs)

- **Removed (13 entities):** `time.*_light_on_time`, `time.*_light_off_time`, `number.*_light_brightness`, `number.*_light_ramp_minutes`, `button.*_light_schedule_apply`, `select.*_light_curve_channel`, `select.*_light_curve_point`, `number.*_light_curve_minutes`, `number.*_light_curve_level`, `button.*_light_curve_add`, `button.*_light_curve_remove`, `button.*_light_curve_restore`, and `button.*_light_curve_apply`.
- **Removed (2 draft services):** `chihiros.update_light_draft` and `chihiros.update_light_curve_draft`.
- **Replacement:** Edit periods or curves in the dashboard card or call `chihiros.set_schedule` / `chihiros.set_auto_curve`.
- **Saved state:** `switch.*_auto_mode` exposes `saved_kind`, `saved_periods`, `saved_curve`, and `saved_point_count`. The **Last sent by HA** sensor is unchanged.

### Dosing pumps (`DYDOSE`, `DYDOSED`, `DYTDOS`, `DYNDOS`)

- **Removed (19 entities per channel):** `button.*_schedule_save`, `select.*_schedule_type`, `select.*_schedule_days`, `time.*_dose_time`, `number.*_daily_dose`, `number.*_hourly_minute`, `time.*_timer_1..4_time`, `number.*_timer_1..4_ml`, `time.*_window_1..2_start`, `time.*_window_1..2_end`, and `number.*_window_1..2_count`.
- **Replacement:** Edit schedules in the dashboard card or call `chihiros.set_dosing_schedule`.
- **Attribute changes on `switch.*_dosing_pump_N_schedule`:**
  - `saved_schedule.days` (weekday string) is replaced by `saved_schedule.frequency` (Monday-first 7-bit bitmask: Monday = `0x40`, Tuesday = `0x20`, Wednesday = `0x10`, Thursday = `0x08`, Friday = `0x04`, Saturday = `0x02`, Sunday = `0x01`, every day = `0x7F`).
  - `schedule_dirty` was removed.
- **Label change:** The container size entity label dropped its `e) ` prefix (`e) container size` → `container size`). Its unique ID is unchanged.

### CO₂ controllers (`DYCO2`, `DYPCO2`, `DYAPRCO2`)

- **Removed:** Per-window entities (`time.*_co2_start*`, `time.*_co2_end*`, `switch.*_co2_schedule_2..5`) and the classic CO₂ **Configure → Add schedule / Remove schedule** options-flow steps.
- **Replacement:** Classic CO₂ controllers now expose a single `switch.*_co2_schedule` (always present, even when no periods are configured). Its attributes include:
  - `periods`: sorted list of `{row_id, start, end, enabled}` dicts.
  - `needs_recovery`: boolean indicating whether an interrupted write needs clearing.
  - `override_until` / `override_on`: active temporary override metadata on `DYAPRCO2`.
- Turning `switch.*_co2_schedule` on or off enables or disables all saved windows together (and turning it on resends enabled windows). Edit individual periods via the dashboard card or `chihiros.set_co2_schedule`.
- Linked CO₂ controllers (`DYNCO2`, `DYNSCO2`) continue to use `switch.*_co2_manual`, the Configure master-light flow, and the linked CO₂ services.

## Service changes & native `target`

All 20 v2.0 services now declare a native Home Assistant `target` selector for `chihiros` devices (`target: { device_id: ... }`). Existing YAML calls that pass `device_id`, `entry_id`, or `address` inside `data:` still work, and they can still be omitted when only one Chihiros device is configured. Targeting more than one device in a single call is rejected.

| Removed / merged service | v2.0 replacement |
| --- | --- |
| `chihiros.update_light_draft` | Dashboard card or `chihiros.set_schedule` |
| `chihiros.update_light_curve_draft` | Dashboard card or `chihiros.set_auto_curve` |
| `chihiros.add_schedule` | `chihiros.set_schedule` (send the full `periods` list) |
| `chihiros.remove_schedule` | `chihiros.set_schedule` (send the remaining `periods` list) |
| `chihiros.reset_schedule` | `chihiros.set_schedule` with `periods: []` |
| `chihiros.co2_temporary_override` | `chihiros.co2_override` (`mode: "on"` or `"off"`, `minutes`, optional `seconds`) |
| `chihiros.co2_cancel_override` | `chihiros.co2_override` (`mode: cancel`) |
| `chihiros.co2_set_manual` | `switch.turn_on` / `switch.turn_off` on `switch.*_co2_manual` |
| `chihiros.set_container_remaining` | `number.set_value` on `number.*_dosing_pump_N_container_remaining` |

### Before / after YAML examples

#### Clearing or replacing a light schedule

Before:

```yaml
action: chihiros.reset_schedule
data:
  address: "AA:BB:CC:DD:EE:FF"
```

After:

```yaml
action: chihiros.set_schedule
target:
  device_id: YOUR_LIGHT_DEVICE_ID
data:
  periods: []
```

To replace instead of clearing (replacing `chihiros.add_schedule` / `chihiros.remove_schedule`), pass the full desired `periods` list to `chihiros.set_schedule`.

#### Setting or clearing a heater schedule

Before: writing `time.*_heater_scene_1_{start,end}`, `number.*_heater_scene_1_temperature`, then pressing `button.*_heater_schedule_save`.

After:

```yaml
action: chihiros.set_heater_schedule
target:
  device_id: YOUR_HEATER_DEVICE_ID
data:
  periods:
    - start: "08:00"
      end: "20:00"
      temperature_c: 26.0
```

Pass `periods: []` to clear all scenes and select Auto mode.

#### Setting a CO₂ schedule

Before: turning off `switch.*_co2_schedule`, calling `time.set_value` on `time.*_co2_start_time` / `time.*_co2_end_time`, and turning the switch back on.

After:

```yaml
action: chihiros.set_co2_schedule
target:
  device_id: YOUR_CO2_DEVICE_ID
data:
  expected:
    - {row_id: 1, start: "09:00", end: "17:00", enabled: true}
  periods:
    - {row_id: 1, start: "12:30", end: "19:00", enabled: true}
```

#### APRO CO₂ temporary override & cancel

Quote `"on"` and `"off"` in YAML so they are parsed as strings rather than booleans.

Before:

```yaml
action: chihiros.co2_temporary_override
data:
  device_id: YOUR_CO2_DEVICE_ID
  minutes: 30
  on: true
```

```yaml
action: chihiros.co2_cancel_override
data:
  device_id: YOUR_CO2_DEVICE_ID
```

After:

```yaml
action: chihiros.co2_override
target:
  device_id: YOUR_CO2_DEVICE_ID
data:
  mode: "on"
  minutes: 30
```

```yaml
action: chihiros.co2_override
target:
  device_id: YOUR_CO2_DEVICE_ID
data:
  mode: cancel
```

#### Linked CO₂ manual switch (`DYNCO2` / `DYNSCO2`)

Before:

```yaml
action: chihiros.co2_set_manual
data:
  device_id: YOUR_CO2_DEVICE_ID
  on: true
```

After:

```yaml
action: switch.turn_on
target:
  entity_id: switch.chihiros_co2_co2_manual
```

#### Dosing pump container remaining

Before:

```yaml
action: chihiros.set_container_remaining
data:
  device_id: YOUR_PUMP_DEVICE_ID
  pump: 1
  ml: 320
```

After:

```yaml
action: number.set_value
target:
  entity_id: number.chihiros_dosing_pump_1_container_remaining
data:
  value: 320
```

## Dashboard card & contributor notes

- **Card-local drafts:** Unsaved schedule and curve edits now stay inside the Chihiros dashboard card until you save them; reloading the browser page discards unsaved edits. After upgrading, hard-refresh your browser or clear the companion app cache if an older card bundle is still loaded.
- **Repository layout (contributors & package users):** The reusable Python library, `chihirosctl` CLI, and scripted BLE harness now live directly at `custom_components/chihiros/lib/chihiros_led_control/` (the separate `src/` and `vendor/` copies were removed). `chihirosctl` CLI commands are unchanged.
