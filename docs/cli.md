# Chihiros command line

Use `chihirosctl` over BLE without Home Assistant. See [supported devices](supported-devices.md).

> [!WARNING]
> Before connecting a DYDOSE-8 previously programmed by HA or the CLI, follow the [legacy upgrade notes](devices.md#legacy-dydose--dydosed-notes).

## Setup and discovery

Install [uv](https://docs.astral.sh/uv/), then set up and scan from the repo root:

```bash
uv --cache-dir .uv-cache sync --extra cli
source .venv/bin/activate
chihirosctl --help
chihirosctl list-devices
device="AA:BB:CC:DD:EE:FF"
```

Commands below are independent examples. [Lights](#lights) · [Dosing pumps](#dosing-pumps) · [Magnetic stirrers](#magnetic-stirrers) · [Heaters](#heaters) · [CO₂ controllers](#co2-controllers) · [Cooling fans](#cooling-fans)

## Lights

LED brightness uses **raw per-channel model units**, not percentages (e.g. `DYRGBV` max is `115 130 200`; generic profiles use `0..100`).

On power-limited models, check a blend offline with `chihirosctl power-status DYWPR120 68 120 100 100`.
`exceeds_limit` reports whether the blend would be rejected. The app rounds slider limits, so `140 137 2 0` is allowed on `DYWPR120` even though it displays 140 W against a nominal 138 W.
On VIVID III, `power-status` previews the 110 W display by default. Pass `--fan-present` to preview the 180 W display. This does not change the allowed levels or control the fan.
On these models, `set-brightness` requires a level for every channel, including explicit zeros for channels you want off. In Python, partial writes are allowed only while the driver knows the current manual blend on the same connection. Use `set_auto_curve` instead of incremental `set_auto_point` so the entire blend can be checked.

```bash
chihirosctl turn-on "$device"
chihirosctl turn-off "$device"

# Manual brightness: single (white), RGB, or WRGB
chihirosctl set-brightness "$device" 100
chihirosctl set-brightness "$device" 60 80 100
chihirosctl set-brightness "$device" 68 120 100 100

# Add schedules (single, RGB with weekdays/ramp, or true WRGB)
chihirosctl add-setting "$device" 8:00 18:00 100
chihirosctl add-setting "$device" 9:00 18:00 35 55 75 --weekdays monday --weekdays tuesday --ramp-up-in-minutes 30
chihirosctl add-setting "$device" 9:00 18:00 35 55 75 40

# Activate auto mode (scenes by default, or custom curve)
chihirosctl enable-auto-mode "$device"
chihirosctl enable-auto-mode "$device" --controller-mode custom_curve

# Remove one schedule or clear all (scenes or custom curve)
chihirosctl remove-setting "$device" 8:00 18:00
chihirosctl reset-settings "$device"
chihirosctl reset-settings "$device" --controller-mode custom_curve
```

## Dosing pumps

On legacy pumps, `schedule` clears old slots without changing weekday mask or daily volume and requires `--compensate` or `--no-compensate`. On other pumps it changes only the slots. `program` requires the same choice whenever it writes activation settings; an active DYDOSE daily-volume-only update does not write activation settings. On legacy pumps, `active --disable` clears slots (it does not stop a running dose), and `active --enable` cannot restore them. Use `program` with `--daily-ml` and `--weekdays` to reprogram a DYDOSE-8 after upgrading. Use `--seconds 5` for legacy calibration.

`dose` and `calibrate` run the pump — double-check channel and amount. The examples below leave interrupt compensation off; choose `--compensate` instead if you want to enable it.

```bash
chihirosctl dosing dose "$device" 1 2.5
chihirosctl dosing program "$device" 1 08:00:5.5 20:00:5.5 \
    --daily-ml 11 --weekdays monday --weekdays tuesday --no-compensate
chihirosctl dosing schedule "$device" 1 08:00:5.5 20:00:5.5 --no-compensate
chihirosctl dosing active "$device" 1 --disable --no-compensate
chihirosctl dosing calibrate "$device" 1 --seconds 5
chihirosctl dosing reset "$device" 1
chihirosctl dosing channel-color "$device" 1 3
chihirosctl dosing totals "$device"
chihirosctl dosing today "$device"
```

## Magnetic stirrers

Dosing and stirrer commands support channels 1–4. `speed` writes speed and `--pre-seconds` together. `schedule` now requires `--pre-seconds` too: supply the channel's existing pre-run (0 if disabled). This checks duration and overlap without changing that setting.

**Breaking change:** `stirrer schedule` now describes points as `HH:MM:SECONDS`, not `HH:MM:MINUTES`. Existing commands send the same duration to the device: `08:00:5` runs for five seconds. For five minutes, use `08:00:300`. Check scripts against the 999-second limit including pre-run.

```bash
chihirosctl stirrer on "$device" 1 --seconds 300
chihirosctl stirrer off "$device" 1
chihirosctl stirrer speed "$device" 1 20 --pre-seconds 30
chihirosctl stirrer schedule "$device" 1 08:00:10 20:30:5 --weekdays monday --pre-seconds 30
```

## Heaters

```bash
chihirosctl heater manual-set "$device" 26.5 800   # update shared values & select manual
chihirosctl heater set-state "$device" 24 1000     # update shared values, keep mode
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

Accepts up to 5 same-day pairs using the computer's local clock. Cannot read back schedules or valve state, and changes aren't reflected in HA's saved state.

```bash
chihirosctl co2 schedule "$device" 08:00 10:00 12:30 19:00
chihirosctl co2 schedule "$device" 08:00 10:00 12:30 19:00 --disable
chihirosctl co2 sync-clock "$device"
chihirosctl co2 override "$device" 30 --on        # DYAPRCO2 only
chihirosctl co2 cancel-override "$device"         # DYAPRCO2 only
```

## Cooling fans

```bash
chihirosctl fan set-speed "$device" 60            # 0-100%
chihirosctl fan set-temps "$device" 24 28         # auto stop/start °C
chihirosctl fan set-alert "$device" 35            # over-temp alert °C
chihirosctl fan set-eco "$device" --enable
```
