# Chihiros LED Control

This repository contains a Python **CLI** and a **Home Assistant integration**
for controlling Chihiros aquarium LEDs over Bluetooth without the vendor app.
It also supports dosing pumps, magnetic stirrers, heaters, and CO2 controllers. Protocol work
combines old Magic App sources, the My Chihiros Flutter binary, and Bluetooth
captures. APK-verified command construction is distinct from hardware-verified
compatibility; see [protocol evidence and limits](docs/protocol.md).

> [!WARNING]
> This is an independent, unofficial, community-developed project. It is not
> affiliated with, endorsed by, sponsored by, or otherwise associated with
> Chihiros Aquatic Studio.
>
> “Chihiros” and any other product names or trademarks referenced by this
> project belong to their respective owners.
>
> This software is provided “as is” and without warranties of any kind, whether
> express or implied. You use it entirely at your own risk. The authors and
> contributors are not responsible for any damage, loss, injury, equipment
> malfunction, data loss, or other consequences resulting from the use of this
> project, including damage to aquarium equipment, livestock, or other property.

## Supported Devices
- Chihiros A Series
- Chihiros C II (RGB, White)
- Chihiros Commander 1
- Chihiros Commander 4
- Chihiros Commander X
- Chihiros dosing pumps: four-channel legacy profile (`DYDOSE` / `DYDOSED`)
  and generic profile (`DYTDOS` / `DYNDOS`), with manual dosing, scheduling,
  calibration, volume counters, and container levels. See [legacy firmware evidence and limits](docs/protocol.md#legacy-dydose--dydosed-firmware).
- Light scene scheduling on supported lamps, with fixed times, brightness and ramp
- Chihiros heater (`DYHET*`, `DYH1T*`) with target temperature, configured power, overheat-protection and calibration numbers, automatic power adjustment, timed scenes, display-unit select, and measured-power/temperature/runtime/alarm sensors
- Chihiros CO2 controllers (`DYCO2*` Classic, `DYPCO2*` Pro, and `DYAPRCO2*` APRO) with multiple daily schedules
- Chihiros magnetic stirrer (`DYMIXR*`) with per-channel stir switches, speed and pre-run numbers, timer schedule programming, and master/slave mirroring of a linked dosing pump
- [Chihiros LED A2](https://www.chihirosaquaticstudio.com/products/chihiros-a-ii-built-in-bluetooth)
- Chihiros New C
- Chihiros RGB+APLUS
- Chihiros RGB VIVID
- Chihiros RGB VIVID II
- Chihiros SEA_LED (WRGB)
- Chihiros Tiny Terrarium Egg
- Chihiros Universal WRGB
- [Chihiros WRGB II](https://www.chihirosaquaticstudio.com/products/chihiros-wrgb-ii-led-built-in-bluetooth) (Regular, Pro, Slim; Pro is true WRGB)
- Chihiros WRGB VIVID III (true WRGB, including fan speed control and fan RPM/temperature sensors)
- Chihiros X300 (white/warm)
- Chihiros Z Light TINY
- other LED models might work as well but are not tested


## Using the Home Assistant integration
[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=themicdiet&repository=chihiros-led-control&category=Integration)
### Setup with HACS
- Inside HACS add this repository as a custom repository: ```HACS -> Integrations -> 3 dots on the top right-> Custom repositories```
- Search for ```Chihiros``` in the repositories and download it
- Restart Home Assistant
- Go to the integrations user interface and add the Chihiros integration
- Supported devices should be discovered at this point

### Manual Setup
- Copy the directory ```custom_components/chihiros``` to your ```<config dir>/custom_components``` directory
- Restart Home-Assistant
- Add the Chihiros integration to your Home Assistant instance via the integrations user interface

### Light schedules

**Schedule** runs the program already stored on the lamp; switching it off
selects manual mode. On lamps that support scenes, configure the start, end,
brightness and ramp, then press **Replace light schedule** to replace the
stored program with one daily scene. For separate weekday periods, per-channel
levels, or a custom curve, use the actions below. The **Reported schedule** sensor
shows only what the lamp reports.
**Last sent by HA** shows when Home Assistant last completed a schedule write
and lists the action and requested settings in its attributes. It stays
readable offline and after restart. It does not show drafts, live mode,
changes from My Chihiros, or whether the lamp still has the program.

**Temporary light** sets all channels to the selected brightness for 1–120
minutes. First turn on **Schedule** or set all manual channels from HA so it knows
what to restore. Turn the switch off to restore early, or turn it on again
to restart the timer. HA remembers the deadline across restarts. It must be
running and able to reach the lamp to end the override. A failed restore
leaves the switch on with an `error` attribute. HA retries after one minute,
or you can retry by switching it off.

**Acclimatization** gradually increases brightness over 1–12 weeks. First
save a complete scene program with **Replace light schedule** or
`chihiros.set_schedule`, then set the starting percentage and duration and
turn on **Acclimatization** while **Schedule** is on. At 50%, a scene with red at 80%
and blue at 40% starts at 40% and 20%. Times, weekdays and ramps stay intact.
HA checks progress at local midnight and after restart, replacing the scenes
only when levels change. Temporary light suspends updates until it ends.
Switch acclimatization off to restore the original levels early. A failed
step pauses updates; check `error` and call `switch.turn_on` to retry.

A new manual light command, mode selection or full schedule replacement
ends both controls without restoring over your new command. Stop Temporary
light before adding, removing or resetting scenes. During acclimatization,
edit schedules in HA only: HA cannot detect edits in My Chihiros and the
next step can overwrite them.

### Home Assistant services

The integration provides services for changing the auto mode schedule from
**Developer Tools -> Actions** or from automations:

- `chihiros.add_schedule`: add one schedule period.
- `chihiros.remove_schedule`: remove one schedule period.
- `chihiros.reset_schedule`: remove all schedule periods.
- `chihiros.set_schedule`: replace the complete schedule.
- `chihiros.set_auto_curve`: replace the device's stored auto curve with the
  vendor app's per-point `0x5A/0x06` format (channel id → list of
  `[minutes, level]` percentage pairs). Clears the stored curve and selects
  custom-curve auto mode before writing points.

> **Upgrade note:** Commander 4 (`DYLED`/`DYNLED`) now auto-detects its
> verified 4-channel layout instead of asking for a generic device type.
> Existing entries that had picked "white" or "rgb" get a single RGBW light
> entity (unique id `-rgbw`) replacing the old per-channel entity; entries
> that picked "wrgb" are unaffected.

If only one Chihiros device is configured, `entry_id` and `address` can be
omitted. If multiple devices are configured, include either the config entry ID
or Bluetooth address.

Replace the complete schedule:

```yaml
service: chihiros.set_schedule
data:
  address: "AA:BB:CC:DD:EE:FF"
  periods:
    - start: "08:00"
      end: "12:00"
      brightness: 40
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

Add one white or shared-brightness period:

```yaml
service: chihiros.add_schedule
data:
  start: "08:00"
  end: "18:30"
  brightness: 70
  ramp_up_minutes: 30
  weekdays:
    - monday
    - tuesday
```

Remove a matching period:

```yaml
service: chihiros.remove_schedule
data:
  start: "08:00"
  end: "18:30"
  ramp_up_minutes: 30
  weekdays:
    - monday
    - tuesday
```

Reset all schedule periods:

```yaml
service: chihiros.reset_schedule
data:
  address: "AA:BB:CC:DD:EE:FF"
```

Schedule writes are validated before sending commands to the device. Unsupported
channels, invalid brightness values, invalid weekdays, empty replacement
schedules, and multiple replacement periods for the same weekday are rejected.
Known devices replace the previous period for a weekday when another one is
written, so `set_schedule` accepts at most one period per weekday. Full schedule
and curve replacements select their respective auto controller and turn the
**Schedule** switch on after a successful write. After incremental edits, turn
the switch on to run the stored schedule.

Lights, fans and switches use standard Home Assistant toggles. Without a
saved state, toggles start off without sending an Off command. For controls
without device readback, this is a local setting, not a confirmed device
reading. **Schedule** restores HA's last successful command after a restart
or reload without sending it to the lamp. It shows `unknown` if a failed
write may have changed the mode. Stored schedule points don't indicate the active mode, and
changes made outside Home Assistant aren't reflected in this switch.

The VIVID III **Temperature Protection** and **Indicator LED** switches restore
Home Assistant's last known values as assumptions, without sending commands.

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
replay when that Lite device reconnects in auto mode, even if unchanged.
Incremental edits to an unknown device schedule do not authorize clearing it.
Replay ownership is in memory, not a backup of schedules written by the app.

Dosing pumps expose one manual dose button and one dose-volume number control per
channel. The main volume sensors are `dosed today` and `total ml`, read from the
pump's status notifications. Status is requested at setup and every five minutes,
so doses made outside Home Assistant appear after the next successful readout.
Until the first readout, the sensors are unknown. `total ml` is
`total_increasing` and can be used with Home Assistant's `utility_meter`.
It retains the last successfully read lifetime total through Bluetooth gaps;
availability means a cached reading is accessible, not that the pump is currently
reachable. New doses appear after the next successful readout. The device-reported
`dosed today` sensor continues to follow Bluetooth availability.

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

#### Calibrating a dosing pump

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

#### Dosing pump container levels

Each channel has a **Container size** number, a **Container refilled** button,
a **Container remaining** number with `percent` and `refilled` attributes,
and a **Container lasts** sensor estimating days at the average use since
refill. The estimate is unknown during the first day or without a usage rate.
Setting the first size marks the container full; press **Container refilled**
after a refill. Set **Container remaining** directly for a partial refill.

Home Assistant tracks consumption using the pump's lifetime counter, including
scheduled, manual, and vendor-app doses after a successful counter read. It
does not reset that counter. The first reading after a refill or manual
adjustment establishes the new baseline. A later lower reading is treated as
a counter reset and counting resumes from zero. The `chihiros.set_container_remaining` action
also sets the current content:

```yaml
action: chihiros.set_container_remaining
data:
  device_id: <pump device>
  pump: 1
  ml: 320
```

#### Liquid names and pump schedules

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

Home Assistant estimates doses from programs active at the time, including up
to two days of catch-up after a restart. **Dosed today** falls back to HA's
scheduled and manual dose count if the pump has not reported its own
(attribute `source`: `home_assistant` or `pump`). **Estimated dose total**
tracks HA's count separately from **Dosed in total**, which only shows the
pump's counter. Without a pump counter, the container level counts down from
HA's doses since the last refill. **Container lasts** uses the saved
schedule's average daily volume when available.

#### Reprogramming a dosing pump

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

#### Device card

The integration includes an optional dashboard card. No separate HACS install
is needed. To enable it, open **Settings → Dashboards → ⋮ → Resources**,
choose **Add resource**, and add `/chihiros_static/chihiros-card.js` as a
**JavaScript module**. Enable Advanced Mode in your profile if **Resources**
is hidden. Reload the page, then add **Chihiros** from the card picker and
select a device, or use YAML:

```yaml
type: custom:chihiros-card # custom:chihiros-pump-card works too
device: <device id of a pump, lamp, heater, CO2 controller, or stirrer>
title: Aquarium dosing # optional, default: the device name
colors: ["#0d9488", "#7c3aed"] # optional, a pump's channel colors
```

The card follows the device it shows; each view has a settings view behind
its settings button, with only the settings that apply:

- **Dosing pump**: container level, days left, liquid name, saved schedule
  type, and controls for dosing, refilling, and editing a schedule draft
  with one toggle per weekday.
- **Lamp**: power and brightness per colour channel, Auto Mode, a schedule
  draft preview, temporary light, and acclimatization where supported.
- **Heater**: water temperature, target with − / +, heating power, alarms,
  mode selection, and a scene draft preview with an explicit save action.
- **CO2 controller**: scheduled on/off status and the next change, with
  switches and times for the configured windows. Add or remove windows
  through the integration's **Configure** dialog.
- **Magnetic stirrer**: per-channel switch, speed, and pre-run time.

Texts are Hungarian or English, following the user's language.

#### Scheduling a legacy dosing pump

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
Keep free-mode windows within one day and their combined dose count within
24 slots. See [legacy firmware behavior](docs/protocol.md#legacy-dydose--dydosed-firmware)
for details.

#### Magnetic stirrer controls

Magnetic stirrers (`DYMIXR`) expose one stir switch and a unitless speed number
(0-20, app default 20) per channel; the pre-run number (0-999 s) is
created **disabled by default** because it only matters while the stirrer
runs as a slave of a linked dosing pump. Setup asks how many stir channels to
expose (2, 4, or all 8; changeable later from the integration's Configure
dialog). The stirrer sends no status notifications, so stirrer states are
optimistic and restored across Home Assistant restarts. Do not build
automations on the switch *state* — use the switch to *drive* the channel.

Speed values above 20 saved by older integration versions are discarded on
restore; those channels use the local default of 20 without sending a command.
Valid saved speeds are preserved.

`chihiros.stir_for` has been removed because device-side timed manual stirring
is unverified. Migrate existing calls to an explicit switch-on, delay, switch-off
automation. Such an automation requires Home Assistant to remain running and
Bluetooth to be reachable when it sends the stop command; a crash, power loss,
or connection failure can leave the stirrer running.

Replace a channel's timer schedule with `chihiros.set_stir_schedule`; run
times are given in minutes and must be at least 2 minutes apart (the
repetition is picked with a `weekdays` selector):

```yaml
service: chihiros.set_stir_schedule
data:
  device_id: <device id>
  channel: 1
  weekdays:
    - everyday
  points:
    - start: "08:00"
      minutes: 30
    - start: "20:00"
      minutes: 15
```

All services accept a Home Assistant `device` target (`device_id`) in
addition to the raw `entry_id`/`address` fields, so they can be picked from
the UI device selector. Standalone stirrer schedules and full replays when
linking a master pump always use `first_setting: true`, like the vendor app.
Standalone schedules reject `first_setting: false`. Live schedule updates
from a linked pump still carry the flag actually sent to that pump.

### Entity names and grouping

Entity names are available in English, German and Hungarian. Entities declare the
Home Assistant translation key and any placeholders directly. Edit
`custom_components/chihiros/names.py` for entity labels and
`custom_components/chihiros/pump_weekdays.py` for weekday choices, then run
`scripts/sync_translations.py`.

Everyday controls sit under *Controls*, settings under *Configuration*, and
troubleshooting counters under *Diagnostic*. Channel entities start with the
channel (`Pump 1 …`, `Stir channel 1 …`) so they sort together.

### Heater (DYHET / DYH1T)

Heaters expose the controls of the vendor app as ordinary entities:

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
- **Mode** (select) — selects Manual or runs the stored program in Auto
  without changing it.
- **Save heater schedule** (button) — replaces the stored program with up to
  five non-overlapping scenes and selects Auto. Each scene has a start, end
  and target temperature. Equal start and end times mark a scene unused;
  saving with all rows unused clears the stored scenes.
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

The heater does not report its active mode. Home Assistant restores
the last successfully commanded mode as **assumed**, without sending it to the
heater. Until there's a saved successful command, or if a later failed write may
have changed the mode, it shows `unknown`.

**Automatic power increase**, **Backlight**, and **Temperature unit** are
write-only settings. Home Assistant restores their last known values as
assumptions, without sending commands. With nothing to restore, the switches
start off and the unit stays `unknown` until set from Home Assistant.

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

# limit the heating element to 800 W
service: number.set_value
target:
  entity_id: number.chihiros_heater_power
data:
  value: 800

# run the heater's stored schedule
service: select.select_option
target:
  entity_id: select.chihiros_heater_mode
data:
  option: auto
```

The `Alarms` sensor is the automation hook for the device's fault flags — its
state is `ok` while no alarm is active, and otherwise lists the triggered
alarms (`insufficient_water`, `power_too_low`, `water_overheat`,
`needs_cleaning`, `exceeds_protection_temperature`, `heating_failure`,
`sensor_failure`).

### CO2 controllers (DYCO2, DYPCO2, and DYAPRCO2)

To create or delete a daily window, open **Settings → Devices & services**,
find the controller under **Chihiros**, and select **Configure → Add
schedule** or **Remove schedule**. Each window has its own switch, **Start
Time**, and **End Time**. The first window keeps its existing entity IDs.
New windows start disabled.

- The switch enables or disables its window without forgetting the times.
- Like My Chihiros, turn a window off before editing its times, then turn it
  back on to apply them. Edits made while it is off only save the times.
- Windows repeat every day, with no names or weekday selection. You can
  configure up to five windows per controller, including disabled ones.
  Each must start before it ends on the same day. Enabled windows cannot
  overlap or share an endpoint.

Existing schedules above the five-window limit keep their times and entity
IDs. If more than five were enabled, Home Assistant clears the controller
and leaves all windows off. Remove excess windows before adding more.

The APRO's temporary override is not exposed. `DYNCO2` and `DYNSCO2`
are not supported.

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

```yaml
# Replace the example entity IDs with yours.
# With the schedule switch off, set it to open at 12:30 and close at 19:00 every day.
service: time.set_value
target:
  entity_id: time.chihiros_co2_start_time
data:
  time: "12:30:00"
---
service: time.set_value
target:
  entity_id: time.chihiros_co2_end_time
data:
  time: "19:00:00"
---
service: switch.turn_on
target:
  entity_id: switch.chihiros_co2_co2_schedule
```

### Master/slave mirroring (pump → stirrer)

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
  pump's recorded programming on linking; omit the master fields to unlink.
- `chihiros.mirror_stirrer` replays the pump's full recorded programming on
  demand (including the dose-delay frame).
- `chihiros.dose_ml` and `chihiros.reset_dosing_channel` broadcast their
  frames verbatim to linked stirrers; the stirrer treats a broadcast manual
  dose as an immediate stir.

#### Stir-before-dose timing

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
data:
  address: "AA:BB:CC:DD:EE:FF"   # stirrer
  master_address: "11:22:33:44:55:66"
  mirror: false                 # no saved schedule to replay yet

# Program the master — the stirrer follows automatically:
service: chihiros.set_dosing_schedule
data:
  address: "11:22:33:44:55:66"   # pump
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
## Requirements
- a device with bluetooth LE support for sending the commands to the LED
- [uv](https://docs.astral.sh/uv/) for Python environment and dependency management

## Using the CLI

LED brightness arguments use raw per-channel model units, not percentages.
For example, `DYRGBV` accepts RGB maxima `115 130 200`. Generic profiles still
use `0..100`; arbitrary byte values are not accepted as a universal range.

```bash
# setup the environment
uv sync --extra cli

# show help
uv run chihirosctl --help

# discover devices and their address
uv run chihirosctl list-devices

# turn on the device
uv run chihirosctl turn-on <device-address>

# turn off the device
uv run chihirosctl turn-off <device-address>

# manually set the brightness to 100
uv run chihirosctl set-brightness <device-address> 100

# create an automatic timed setting that turns on the light from 8:00 to 18:00 at brightness 100
uv run chihirosctl add-setting <device-address> 8:00 18:00 100

# create a setting for specific weekdays with maximum brightness of 75 and ramp up time of 30 minutes
uv run chihirosctl add-setting <device-address> 9:00 18:00 75 --weekdays monday --weekdays tuesday --ramp-up-in-minutes 30

# manually set the brightness to 60 red, 80 green, 100 blue on RGB models
uv run chihirosctl set-brightness <device-address> 60 80 100

# create an automatic timed setting that turns on the light from 8:00 to 18:00
uv run chihirosctl add-setting <device-address> 8:00 18:00 100 100 100

# create a setting for specific weekdays with maximum brightness of 35, 55, 75 and ramp up time of 30 minutes
uv run chihirosctl add-setting <device-address> 9:00 18:00 35 55 75 --weekdays monday --weekdays tuesday --ramp-up-in-minutes 30

# on true WRGB models, set red, green, blue, and white levels
uv run chihirosctl add-setting <device-address> 9:00 18:00 35 55 75 40

# enable auto mode to activate the created timed settings
uv run chihirosctl enable-auto-mode <device-address>

# explicitly select custom-curve mode instead of sunrise/sunset scenes
uv run chihirosctl enable-auto-mode <device-address> --controller-mode custom_curve

# delete a created setting
uv run chihirosctl remove-setting <device-address> 8:00 18:00

# reset all created settings
uv run chihirosctl reset-settings <device-address>

# clear custom-curve points instead of scenes
uv run chihirosctl reset-settings <device-address> --controller-mode custom_curve

# trigger a manual dose on a dosing pump: channel 1, 2.5 mL
uv run chihirosctl dosing dose <device-address> 1 2.5

# program weekday repetition, daily volume, and timer slots in one connection
uv run chihirosctl dosing program <device-address> 1 08:00:5.5 20:00:5.5 \
    --daily-ml 60 --weekdays monday --weekdays tuesday
uv run chihirosctl dosing schedule <device-address> 1 08:00:5.5 20:00:5.5
uv run chihirosctl dosing active <device-address> 1 --disable
uv run chihirosctl dosing calibrate <device-address> 1 --seconds 5
uv run chihirosctl dosing reset <device-address> 1

# read the pump's counters back
uv run chihirosctl dosing totals <device-address>
uv run chihirosctl dosing today <device-address>

# magnetic stirrer: start/stop, speed/pre-run, and timer schedule
uv run chihirosctl stirrer on <device-address> 1 --seconds 300
uv run chihirosctl stirrer off <device-address> 1
uv run chihirosctl stirrer speed <device-address> 1 20 --pre-seconds 30
uv run chihirosctl stirrer schedule <device-address> 1 08:00:10 20:30:5 --weekdays monday

# heater: update both shared values and select manual mode
uv run chihirosctl heater manual-set <device-address> 26.5 800
# update shared values without changing the active mode
uv run chihirosctl heater set-state <device-address> 24 1000
uv run chihirosctl heater mode <device-address> manual
uv run chihirosctl heater mode <device-address> auto
uv run chihirosctl heater automatic-power <device-address> --disable
uv run chihirosctl heater backlight <device-address> --disable
uv run chihirosctl heater backlight-schedule <device-address> 08:15 21:30 \
    --weekdays monday --weekdays wednesday --weekdays sunday
uv run chihirosctl heater unit <device-address> f
uv run chihirosctl heater protector <device-address> 37
uv run chihirosctl heater calibrate <device-address> 26.0
uv run chihirosctl heater reset-work-time <device-address>

# CO2 controllers (DYCO2, DYPCO2, DYAPRCO2): replace with two daily windows
uv run chihirosctl co2 schedule <device-address> 08:00 10:00 12:30 19:00
# clear the controller schedule
uv run chihirosctl co2 schedule <device-address> 08:00 10:00 12:30 19:00 --disable
# sync the clock without changing the slots
uv run chihirosctl co2 sync-clock <device-address>
```

The CO2 CLI accepts up to five same-day time pairs, including with
`--disable`. It writes directly to the controller using the computer's local
wall clock. It cannot read the schedule or valve position. CLI schedule
changes are not reflected in Home Assistant's remembered settings.

On legacy dosing pumps, CLI `schedule` replaces the old slots without changing
the saved weekday mask or daily volume; it turns off interrupt compensation.
The `--disable` option to `active` clears slots rather than stopping a running
dose. Standalone `active --enable` cannot restore a schedule; use `schedule` to
rewrite the slots or `program` to also set the daily volume and weekday mask.
For a legacy calibration run, use `--seconds 5`.

After upgrading a DYDOSE-8 from Sunday-first, use CLI `program` with
`--daily-ml` and `--weekdays` to replace the saved mask before using `schedule`
or reconnecting the dosing lines. See the [upgrade warning](#scheduling-a-legacy-dosing-pump).

## Protocol

The Bluetooth command format and known modes are documented in
[docs/protocol.md](docs/protocol.md). Corrections in
[issue #133](https://github.com/TheMicDiet/chihiros-led-control/issues/133)
use My Chihiros **2.8.59, versionCode 759**, not 2.8.61. Scripted BLE checks
exercise the production transport, but cannot establish physical-device
compatibility. Official-app HCI comparison on representative hardware remains
required for the changed radio/protection behavior and legacy framing.

## Contributing
Reusable library and CLI code lives in `src/chihiros_led_control/`. The Home
Assistant integration lives in `custom_components/chihiros/` and imports the
vendored runtime copy from `custom_components/chihiros/vendor/` so HACS installs
do not require the top-level package.

Want to help add support for a device that is not listed yet? See
[docs/capturing-ble-traffic.md](docs/capturing-ble-traffic.md) for
step-by-step instructions on recording the Bluetooth traffic between the
official My Chihiros app and the device. Captures like these are how new
device protocols get reverse-engineered.

Set up the development environment with uv:

```bash
uv --cache-dir .uv-cache sync --group dev
uv --cache-dir .uv-cache run --group dev pytest
uv --cache-dir .uv-cache run --group dev pre-commit run --all-files
```

Home Assistant config-flow, service, and lifecycle tests use the `ha-test`
dependency group. Run them when changing files under `custom_components/chihiros/`:

```bash
uv --cache-dir .uv-cache run --group ha-test pytest -m homeassistant
```

Test observable behavior at a boundary: BLE frames, CLI arguments and output,
or Home Assistant services and state. Use literal inline expectations and
simulate hardware without mocking the code under test. See
[Testing Without Chihiros Hardware](docs/testing-without-hardware.md#test-boundaries)
for examples and test placement.

After changing library code, refresh the vendored copy:

```bash
uv --cache-dir .uv-cache run python scripts/sync_vendor.py
uv --cache-dir .uv-cache run python scripts/sync_vendor.py --check
```

For local Home Assistant testing with Docker Compose, see [docs/home-assistant-docker.md](docs/home-assistant-docker.md).
For testing without any Chihiros hardware (fake devices and a scripted BLE transport), see [docs/testing-without-hardware.md](docs/testing-without-hardware.md).

Successful pushes to `main` create an automatic GitHub release after the `HA Validation` workflow passes. The release workflow reads `custom_components/chihiros/manifest.json`, creates a tag named `v<version>`, and uses GitHub generated release notes. If that tag already exists, the release is skipped.

See [docs/architecture.md](docs/architecture.md) for the package layout.
