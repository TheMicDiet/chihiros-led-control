# CO₂ controllers in Home Assistant

[Install the integration](../README.md#home-assistant) · [Dashboard card](dashboard-card.md#co2-controller) · [CLI examples](cli.md)

## Daily schedules

The [dashboard card](dashboard-card.md#co2-controller) lets you add, remove
and edit daily windows together without first disabling them. Confirm
**Save schedule** to apply the changes. **Resend schedule** sends the saved
active windows again if the controller lost its program.

To manage windows without the card, open **Settings → Devices & services**,
find the controller under **Chihiros**, and select **Configure → Add
schedule** or **Remove schedule**. Each window has its own switch, **Start
Time**, and **End Time**. The first window keeps its existing entity IDs.
New windows start disabled.

- The switch enables or disables its window without forgetting the times.
- When editing individual time entities, turn a window off first, then turn it
  back on to apply them. Edits made while it is off only save the times.
- Windows repeat every day, with no names or weekday selection. You can
  configure up to five windows per controller, including disabled ones.
  Each must start before it ends on the same day. Enabled windows cannot
  overlap or share an endpoint.

Existing schedules above the five-window limit keep their times and entity
IDs. If more than five were enabled, Home Assistant clears the controller
and leaves all windows off. Remove excess windows before adding more.

APRO controllers (`DYAPRCO2`) also support temporary on/off overrides (1–180 minutes) via `chihiros.co2_temporary_override`, `chihiros.co2_cancel_override`, the dashboard card, and `chihirosctl co2 override`. `DYNCO2` and `DYNSCO2` are not supported.

## Schedule recovery and Bluetooth outages

The controller has no schedule readback. Switches report whether their
windows are enabled, not the current valve position. Home Assistant
remembers the windows even while the controller is unavailable. Version-3
firmware for `DYPCO2` and `DYAPRCO2` loses its schedule on reboot, so Home
Assistant rewrites all enabled windows on startup and after an observed
Bluetooth outage. A replacement can affect the valve, and an outage does
not prove a reboot. For `DYCO2`, schedule retention is unverified, so startup and
reconnect only sync the clock. The daily 03:17 sync is clock-only for every
model. Failed recovery or clock sync is retried after one minute and then
every 15 minutes.

If Home Assistant stops or loses Bluetooth during a schedule replacement,
it clears an uncertain schedule rather than replaying it. The switches are
unknown while clearing is pending. Re-enable the desired windows after
clearing completes. If Home Assistant cannot read the saved schedule, it
leaves the controller untouched and retries loading the entry instead of
offering editable defaults.

Home Assistant cannot see schedules written in the vendor app and replaces
them when it writes a schedule. If the controller loses its schedule and
Home Assistant does not replay it, call `switch.turn_on` on any enabled
schedule switch to resend all enabled windows. Close the vendor app if it
is holding the Bluetooth connection.

## Replace the whole schedule

`chihiros.set_co2_schedule` checks `expected` against all periods currently
saved in Home Assistant, including disabled ones. A stale list is rejected.
Use the schedule switch's `on_time` and `off_time` attributes, its enabled
state and its period number (`row_id`). Keep that ID in `periods` to update
the same entities. Omit the ID to add a period. Leaving an existing ID out
removes its entities; `periods: []` removes them all.

```yaml
action: chihiros.set_co2_schedule
data:
  address: "AA:BB:CC:DD:EE:FF"
  expected:
    - {row_id: 1, start: "09:00", end: "17:00", enabled: true}
  periods:
    - {row_id: 1, start: "08:00", end: "12:00", enabled: true}
    - {start: "15:00", end: "20:00", enabled: true}
```

Changing only disabled periods is local. Sending an unchanged list with
enabled periods deliberately resends the active program.

## Automation example

Run these actions in order with the period switched off. Replace the example entity IDs with yours.

```yaml
# With the schedule switch off, set it to open at 12:30 and close at 19:00 every day.
service: time.set_value
target:
  entity_id: time.chihiros_co2_start_time
data:
  time: "12:30:00"
```

```yaml
service: time.set_value
target:
  entity_id: time.chihiros_co2_end_time
data:
  time: "19:00:00"
```

```yaml
service: switch.turn_on
target:
  entity_id: switch.chihiros_co2_co2_schedule
```
