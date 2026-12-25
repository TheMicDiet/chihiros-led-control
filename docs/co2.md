# CO₂ controllers in Home Assistant

[Install the integration](../README.md#home-assistant) · [Dashboard card](dashboard-card.md#co2-controller) · [CLI examples](cli.md) · [Migrating to v2.0](migrating-to-v2.md)

## Daily schedules

Classic CO₂ controllers (`DYCO2`, `DYPCO2`, `DYAPRCO2`) expose a single
**CO₂ schedule** switch (`switch.*_co2_schedule`), even when no periods are
configured. Use the [dashboard card](dashboard-card.md#co2-controller) or
`chihiros.set_co2_schedule` to add, remove, and edit up to five daily windows.

- The switch's `periods` attribute lists all saved windows as sorted
  `{row_id, start, end, enabled}` entries.
- Turning the switch on or off enables or disables all saved windows together
  without forgetting their times. Turning it on also resends enabled windows.
- Windows repeat every day, with no names or weekday selection. You can
  configure up to five windows per controller, including disabled ones.
  Each must start before it ends on the same day. Enabled windows cannot
  overlap or share an endpoint.

Existing schedules above the five-window limit keep their times. If more than
five were enabled, Home Assistant clears the controller and leaves all windows
off. Remove excess windows before adding more.

APRO controllers (`DYAPRCO2`) also support temporary on/off overrides (1–180
minutes) via `chihiros.co2_override` (`mode: "on"`, `"off"`, or `cancel`), the
dashboard card, and `chihirosctl co2 override`. Active override details
(`override_until`, `override_on`) appear on `switch.*_co2_schedule`.

## Linked CO₂ controllers (`DYNCO2` / `DYNSCO2`)

New and Smart CO₂ controllers follow a linked master Chihiros light instead of
classic daily windows:

- `switch.*_co2_manual` controls manual CO₂ output (`switch.turn_on` / `switch.turn_off`).
- Link or unlink a master light from **Settings → Devices & services → Chihiros → Configure**,
  the dashboard card, or `chihiros.set_co2_master`.
- Call `chihiros.sync_co2_from_master` to replay the linked light's saved
  schedule (shifted by the configured delay offset), or `chihiros.co2_set_linked_scene`
  to write or cancel a scene directly.

## Schedule recovery and Bluetooth outages

The controller has no schedule readback. The schedule switch reports whether
windows are enabled, not the current valve position. Home Assistant remembers
the windows even while the controller is unavailable. Version-3 firmware for
`DYPCO2` and `DYAPRCO2` loses its schedule on reboot, so Home Assistant rewrites
all enabled windows on startup and after an observed Bluetooth outage. A
replacement can affect the valve, and an outage does not prove a reboot. For
`DYCO2`, schedule retention is unverified, so startup and reconnect only sync
the clock. The daily 03:17 sync is clock-only for every model. Failed recovery
or clock sync is retried after one minute and then every 15 minutes.

If Home Assistant stops or loses Bluetooth during a schedule replacement,
it clears an uncertain schedule rather than replaying it. The switch shows
`unknown` with `needs_recovery: true` while clearing is pending. Re-enable the
desired windows after clearing completes. If Home Assistant cannot read the
saved schedule, it leaves the controller untouched and retries loading the
entry instead of offering editable defaults.

Home Assistant cannot see schedules written in the vendor app and replaces
them when it writes a schedule. If the controller loses its schedule and
Home Assistant does not replay it, call `switch.turn_on` on
`switch.*_co2_schedule` to resend all enabled windows. Close the vendor app if
it is holding the Bluetooth connection.

## Replace the whole schedule

`chihiros.set_co2_schedule` checks `expected` against all periods currently
saved in Home Assistant, including disabled ones. A stale list is rejected.
Read the current list from `switch.*_co2_schedule`'s `periods` attribute. Keep
each entry's `row_id` in `periods` to update it, omit `row_id` to add a new
window, or leave an existing `row_id` out to remove it (`periods: []` clears
all windows).

```yaml
action: chihiros.set_co2_schedule
target:
  device_id: YOUR_CO2_DEVICE_ID
data:
  expected:
    - {row_id: 1, start: "09:00", end: "17:00", enabled: true}
  periods:
    - {row_id: 1, start: "08:00", end: "12:00", enabled: true}
    - {start: "15:00", end: "20:00", enabled: true}
```

Changing only disabled periods is local. Sending an unchanged list with
enabled periods deliberately resends the active program.

## Temporary override example (`DYAPRCO2`)

Quote `"on"` and `"off"` in YAML so they are parsed as strings rather than booleans.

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
