# Chihiros command line

Use `chihirosctl` from a computer with Bluetooth Low Energy. You don’t need Home Assistant. See the [supported models](supported-devices.md).

> [!WARNING]
> Before connecting a DYDOSE-8 previously programmed by Home Assistant or the CLI,
> follow the [upgrade instructions](dosing-pumps.md#scheduling-a-legacy-dosing-pump).

## Setup and discovery

Install [uv](https://docs.astral.sh/uv/). From the repository root, set up the CLI and activate its environment (Bash or Zsh):

```bash
uv --cache-dir .uv-cache sync --extra cli
source .venv/bin/activate
chihirosctl --help
chihirosctl list-devices
```

Set `device` to the address returned by the scan for the device you want to control. The commands below are independent examples, not a script to run in sequence.

```bash
device="AA:BB:CC:DD:EE:FF"
```

[Lights](#lights) · [Dosing pumps](#dosing-pumps) · [Magnetic stirrers](#magnetic-stirrers) · [Heaters](#heaters) · [CO₂ controllers](#co2-controllers)

## Lights

LED brightness arguments use raw per-channel model units, not percentages.
For example, `DYRGBV` accepts RGB maxima `115 130 200`. Generic profiles still
use `0..100`; arbitrary byte values are not accepted as a universal range.

```bash
# turn on the device
chihirosctl turn-on "$device"

# turn off the device
chihirosctl turn-off "$device"

# manually set the brightness to 100
chihirosctl set-brightness "$device" 100

# create an automatic timed setting that turns on the light from 8:00 to 18:00 at brightness 100
chihirosctl add-setting "$device" 8:00 18:00 100

# create a setting for specific weekdays with maximum brightness of 75 and ramp up time of 30 minutes
chihirosctl add-setting "$device" 9:00 18:00 75 --weekdays monday --weekdays tuesday --ramp-up-in-minutes 30

# manually set the brightness to 60 red, 80 green, 100 blue on RGB models
chihirosctl set-brightness "$device" 60 80 100

# create an automatic timed setting that turns on the light from 8:00 to 18:00
chihirosctl add-setting "$device" 8:00 18:00 100 100 100

# create a setting for specific weekdays with maximum brightness of 35, 55, 75 and ramp up time of 30 minutes
chihirosctl add-setting "$device" 9:00 18:00 35 55 75 --weekdays monday --weekdays tuesday --ramp-up-in-minutes 30

# on true WRGB models, set red, green, blue, and white levels
chihirosctl add-setting "$device" 9:00 18:00 35 55 75 40

# enable auto mode to activate the created timed settings
chihirosctl enable-auto-mode "$device"

# explicitly select custom-curve mode instead of sunrise/sunset scenes
chihirosctl enable-auto-mode "$device" --controller-mode custom_curve

# delete a created setting
chihirosctl remove-setting "$device" 8:00 18:00

# reset all created settings
chihirosctl reset-settings "$device"

# clear custom-curve points instead of scenes
chihirosctl reset-settings "$device" --controller-mode custom_curve
```

## Dosing pumps

On legacy dosing pumps, CLI `schedule` replaces the old slots without changing
the saved weekday mask or daily volume; it turns off interrupt compensation.
The `--disable` option to `active` clears slots rather than stopping a running
dose. Standalone `active --enable` cannot restore a schedule; use `schedule` to
rewrite the slots or `program` to also set the daily volume and weekday mask.
For a legacy calibration run, use `--seconds 5`.

After upgrading a DYDOSE-8 from Sunday-first, use CLI `program` with
`--daily-ml` and `--weekdays` to replace the saved mask before using `schedule`
or reconnecting the dosing lines. See the [upgrade warning](dosing-pumps.md#scheduling-a-legacy-dosing-pump).

The `dose` and `calibrate` commands run the pump. Check the channel and amount before sending a command.

```bash
# trigger a manual dose on a dosing pump: channel 1, 2.5 mL
chihirosctl dosing dose "$device" 1 2.5

# program weekday repetition, daily volume, and timer slots in one connection
chihirosctl dosing program "$device" 1 08:00:5.5 20:00:5.5 \
    --daily-ml 11 --weekdays monday --weekdays tuesday
chihirosctl dosing schedule "$device" 1 08:00:5.5 20:00:5.5
chihirosctl dosing active "$device" 1 --disable
chihirosctl dosing calibrate "$device" 1 --seconds 5
chihirosctl dosing reset "$device" 1
chihirosctl dosing channel-color "$device" 1 3

# read the pump's counters back
chihirosctl dosing totals "$device"
chihirosctl dosing today "$device"
```

## Magnetic stirrers

```bash
# magnetic stirrer: start/stop, speed/pre-run, and timer schedule
chihirosctl stirrer on "$device" 1 --seconds 300
chihirosctl stirrer off "$device" 1
chihirosctl stirrer speed "$device" 1 20 --pre-seconds 30
chihirosctl stirrer schedule "$device" 1 08:00:10 20:30:5 --weekdays monday
```

## Heaters

```bash
# heater: update both shared values and select manual mode
chihirosctl heater manual-set "$device" 26.5 800
# update shared values without changing the active mode
chihirosctl heater set-state "$device" 24 1000
chihirosctl heater mode "$device" manual
chihirosctl heater mode "$device" auto
chihirosctl heater automatic-power "$device" --disable
chihirosctl heater backlight "$device" --disable
chihirosctl heater backlight-schedule "$device" 08:15 21:30 \
    --weekdays monday --weekdays wednesday --weekdays sunday
chihirosctl heater unit "$device" f
chihirosctl heater protector "$device" 37
chihirosctl heater calibrate "$device" 26.0
chihirosctl heater reset-work-time "$device"
```

## CO2 controllers

The CO2 CLI accepts up to five same-day time pairs, including with
`--disable`. It writes directly to the controller using the computer's local
wall clock. It cannot read the schedule or valve position. CLI schedule
changes are not reflected in Home Assistant's remembered settings.

```bash
# Replace the schedule with two daily windows
chihirosctl co2 schedule "$device" 08:00 10:00 12:30 19:00
# Clear the controller schedule
chihirosctl co2 schedule "$device" 08:00 10:00 12:30 19:00 --disable
# Sync the clock without changing the slots
chihirosctl co2 sync-clock "$device"
# Start or cancel a temporary override on APRO (DYAPRCO2) controllers
chihirosctl co2 override "$device" 30 --on
chihirosctl co2 cancel-override "$device"
```

## Standalone cooling fans

```bash
# Set manual fan speed (0-100%)
chihirosctl fan set-speed "$device" 60
# Set auto-mode stop/start temperature thresholds (°C)
chihirosctl fan set-temps "$device" 24 28
# Set over-temperature alert threshold (°C)
chihirosctl fan set-alert "$device" 35
# Toggle eco mode
chihirosctl fan set-eco "$device" --enable
```
