# Magnetic stirrers in Home Assistant

[Install the integration](../README.md#home-assistant) · [Dashboard card](dashboard-card.md#magnetic-stirrer) · [CLI examples](cli.md)

## Channel controls

Magnetic stirrers (`DYMIXR`) expose one stir switch and a unitless speed number
(0-20, app default 20) per channel; the pre-run number (0-999 s) is
created **disabled by default** because it only matters while the stirrer
runs as a slave of a linked dosing pump. Setup asks how many stir channels to
expose (2, 4, or all 8; changeable later from the integration's Configure
dialog). The stirrer sends no status notifications, so stirrer states are
optimistic and restored across Home Assistant restarts. Do not build
automations on the switch *state* — use the switch to *drive* the channel.

To set pre-run, go to **Settings → Devices & services → Chihiros** and
select **Configure → Master pump** for the stirrer. Linking enables the
pre-run numbers and attempts to replay the pump's saved programming.
Allow about 30 seconds for the fields to appear, then enter seconds
per channel in the dashboard card settings. If you disabled a number
yourself, enable it on the device page. Pre-run does not time manual stirring.

Speed values above 20 saved by older integration versions are discarded on
restore; those channels use the local default of 20 without sending a command.
Valid saved speeds are preserved.

`chihiros.stir_for` has been removed because device-side timed manual stirring
is unverified. Migrate existing calls to an explicit switch-on, delay, switch-off
automation. Such an automation requires Home Assistant to remain running and
Bluetooth to be reachable when it sends the stop command; a crash, power loss,
or connection failure can leave the stirrer running.

## Timer schedules

On an unlinked stirrer, use **Settings → Timer schedule** on the card or
call `chihiros.set_stir_schedule`. Run times are given in minutes and must
be at least 2 minutes apart (repetition is picked with a `weekdays` selector):

```yaml
service: chihiros.set_stir_schedule
target:
  device_id: <device id>
data:
  channel: 1
  weekdays:
    - everyday
  points:
    - start: "08:00"
      minutes: 30
    - start: "20:00"
      minutes: 15
```

All services accept a native Home Assistant `target` (`device_id`) in
addition to `device_id`/`entry_id`/`address` inside `data`, so they can be
picked from the UI device selector. Standalone stirrer schedules and full
replays when linking a master pump always use `first_setting: true`, like
the vendor app. Standalone schedules reject `first_setting: false`. Live
schedule updates from a linked pump still carry the flag actually sent to
that pump.

## Link a stirrer to a pump

See [dosing pump schedules](dosing-pumps.md#liquid-names-and-pump-schedules) for pump settings and limits.

**Upgrading to 0.19.3?** Check existing `chihiros.set_dosing_schedule` actions:
the old action editor could save `weekdays: [everyday]` even if you never chose
a day. If there is no `daily_ml`, remove `weekdays` or `frequency` to keep the
pump's current repetition. Supply the intended `daily_ml` only if you want to
program the daily volume and repetition together.

The vendor app mirrors a linked stirrer by broadcasting the pump's programming
frames. Home Assistant cannot broadcast, so mirroring is explicit:

- `chihiros.set_dosing_schedule` and `chihiros.set_channel_active` program a
  pump channel and replay the write to linked stirrers automatically. To set
  `weekdays` (or the raw `frequency`), supply `daily_ml` in the same call. If
  you omit all three, the pump's existing daily volume and repetition are unchanged.
  Legacy DYDOSE channels need a full HA save in Monday-first order before
  slot-only edits or replay to a stirrer.
- `chihiros.set_stirrer_master` links a stirrer to a pump and replays the
  pump's recorded programming on linking. Omit the master fields to unlink:
  Home Assistant reapplies any saved standalone timers and clears the channels
  without saved timers.
- `chihiros.mirror_stirrer` replays the pump's full recorded programming on
  demand (including the dose-delay frame).
- `chihiros.dose_ml` and `chihiros.reset_dosing_channel` broadcast their
  frames verbatim to linked stirrers; the stirrer treats a broadcast manual
  dose as an immediate stir.

### Stir-before-dose timing

There are no coordination frames between a linked pump and stirrer — both run
the same mirrored schedule times on their own clocks, and ordering comes from
programmed offsets:

- the stirrer can start `pre_second` seconds **before** each schedule point
  (the per-channel `Stir channel N pre-run` number; default 0);
- the pump can **wait** before dosing each supplement when its dose-delay flag
  is set (`chihiros.set_dose_delay`, mirrored to the stirrer on linking).

So stirring precedes dosing only if the pre-run is set and/or the dose delay
is enabled — at the defaults, both devices act at the same instant.

```yaml
# Link the stirrer to the pump before programming the schedule:
service: chihiros.set_stirrer_master
target:
  device_id: <stirrer device id>
data:
  master_address: "11:22:33:44:55:66"
  mirror: false                 # no saved schedule to replay yet
```

```yaml
# Program the master — the stirrer follows automatically:
service: chihiros.set_dosing_schedule
target:
  device_id: <pump device id>
data:
  channel: 1
  mode: timer
  daily_ml: 3.5
  weekdays: [everyday]
  points:
    - start: "08:00"
      ml: 2.5
    - start: "20:00"
      ml: 1.0
```

The link is persisted bookkeeping only (no BLE pairing frame exists); the
vendor app and Home Assistant links are independent.
