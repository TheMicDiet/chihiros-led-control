# Lights in Home Assistant

[Install the integration](../README.md#home-assistant) · [Dashboard card](dashboard-card.md#lamp) · [CLI examples](cli.md) · [Migrating to v2.0](migrating-to-v2.md)

## Light schedules

**Schedule** (`switch.*_auto_mode`) runs the program already stored on the lamp;
switching it off selects manual mode. Use the [lamp card](dashboard-card.md#lamp)
or `chihiros.set_schedule` to set per-channel brightness, times and
sunrise/sunset ramps. Models that support weekday selection can use different
periods on different days. Each day can belong to at most one period. Both
fades must fit inside the period.

The **Schedule** switch exposes the last program Home Assistant successfully
sent via its `saved_kind`, `saved_periods`, `saved_curve`, and
`saved_point_count` attributes. The **Reported schedule** sensor shows only
what the lamp reports. **Last sent by HA** shows when Home Assistant last
completed a schedule write and lists the action and requested settings in its
attributes. It stays readable offline and after restart. It does not show
drafts, live mode, changes from My Chihiros, or whether the lamp still has the
program.

## Custom curves

On the lamp card, open **Edit schedule → Custom curve**. Pick a time on the graph and
adjust the channel sliders. The lines connect draft points inside the card; they
are not lamp readback. You can also enter the time as `HH:MM` (`25:00` is 01:00
the next day).

Draft points stay in the browser session while you edit and are discarded if you
reload the page. You can edit while the lamp is offline without changing the
lamp's program or sending BLE commands. Minutes range from 0 to 2880. SeaLed
controllers use exact minutes; BleLed and NewBleLed controllers round to the
nearest half hour.

**Save and enable curve** (or `chihiros.set_auto_curve`) sends the entire curve,
requires at least one point, replaces the lamp's current program, and turns on
**Schedule**. **Use last sent curve** restores the draft from Home Assistant's
last confirmed curve when that curve is still the program on record. It does not
read the lamp or import curves written by My Chihiros.

## Temporary light

**Temporary light** sets all channels to the selected brightness for 1–120
minutes. First turn on **Schedule** or set all manual channels from HA so it knows
what to restore. Turn the switch off to restore early, or turn it on again
to restart the timer. HA remembers the deadline across restarts. It must be
running and able to reach the lamp to end the override. A failed restore
leaves the switch on with an `error` attribute. HA retries after one minute,
or you can retry by switching it off.

## Acclimatization

**Acclimatization** gradually increases brightness over 1–12 weeks. First
save a complete scene program from the dashboard card or
`chihiros.set_schedule`, then set the starting percentage and duration and
turn on **Acclimatization** while **Schedule** is on. At 50%, a scene with red at 80%
and blue at 40% starts at 40% and 20%. Times, weekdays and ramps stay intact.
HA checks progress at local midnight and after restart, replacing the scenes
only when levels change. Temporary light suspends updates until it ends.
Switch acclimatization off to restore the original levels early. A failed
step pauses updates; check `error` and call `switch.turn_on` to retry.

A new manual light command, mode selection or full schedule replacement
ends both controls without restoring over your new command. Switching to
Manual during acclimatization leaves the reduced program on the lamp. To
keep the original program, stop acclimatization first. Stop Temporary
light before replacing or clearing scenes. During acclimatization,
edit schedules in HA only: HA cannot detect edits in My Chihiros and the
next step can overwrite them.

## Schedule actions

The integration provides two services for changing the light schedule from
**Developer Tools → Actions** or from automations:

- `chihiros.set_schedule`: replace the complete schedule. Pass `periods: []` to
  clear all schedule periods (`saved_kind` becomes `"cleared"`).
- `chihiros.set_auto_curve`: replace the device's stored auto curve with the
  vendor app's per-point `0x5A/0x06` format (channel id → list of
  `[minutes, level]` percentage pairs). Clears the stored curve and selects
  custom-curve scheduling before writing points.

Both services accept a native Home Assistant `target: { device_id: ... }`.
`entry_id` and `address` inside `data` also remain accepted and can be omitted
if only one Chihiros device is configured.

Replace the complete schedule:

```yaml
service: chihiros.set_schedule
target:
  device_id: YOUR_LIGHT_DEVICE_ID
data:
  periods:
    - start: "08:00"
      end: "12:00"
      levels: {red: 40, green: 35, blue: 50, white: 60}
      ramp_up_minutes: 30
      weekdays:
        - monday
        - tuesday
    - start: "09:00"
      end: "17:00"
      brightness: 55
      weekdays:
        - wednesday
        - thursday
```

Clear all schedule periods:

```yaml
service: chihiros.set_schedule
target:
  device_id: YOUR_LIGHT_DEVICE_ID
data:
  periods: []
```

Schedule writes are validated before sending commands to the device. Unsupported
channels, invalid brightness values, invalid weekdays, and multiple replacement
periods for the same weekday are rejected. Known devices replace the previous
period for a weekday when another one is written, so `set_schedule` accepts at
most one period per weekday. Full schedule and curve replacements select their
respective schedule controller and turn the **Schedule** switch on after a
successful write.

## What the controls report

**Schedule** restores HA's last successful mode command after a restart
or reload without sending it to the lamp. It shows `unknown` before the
first successful mode command or if a failed write may have changed the mode.
Stored schedule points don't indicate the active mode, and changes made
outside Home Assistant aren't reflected in this switch.
Other light and fan toggles can start off without sending an Off command;
that default does not confirm the device's state.

The VIVID III **Temperature Protection** and **Indicator LED** switches restore
Home Assistant's last known values as assumptions, without sending commands.

## Brightness and firmware limits

Home Assistant light brightness and schedule/curve levels retain their existing
percentage units. Percentages are converted to each channel's raw maximum:
for the verified `DYRGBV` profile, 100% RGB means raw `[115, 130, 200]`, not
`[100, 100, 100]`. The Python library and CLI instead take raw model levels;
other profiles keep their configured limits, normally 100.

Scene end time `00:00` is encoded as `23:59`; other exact hours are unchanged.
Scene replacement uses scene-specific reset and mode selection. Custom point
curves remain a separate operation, including on firmware >=20.
Known firmware below 20 cannot use the new scene replacement operation;
unknown firmware retains the existing scene API until capabilities are known.

Lite-class controllers do not support weekday selection; use every day.
A successful full replacement gives the library an authoritative schedule to
replay when that Lite device reconnects with scheduling enabled, even if unchanged.
Incremental edits to an unknown device schedule do not authorize clearing it.
Replay ownership is in memory, not a backup of schedules written by the app.

## Commander 4 upgrades

> **Upgrade note:** Commander 4 (`DYLED`/`DYNLED`) now auto-detects its
> verified 4-channel layout instead of asking for a generic device type.
> Existing entries that had picked "white" or "rgb" get a single RGBW light
> entity (unique id `-rgbw`) replacing the old per-channel entity; entries
> that picked "wrgb" are unaffected.
