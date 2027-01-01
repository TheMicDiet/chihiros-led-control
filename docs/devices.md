# Devices in Home Assistant

[Install](../README.md#home-assistant) · [Dashboard card](dashboard-card.md) · [CLI](cli.md) · [Migrating to v2.0](migrating-to-v2.md)

[Lights](#lights) · [Dosing pumps](#dosing-pumps) · [Magnetic stirrers](#magnetic-stirrers) · [Heaters](#heaters) · [CO₂ controllers](#co2-controllers) · [Cooling fans](#cooling-fans)

All `chihiros.*` services accept a `device_id` selector inside `data` (or a `target`), `entry_id`, or `address`. Except for `set_led_levels`—which also accepts `entity_id` and always requires an explicit target—the selector can be omitted when only one Chihiros device is configured.

## Lights

- **Schedule switch (`switch.*_schedule`, or `switch.*_auto_mode` on older installs):** Runs the program stored on the lamp; off selects manual mode. Exposes `saved_kind`, `saved_periods`, `saved_curve`, and `saved_point_count` for the last program HA successfully sent.
- **Sensors:** **Reported schedule** shows lamp readback. **Last sent by HA** records the last completed write and stays readable offline. Neither shows drafts, live mode, or vendor-app changes.
- **Edit schedules:** Use the [lamp card](dashboard-card.md#lamp) or `chihiros.set_schedule` / `chihiros.set_auto_curve`. Models with weekday support allow at most one period per day; both sunrise and sunset ramps must fit inside the period.
- **Custom curves:** Draft points (0–2880 min) stay local to the card until saved and are discarded on reload. SeaLed controllers use exact minutes; BleLed and NewBleLed round to the nearest 30 minutes.
- **Temporary light:** Sets all channels to a fixed brightness for 1–120 min. Turn on **Schedule** or set all manual channels from HA first so it knows what to restore. Deadlines survive restarts; a failed restore sets `error` and retries after 1 min (or switch off to retry).
- **Acclimatization:** Ramps a HA-saved scene schedule from a starting percentage over 1–12 weeks (checked at local midnight and restart). Temporary light pauses it. Manual commands, mode changes, or full schedule replacements cancel both Temporary light and Acclimatization. Switching to Manual leaves the reduced program on the lamp. On error, check `error` and call `switch.turn_on` to retry.

### Light actions

- `chihiros.set_led_levels`: Set an exact manual blend on a power-limited lamp. Pass `device_id` and `levels` in RGB or RGBW order, for example `[68, 120, 100, 100]` on WRGB II Pro 120. Unsafe blends are rejected.

- `chihiros.set_schedule`: Replaces the entire schedule (at most one period per weekday) and turns **Schedule** on. Pass `periods: []` to clear (`saved_kind: "cleared"`) without switching **Schedule** on (requires Temporary light to be off).
- `chihiros.set_auto_curve`: Replaces the stored auto curve (`0x5A/0x06` format: channel ID → `[minutes, level]` percentage pairs; requires ≥1 point) and selects custom-curve mode.
- `chihiros.reset_auto_curve`: Clears custom-curve points without clearing lighting periods or changing the active mode. End Temporary light before running this action.

```yaml
action: chihiros.set_schedule
data:
  device_id: YOUR_LIGHT_DEVICE_ID
  periods:
    - start: "08:00"
      end: "12:00"
      levels: {red: 40, green: 35, blue: 50, white: 60}
      ramp_up_minutes: 30
      weekdays: [monday, tuesday]
    - start: "09:00"
      end: "17:00"
      brightness: 55
      weekdays: [wednesday, thursday]
```

### Limits & state notes

- **Units:** Native HA brightness uses `0..255`. On power-limited lamps, 100% still means raw 100; card sliders, schedules and curves also accept higher levels up to the channel limit. Other lamps scale `0..100` percentages to their channel maxima (e.g. `DYRGBV`: `[115, 130, 200]`). The library and CLI take raw model units.
- **Manual transitions:** Reconnecting or retrying sends only the requested levels, never temporary zeroes. The driver lowers known levels first and prioritizes channels with the highest maximum power when levels are unknown. The lamp has no level readback. The final blend is checked, but intermediate power can exceed the budget on cold starts or if another controller changed the lamp. An interrupted write can leave that blend in place.
- **Power limits:** Native HA brightness scales the mix proportionally if needed. Exact manual levels, scenes and curves are checked without changing other channels. A complete blend can slightly exceed nominal watts if the app's rounded slider limit allows one channel to reach its requested level with the others held fixed. For example, `[140, 137, 2, 0]` on WRGB II Pro 120 displays 140 W and is accepted. Curves are checked every minute, including the fade across midnight.
- **VIVID III:** The lamp reports whether a fan is connected, independently of its speed. Estimated power uses the app's 110 W display until a connected fan is reported, then the 180 W display. This changes the displayed watts, not the allowed channel levels. The estimated power sensor's `fan_present` attribute is unknown until reported.
- **Estimated power:** Based on the last known manual blend or the schedule HA successfully sent, not a meter reading. In Schedule mode HA estimates the current blend every minute using local time, including fades, custom curves and acclimatization. Outside a known lighting period it shows 0 W. Unknown or partially written programs show no estimate. Changes made in the vendor app aren't detected.
- **Curve uploads:** Curve points are checked across the full 24-hour cycle and sent in caller order unless an interrupted upload could exceed the model's power limit. In that case, lower levels are sent first.
- **Scene encoding:** End time `00:00` encodes as `23:59`. Known firmware below 20 rejects scene replacement; custom curves remain separate.
- **Lite controllers:** Everyday schedules only. In **Configure → Automatic sync**, `off` disables background sync, `clock` syncs only the RTC, and `full` ("Clock and schedule") also re-sends confirmed Home Assistant settings. Configure daily sync (default `03:17`) and startup/reconnect triggers (default minimum outage `2` minutes) independently; a newer lamp command supersedes a pending schedule retry. Non-Lite LEDs offer only `off` and `clock`, without rewriting stored schedules.
- **Restart state:** `switch.*_schedule` (or `switch.*_auto_mode` on older installs) restores the last successful HA mode command without sending it, or shows `unknown` if none exists or a failed write may have changed mode. VIVID III **Temperature Protection** and **Indicator LED** restore last known values as assumptions.
- **VIVID III fan:** Restarting or reloading never sends Auto or the fan temperatures to the lamp. Use `chihiros.set_vivid_fan_thresholds` to set `start_c` and `stop_c` together (whole degrees, 15–60 °C, start at least 2 °C above stop). Restored readings are for display, not live feedback.

## Dosing pumps

> [!WARNING]
> **Upgrading a DYDOSE-8 previously programmed by HA or the CLI?** Disable its channels before connecting. See [Legacy DYDOSE / DYDOSED notes](#legacy-dydose--dydosed-notes).

- **Channels & manual dosing:** All dosing pumps (`DYDOSE`, `DYDOSED`, `DYTDOS`, `DYNDOS`) expose 2 or 4 channels (configurable under **Configure**). Each channel has a manual dose button and dose-volume setting that run even when the schedule is paused.
- **Calibration:** Open a channel's settings in the [dosing pump card](dashboard-card.md#dosing-pump), then select **Maintenance → Calibrate pump**. The popup wizard guides administrators through a 5 s timed run, the measured volume in mL (nearest 0.05 mL), and a 4 mL verification dose. Closing the wizard does not undo steps that already ran. The standalone **Calibrate pump** entity still creates a repair under **Settings → System → Repairs**. On legacy pumps the test dose increments lifetime total, not `dosed today`. Calibration frames mirror verbatim to linked stirrers.

```yaml
action: chihiros.dose_ml
data:
  device_id: YOUR_PUMP_DEVICE_ID
  pump: 1
  ml: 2.5
```

### Schedules

Edit schedules in the [dashboard card](dashboard-card.md#dosing-pump) or call `chihiros.set_dosing_schedule`. Saving sends the program to the pump and any linked stirrers without enabling a paused channel. When interrupt compensation is unknown, choose it explicitly in the card or supply `compensate: true` or `compensate: false` to the action. Omitting the field preserves the recorded value.

| Type | Settings |
| --- | --- |
| Single | One dose time and daily volume |
| 24 hours | Daily volume divided into 24 hourly doses at a chosen minute |
| Timer | Up to 4 fixed time/volume slots in the card (more via service) |
| Custom | Up to 2 same-day windows (≥30 min each) splitting daily volume equally |

- **Validation:** ≥0.2 mL per dose, ≤24 doses/day, windows ≥30 min.
- **Precision:** Manual doses round to the nearest 0.1 mL. Scheduled volumes are truncated to tenths; `daily_ml` is limited to 6553.4 mL because the next value means “unspecified”. For hourly programs, check the per-dose preview before saving: 7 mL/day produces 24 slots of 0.2 mL, not 0.29 mL.
- **Saved attribute:** `saved_schedule` on `switch.*_pump_N_schedule` uses a Monday-first 7-bit `frequency` mask (`0x40` Mon … `0x01` Sun, `0x7F` everyday).
- **Channel actions:** Also supports `chihiros.reset_dosing_channel`, `chihiros.reset_total_dosed` (zeroes lifetime counter), `chihiros.set_dosing_channel_color` (`DYTDOSE` color index), and `chihiros.set_volume_alert` (low-container alert).
- **First-of-day latch:** With `daily_ml`, `set_dosing_schedule` queries today's counter, waits 700 ms, and sends `first_setting: true` if cached today is zero (slot-only edits skip this). On DYDOSE-8, `false` inhibits scheduled doses through the next midnight slot. Pass `first_setting` in YAML (or `--first-setting` / `--not-first-setting` in CLI) to bypass the query.

### Counters & containers

HA polls the pump at setup and every 5 minutes.

- **Dosed today:** Pump counter when available, else HA estimate (`source`: `pump` or `home_assistant`).
- **Dosed in total:** Pump lifetime `total_increasing` sensor (stays `unknown` until first read; cached across outages).
- **Estimated dose total:** HA's separate estimate (catches up to 2 days after restart).
- **Diagnostics:** `HA manual doses today`, `HA manual dose total`, `HA manual dose cycles` (local only, available offline), `last calibration` (`unknown` if never calibrated), and legacy `Pump N schedule mode` (`single`, `auto`, `timer`, `free`, or `inactive`).
- **Containers:** Set **Container size** (first value marks full), press **Container refilled**, or set **Container remaining** (`percent`, `refilled` attributes). **Container lasts** uses the schedule's average daily volume, or usage since refill (≥1 day). Consumption uses the pump lifetime counter (resetting baseline on drop/refill) or HA estimates when unavailable.

```yaml
action: number.set_value
target:
  entity_id: number.chihiros_pump_1_container_remaining
data:
  value: 320
```

### Legacy DYDOSE / DYDOSED notes

- **Monday-first weekday migration:** The library uses Monday-first clock sync and masks matching My Chihiros 2.8.59 (`0x40` Mon, `0x01` Sun, `0x7F` everyday). Even a status check syncs the clock without rewriting old Sunday-first masks, which can run on the wrong day. There is no automatic migration: disable channels first, reprogram with `daily_ml` and named `weekdays`, and verify with water.
- **Disabling & resuming:** `chihiros.set_channel_active` disables a channel by clearing its time slots (leaving mask and daily volume intact). A full HA save in Monday-first order is required before HA can enable, edit active slots, or mirror an active legacy channel.
- **Interrupted programming:** On any pump model, replace uncertain programming with `chihiros.set_dosing_schedule` including `daily_ml`, `active`, and `compensate`. The dashboard lets you review your existing draft and choose the unknown settings again before saving.
- **Interrupt compensation:** `chihiros.set_channel_active` sends `enable` and `compensate` together. Supply both if the other setting is unknown. Updating only compensation preserves the recorded activation state. When compensation is unknown, `set_dosing_schedule` requires `compensate` explicitly.
- **24-slot & rounding limits:** Auto divides daily volume by 24; free mode divides by total dose count, spacing doses by `floor((end − start) / (count − 1))`. Both truncate each dose down to 0.1 mL (e.g. 5 mL ÷ 24 = 24 × 0.2 mL = 4.8 mL). See [legacy firmware limits](protocol.md#legacy-dydose--dydosed-firmware).

## Magnetic stirrers

- **Controls (`DYMIXR`):** Configure 2 or 4 channels, each with a manual switch (state reflects the last command, not actual motion), custom name, speed, and pre-run.
- **Interrupted stop or speed change:** Check the motor and stop it explicitly if needed. Changing speed will not restart it until you successfully start it again.
- **Speed and pre-run:** The stirrer does not report these values. Set both in **Settings** or call `chihiros.set_stirrer_settings` with `channel` (1–4), `speed` (0–20) and `pre_seconds` (0–999). Once the pair is known, you can change either number separately.

### Timer schedules

Set speed and pre-run for each channel before saving timers or unlinking a pump that will restore those timers. Use `pre_seconds: 0` for no pre-run. Home Assistant remembers both settings even if a number entity is disabled.

On an unlinked stirrer, use **Settings → Timer schedule** or `chihiros.set_stir_schedule`. Run times are in seconds (1–999 s, encoded with the vendor app's 0.6 mL/s equivalence), validated against the app's 1-minute buffer overlap rule (including pre-run seconds), and always use `first_setting: true` (rejects `false`). Use `chihiros.reset_stir_channel` to clear a channel's programming on the device and in Home Assistant.

**Breaking change:** Replace `minutes` with `seconds` in `set_stir_schedule` automations and templates reading `saved_stir_schedule`. The old field is no longer accepted. Keep the same number to reproduce the previous device command. For an intended five-minute run, use `seconds: 300` instead. Run time plus pre-run must not exceed 999 seconds. Changing pre-run also checks saved timers for overlaps.

```yaml
action: chihiros.set_stir_schedule
data:
  device_id: YOUR_STIRRER_DEVICE_ID
  channel: 1
  weekdays: [everyday]
  points:
    - {start: "08:00", seconds: 60}
    - {start: "20:00", seconds: 30}
```

### Link a stirrer to a pump

Linking is persisted HA bookkeeping (no BLE pairing frame exists). Set it via **Configure → Master pump**, the card, or `chihiros.set_stirrer_master`. Allow ~30 s after linking for pre-run fields to appear.

- `chihiros.set_stirrer_master`: Link a pump (replays its saved schedule) or omit master fields to unlink (restores saved standalone timers and clears other channels).
- `chihiros.mirror_stirrer`: Replay the pump's recorded program on demand. Missing daily settings and unknown dose delay are not sent. Use `delay` to explicitly override dose delay. Both this action and `chihiros.sync_device` with `scope: full` on a linked stirrer require administrator access.
- **Automatic mirroring:** `set_dosing_schedule` (supply `daily_ml` with `weekdays`/`frequency`), `set_channel_active`, `dose_ml` (acts as immediate stir), and `reset_dosing_channel` replay to linked stirrers.
- **Stir-before-dose timing:** Devices share clocks without coordination. Use **Pre-run** (seconds before each point) and/or `chihiros.set_dose_delay` (pump wait before dosing); at defaults both act together.

```yaml
action: chihiros.set_stirrer_master
data:
  device_id: YOUR_STIRRER_DEVICE_ID
  master_address: "11:22:33:44:55:66"
  mirror: false
```

```yaml
action: chihiros.set_dosing_schedule
data:
  device_id: YOUR_PUMP_DEVICE_ID
  channel: 1
  compensate: false # Choose according to the intended pump behavior.
  mode: timer
  daily_ml: 3.5
  weekdays: [everyday]
  points:
    - {start: "08:00", ml: 2.5}
    - {start: "20:00", ml: 1.0}
```

## Heaters

### Controls & sensors

| Entity (`DYHET` / `DYH1T`) | Behavior |
| --- | --- |
| **Target temperature** (number, °C) | Shared target (optimistic, restored). Writing switches to Manual. |
| **Power** (number, W, 10 W steps) | Configured power; readback overrides written/restored values. Writing switches to Manual. |
| **Configured power** (sensor, W) | Last device-reported configured power (`unknown` until reported). |
| **Mode** (select) | `manual` (fixed target) or `auto` (stored schedule). Exposes `saved_heater_schedule` (`start`, `end`, `temperature_c`). |
| **Automatic power increase** (switch) | Lets firmware raise configured wattage in either mode (not an on/off switch). |
| **Protection temperature** (number, °C) | Unknown until set in HA. The heater does not report this limit. Reconfirm older settings, which could show a default of 37 °C. |
| **Calibration temperature** (number, °C) | Reference thermometer reading for sensor calibration. |
| **Backlight** (switch) | Always on/off (`unknown` while scheduled via `chihiros.set_heater_backlight_schedule` or library/CLI `backlight-schedule`). Exposes `backlight_schedule`. |
| **Temperature unit** (select) | Device display only; HA uses your instance unit system. |
| **Water temperature / Measured power / Heating runtime / Alarms** (sensors) | Device-pushed readings. Measured power is actual draw, distinct from configured power. |
| **Reset runtime** (button) | Zeroes cleaning-runtime counter (app warns past ~1944 h). |

### Schedules & state

- **Edit schedule:** Use the [heater card](dashboard-card.md#heater) or `chihiros.set_heater_schedule` (up to 5 non-overlapping scenes; `periods: []` clears and selects Auto).
- **Auto defaults:** Use `chihiros.set_heater_auto_defaults` with `temperature_c` (10–35 °C) and `power_watts` (0–2000 W, 10 W steps) to set both without switching modes. Only omit a known value. Before replacing a schedule, make sure both settings are known.
- **Backlight schedule:** `chihiros.set_heater_backlight_schedule` writes `0xA5/0x38` with `start`, `end`, and `weekdays` or `frequency` (1–127), sets `switch.*_heater_backlight` to `unknown`, and persists across restarts without re-sending BLE. Turning the backlight switch on or off clears the schedule.
- **Restart state:** Mode restores the last successful HA command as assumed (`unknown` until commanded or after an ambiguous failure). `saved_heater_schedule` is `[]` when cleared, or unknown if missing/interrupted. Write-only settings (**Automatic power increase**, **Backlight**, **Temperature unit**) restore as assumed (switches default off, unit `unknown`).
- **Alarms:** `ok` when clear; otherwise lists `insufficient_water`, `power_too_low`, `water_overheat`, `needs_cleaning`, `exceeds_protection_temperature`, `heating_failure`, `sensor_failure`.

```yaml
action: chihiros.set_heater_schedule
data:
  device_id: YOUR_HEATER_DEVICE_ID
  periods:
    - start: "08:00"
      end: "20:00"
      temperature_c: 26.0
```

## CO2 controllers

### Classic daily schedules (`DYCO2`, `DYPCO2`, `DYAPRCO2`)

- **Single switch:** `switch.*_co2_schedule` is always present and exposes `periods` (sorted `{row_id, start, end, enabled}`), `needs_recovery`, and APRO `override_until` / `override_on`.
- **Toggling:** Turns all saved windows on or off together without forgetting their times; turning on resends enabled windows.
- **Limits:** Up to 5 same-day everyday windows (including disabled ones). Enabled windows cannot overlap or share an endpoint. Existing schedules above 5 keep their times (if >5 enabled, HA clears the controller and disables all).
- **Replacing via service:** `chihiros.set_co2_schedule` checks `expected` against all saved periods (including disabled ones) to reject stale edits. Keep `row_id` to update, omit `row_id` to add, drop an existing `row_id` to remove (`periods: []` clears all). Editing only disabled periods is local.

```yaml
action: chihiros.set_co2_schedule
data:
  device_id: YOUR_CO2_DEVICE_ID
  expected:
    - {row_id: 1, start: "09:00", end: "17:00", enabled: true}
  periods:
    - {row_id: 1, start: "08:00", end: "12:00", enabled: true}
    - {start: "15:00", end: "20:00", enabled: true}
```

- **APRO temporary override (`DYAPRCO2`):** 1–180 min via `chihiros.co2_override`. Quote `"on"` and `"off"` in YAML so they stay strings.

```yaml
action: chihiros.co2_override
data:
  device_id: YOUR_CO2_DEVICE_ID
  mode: "on" # or "off" / cancel
  minutes: 30
```

### Linked CO2 controllers (`DYNCO2`, `DYNSCO2`)

Follow a linked master Chihiros light instead of classic daily windows:

- `switch.*_co2_manual`: Manual CO₂ output (`switch.turn_on` / `switch.turn_off`).
- Link/unlink via **Configure**, the dashboard card, or `chihiros.set_co2_master`.
- `chihiros.sync_co2_from_master`: Replay the linked light's saved schedule (shifted by delay offset).
- Matching My Chihiros, offsets wrap start and end times modulo 24 hours without rotating the weekday mask. After an interrupted sync, check the valve and sync again or unlink to cancel any periods that may have been installed.
- `chihiros.co2_set_linked_scene`: Write or cancel a linked scene directly.

### Schedule recovery

- Controllers do not report valve position or stored schedules; HA remembers windows while offline.
- Automatic sync is **off by default** so Home Assistant never overwrites My Chihiros app changes. Enable it per device via **Configure → Automatic sync** (`off`/`clock` on flash-backed devices including dosing pumps, `DYCO2`, and linked `DYNCO2`/`DYNSCO2`; `off`/`clock`/`full` on volatile-RAM `DYPCO2`, `DYAPRCO2`, and Lite LEDs). Configure daily sync (default `03:17`) and startup/reconnect triggers (default minimum outage `2` minutes) independently; options reloads do not trigger immediate writes. Use `chihiros.sync_device` (`scope: clock` or `full`) from smart-plug/UPS automations for immediate recovery after short outages. Interrupted explicit writes (`needs_recovery: true` / pending clears) always retry immediately on renewed availability even when `periodic_sync` is off, and pending clears always win. Failed background sync retries with bounded backoff (`1`, `5`, `15` min) when reachable, or immediately when availability returns.
- If an update is interrupted mid-write, `switch.*_co2_schedule` shows `unknown` with `needs_recovery: true` until cleared. Re-enable windows after clearing finishes.
- HA cannot see vendor-app schedules and overwrites them when writing. Close the vendor app if it holds the BLE connection; call `switch.turn_on` on `switch.*_co2_schedule` to resend enabled windows.

## Cooling fans

Standalone Chihiros cooling fans (`DYFAN`, `DYNFAN`) support three modes:

- **Manual:** On/off switch and speed slider (0–100%).
- **Auto:** Use `chihiros.set_fan_thresholds` to set both temperatures and select Auto (`stop_c` and `start_c`, whole degrees Celsius, `0 ≤ stop < start ≤ 100`). Selecting Auto separately requires both thresholds. Changing one number requires the other to be known. **Eco mode** is available in Auto.
- **Timed:** Saved daily or overnight speed and target temperature periods (edit in the card or via `chihiros.set_fan_schedule`; `temperature_c` defaults to 25 °C). Pass `expected` with the last saved period list to reject a write if the schedule changed since it was read.
- **Interrupted schedule:** When `fan_schedule_uncertain` is true, check cooling immediately. The last saved periods are a draft, not proof of active cooling. Save the complete schedule again or clear it with `periods: []`.

Also exposes **Alert temperature**, **Calibration temperature**, and live water temperature, ambient temperature, and humidity sensors (when reported).
