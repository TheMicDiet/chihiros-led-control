# Heaters in Home Assistant

[Install the integration](../README.md#home-assistant) · [Dashboard card](dashboard-card.md#heater) · [CLI examples](cli.md) · [Migrating to v2.0](migrating-to-v2.md)

## Controls and sensors

DYHET and DYH1T heaters expose these entities:

- **Temperature** (number, °C) — the shared target temperature; writing it
  switches the heater to manual mode. This value is optimistic and restored
  across restarts: the device does not report its target temperature.
- **Power** (number, W, 10 W steps) — configured heating power. Writing it
  switches to manual mode. Device readback overrides the last written or
  restored value, including changes made by automatic power adjustment.
- **Configured power** (sensor, W) — the last configured heating power reported
  by the device, separate from actual measured consumption. Unlike the **Power**
  number, it stays unknown until a report arrives and does not change merely
  because Home Assistant writes a new power setting.
- **Mode** (select) — Manual regulates to one fixed temperature. Auto runs
  the program stored on the heater. Switching modes does not save draft
  edits or erase the existing program. To edit or clear the stored program
  (up to five non-overlapping scenes), use the [heater card](dashboard-card.md#heater)
  or `chihiros.set_heater_schedule` (`periods: []` clears all scenes and selects
  Auto).
- **Automatic power increase** (switch) — allows the firmware to increase
  configured power automatically. It works in either mode; it is not a
  heating-element on/off switch.
- **Protection temperature** (number, °C, configuration) — the overheat
  protection limit (`setHeaterProtectedTemp`).
- **Calibration temperature** (number, °C, configuration) — tell the heater
  which temperature its sensor should currently read (from a reference
  thermometer).
- **Backlight** (switch, configuration) — selects always-on or always-off.
  The library and CLI also expose scheduled operation through a distinct
  `backlight-schedule` command; while a schedule is tracked, its instantaneous
  Boolean state is unknown.
- **Temperature unit** (select) — what the heater's own display shows. Home
  Assistant always shows temperatures in the unit system configured for your
  instance, so this only affects the device itself.
- **Current temperature**, **Measured power**, **Heating runtime** and **Alarms**
  (sensors) — the values the heater pushes. Measured power is actual consumption,
  separate from the configured power number. The alarm sensor lists active
  alarms (`ok` when there are none) and exposes the raw bitfield as an attribute.
- **Reset runtime** (button) — zeroes the runtime counter after cleaning the
  heating tube (the app warns to clean past ~1944 h).

## State after a restart

The heater does not report its active mode. Home Assistant restores
the last successfully commanded mode as **assumed**, without sending it to the
heater. Until there's a saved successful command, or if a later failed write may
have changed the mode, it shows `unknown`.

The heater also does not report its schedule. Home Assistant keeps the last
program it successfully sent. On **Mode** (`select.*_heater_mode`),
`saved_heater_schedule` lists those periods (`start`, `end` and
`temperature_c`). An empty list means the schedule was cleared. A missing
record or a potentially interrupted replacement means the program is unknown,
not empty. Changing the schedule in another app won't update this record.

**Automatic power increase**, **Backlight**, and **Temperature unit** are
write-only settings. Home Assistant restores their last known values as
assumptions, without sending commands. With nothing to restore, the switches
start off and the unit stays `unknown` until set from Home Assistant.

## Automation examples

Every manual write — the **Temperature** and **Power** numbers — sends
`switchToManual` plus the manual state frame, exactly like the vendor app, so
setting a manual value returns the heater to **Manual** mode.

```yaml
# heat to 26.5 °C (each write switches the heater to manual mode)
service: number.set_value
target:
  entity_id: number.chihiros_heater_temperature
data:
  value: 26.5
```

```yaml
# limit the heating element to 800 W
service: number.set_value
target:
  entity_id: number.chihiros_heater_power
data:
  value: 800
```

```yaml
# run the heater's stored schedule
service: select.select_option
target:
  entity_id: select.chihiros_heater_mode
data:
  option: auto
```

```yaml
# replace the heater schedule and select Auto (pass periods: [] to clear)
service: chihiros.set_heater_schedule
target:
  device_id: YOUR_HEATER_DEVICE_ID
data:
  periods:
    - start: "08:00"
      end: "20:00"
      temperature_c: 26.0
```

## Alarms

The `Alarms` sensor is the automation hook for the device's fault flags — its
state is `ok` while no alarm is active, and otherwise lists the triggered
alarms (`insufficient_water`, `power_too_low`, `water_overheat`,
`needs_cleaning`, `exceeds_protection_temperature`, `heating_failure`,
`sensor_failure`).

## Upgrading existing automations

The firmware-backed correction for [issue #57](https://github.com/TheMicDiet/chihiros-led-control/issues/57)
removes the separate **Auto temperature** and **Auto power** numbers: both
manual and auto writes affect one hardware setpoint pair. Update automations
to use **Temperature** and **Power**, then select **Auto** if needed. The existing
automatic-power switch keeps its unique ID, but its label and meaning are
corrected. The unsupported heater firmware-version and LED schedule sensors are
removed.

CLI callers should replace `auto-defaults` with `set-state` (shared values,
mode unchanged), `auto-heating` with `automatic-power`, and `mode … scene`
with `mode … auto`. Library equivalents are `set_state`, `set_automatic_power`
and `set_auto_mode`; `restore_power` restores the shared configured power.
