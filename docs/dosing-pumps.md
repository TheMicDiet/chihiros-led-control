# Dosing pumps in Home Assistant

[Install the integration](../README.md#home-assistant) · [Dashboard card](dashboard-card.md#dosing-pump) · [CLI examples](cli.md)

> [!WARNING]
> If you previously programmed a DYDOSE-8 with Home Assistant or the CLI,
> [disable its channels before connecting](#scheduling-a-legacy-dosing-pump).

## Channels and manual dosing

Each channel has a manual dose button and a dose-volume setting. The button dispenses the configured amount even when the schedule is paused.

Legacy `DYDOSE` / `DYDOSED` pumps have four physical channels (1–4). Home
Assistant can expose 2 or 4 of them; generic `DYTDOS` / `DYNDOS` pumps retain
2, 4, or 8 as options. You can change the count in the integration's Configure
dialog. Use `chihiros.dose_ml` to trigger a manual dose from an automation:

```yaml
service: chihiros.dose_ml
data:
  address: "AA:BB:CC:DD:EE:FF"
  pump: 1
  ml: 2.5
```

## Calibrating a dosing pump

Each dosing pump exposes a **Calibrate pump** button. Pressing it raises a
Home Assistant repair notification; opening it (from the bell, or
**Settings → System → Repairs**) runs the wizard in place. The wizard replays
the vendor app's calibration:

1. **Calibration dose** — a fixed 5-second timed run.
2. **Enter the measured volume** — what the pump dispensed, to the nearest
   0.05 ml.
3. **Dose 4ml test** — a fixed 4 mL verification dose. On legacy pumps it
   increments the device's lifetime total, but not `dosed today`; Home Assistant
   still counts it in its local manual-dose diagnostics. A normal manual dose
   increments both device totals on legacy pumps. Generic pumps still use their
   normal manual-dose command for verification.
4. **"Was this accurate?"** — *Yes* finishes the wizard, *No* restarts it
   from step 1.

While a stirrer slave is linked, every calibration frame is broadcast to the
stirrer verbatim, like the vendor app. A per-channel `last calibration`
sensor shows when each channel was last calibrated. Magnetic stirrers are not
calibratable (matching the app).

## Liquid names and pump schedules

Each channel has a **Pump N** text entity for its liquid name. A channel's
**Schedule** switch and its configuration entities provide four schedule
types:

| Type | Settings |
| --- | --- |
| Single | **dose time**, **daily dose** |
| 24 hours | **daily dose** divided into 24 hourly doses, **24-hour minute** |
| Timer | **time 1–4** and **time 1–4 dose**; zero volume leaves a slot unused |
| Custom | **window 1–2 start / end / doses**; zero doses leaves a window unused, and the pump divides **daily dose** among the doses |

**Days** supports any combination of weekdays. Timer and Custom settings
are enabled by default for new entities and retain their values when you change
types. The device page lists settings with letter prefixes: `a) schedule type`,
`b) days`, `c) daily dose`, `d)` for times and windows, and `e) container size`.
Use `chihiros.set_dosing_schedule` for programs larger than the editor supports.

Edit the draft, then press **Save schedule** to send it to the pump and any
linked stirrers. Saving does not enable a paused channel. The **Schedule**
switch resumes the saved program; switching it off deactivates dosing
regardless of the draft. Save the first draft before enabling the channel.
Validation requires at least 0.2 mL per dose, at most 24 doses a day, and
windows of at least 30 minutes.

For linked devices, see [how a stirrer follows a pump](stirrers.md#link-a-stirrer-to-a-pump).

## Dosing counters

Home Assistant requests the pump’s status at setup and every five minutes.
Doses made outside Home Assistant appear after the next successful readout.

- **Dosed today** uses the pump’s reading when available. Otherwise, Home
  Assistant estimates scheduled and manual doses. The `source` attribute is
  `pump` or `home_assistant`.
- **Dosed in total** is the pump’s lifetime counter. It stays unknown until
  the first reading and keeps the last value through Bluetooth gaps. A cached
  reading does not mean the pump is reachable. This `total_increasing` sensor
  works with Home Assistant’s `utility_meter`.
- **Estimated dose total** tracks Home Assistant’s count separately. Estimates
  use the program active at the time of each dose and can catch up for up to
  two days after a restart.

The locally tracked `HA manual doses today`, `HA manual dose total`, and
`HA manual dose cycles` sensors are diagnostics. They count successful manual
doses initiated by this integration and give immediate feedback, but do not
include doses made elsewhere. Existing entity IDs are retained when upgrading.
The channel's last-calibration timestamp is also a diagnostic sensor.
These local history sensors remain available independently of Bluetooth.
A channel that has never been calibrated shows `unknown`, not a fabricated
calibration timestamp.

On legacy DYDOSE pumps, **Pump N schedule mode** in Diagnostics shows the mode
reported by that channel: `single`, `auto`, `timer`, `free`, or `inactive`.
It refreshes with the five-minute status poll; no valid readback means no
initial value. `inactive` means the schedule is cleared, not that manual dosing
is blocked. The sensor does not indicate whether the motor is running.

## Container levels

Set **Container size** for each channel. The first size marks the container full.
Press **Container refilled** after a full refill, or set **Container remaining**
for a partial refill. Its attributes include `percent` and `refilled`.

**Container lasts** estimates days remaining using the saved schedule’s average
daily volume when available. Otherwise it uses average consumption since the
last refill, which needs at least a day of history and a nonzero usage rate.

Home Assistant tracks consumption using the pump's lifetime counter, including
scheduled, manual, and vendor-app doses after a successful counter read. It
does not reset that counter. The first reading after a refill or manual
adjustment establishes the new baseline. A later lower reading is treated as
a counter reset and counting resumes from zero. Without a pump counter, Home
Assistant subtracts its estimated doses since the last refill instead.

To set the current level from an automation:

```yaml
action: chihiros.set_container_remaining
data:
  device_id: <pump device>
  pump: 1
  ml: 320
```

## Reprogramming a dosing pump

With `daily_ml`, `chihiros.set_dosing_schedule` requests today's counter,
waits 700 ms and sends `first_setting: true` if the channel's cached counter
is zero. Like the app, it uses the last known value if no reply arrives, or
zero if no value has been seen. On DYDOSE-8, `false` inhibits scheduled doses
through the next midnight slot. HA excludes those doses from its estimates.
When upgrading from a version that did not record the write date, HA assumes
a saved `first_setting: false` on DYDOSE-8 still applies through the next
midnight slot. This can undercount the first day if the latch already cleared.
Slot-only edits skip the query and leave the latch alone.

Supply `first_setting` in YAML (or `--first-setting` / `--not-first-setting` in
`dosing program`) to bypass the query. If a write may have reached the pump
before failing, check its schedule before retrying.

## Scheduling a legacy dosing pump

**Upgrading a DYDOSE-8 previously programmed by HA or the CLI? Disable its
channels before the first connection with this version.** The library now uses
Monday-first clock sync and weekday masks, like My Chihiros 2.8.59. Even a
status check can sync the clock; it does not rewrite masks already on the pump.
An old Sunday-first mask can therefore run on the wrong day. There is no
automatic migration. Record the intended schedules, then reprogram them with
`daily_ml` and named `weekdays` and verify with water before returning to
normal dosing. Raw `frequency` is passed through unchanged: Monday only is
`0x40`, Sunday only is `0x01`, and every day is `0x7F`.

`chihiros.set_channel_active` disables a legacy schedule by clearing its time
slots, leaving its weekday mask and daily volume on the pump. It does not stop
an in-progress dose or block manual doses. Before HA can enable, edit active
slots, or mirror an active schedule on a legacy channel, HA must have written
its daily settings in Monday-first order with `chihiros.set_dosing_schedule`.
Once saved, a slot-only edit preserves those settings. To bypass the counter
query when resuming saved daily settings, supply `first_setting` in YAML.

Legacy pumps have 24 slots per channel. Single mode uses `daily_ml` for its
one dose, auto divides it across 24 hourly doses, and free mode divides it
across the programmed dose count. Timer mode uses each slot's own volume.
In auto and free modes the pump rounds each dose down to a whole tenth
of a milliliter. For example, 5 mL divided across 24 hours schedules
24 doses of 0.2 mL, or 4.8 mL. Home Assistant uses the scheduled total
for dose and container estimates.

Keep free-mode windows within one day and their combined dose count within
24 slots. One dose runs at the start. With multiple doses, the pump divides
the duration by the number of gaps and rounds each gap down to whole minutes.
Three doses from 08:00 to 20:00 run at 08:00, 14:00 and 20:00. The final dose
can fall before the end if the gaps do not divide evenly. See
[legacy firmware behavior](protocol.md#legacy-dydose--dydosed-firmware).
