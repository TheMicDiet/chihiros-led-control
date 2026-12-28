# Supported devices

See [devices.md](devices.md) for Home Assistant controls and [cli.md](cli.md) for command-line usage.

## [Lights](devices.md#lights)

- A Series, A2 Max, C II (RGB, White), ECO Ping, FSeries, LED DIMMER Lite, New C
- Commander 1, Commander 4, Commander X
- [LED A2](https://www.chihirosaquaticstudio.com/products/chihiros-a-ii-built-in-bluetooth), Magnetic Light, Magnetic Light 2, Tiny Terrarium Egg, Z Light TINY
- RGB+APLUS, RGB VIVID, RGB VIVID II, NOVA (8-channel marine), Universal WRGB, VIVID mini
- [WRGB II](https://www.chihirosaquaticstudio.com/products/chihiros-wrgb-ii-led-built-in-bluetooth) (Regular, Pro, Slim; Pro is true WRGB)
- WRGB VIVID III (true WRGB, fan speed control, RPM/temperature sensors)
- X300 (white/warm)

Scene scheduling is available on supported lamps. Other LED models may work but are untested.

## Other devices

| Device | Bluetooth name prefix | Controls |
| --- | --- | --- |
| [Dosing pump](devices.md#dosing-pumps) | `DYDOSE` / `DYDOSED` (4-ch legacy), `DYTDOS` / `DYNDOS` (generic) | Manual doses, schedules, calibration, counters, container levels |
| [Magnetic stirrer](devices.md#magnetic-stirrers) | `DYMIXR` | Channel switches, speed, pre-run, timers, pump linking |
| [Heater](devices.md#heaters) | `DYHET`, `DYH1T` | Temperature, power, protection, calibration, schedules, units, runtime, alarms |
| [CO₂ controller](devices.md#co2-controllers) | `DYCO2`, `DYPCO2`, `DYAPRCO2`, `DYNCO2` / `DYNSCO2` (linked) | Up to 5 daily periods; APRO override; master-light linking |
| [Cooling fan](devices.md#cooling-fans) | `DYFAN`, `DYNFAN` | Manual speed, auto thresholds, timed schedules, eco mode, alert, calibration, temperatures |

Before connecting a previously programmed DYDOSE-8, read the [legacy upgrade notes](devices.md#legacy-dydose--dydosed-notes) and [legacy firmware limits](protocol.md#legacy-dydose--dydosed-firmware).

## Finding controls in Home Assistant

Entity names are available in English, German, and Hungarian. Everyday controls live under *Controls*, settings under *Configuration*, and counters/timestamps under *Diagnostic*. Channel entities are prefixed (`Pump 1 …`, `Stir channel 1 …`).

## Compatibility notes

Protocol support is derived from vendor apps and Bluetooth captures (see [protocol.md](protocol.md)). A command verified against the app is not necessarily tested on physical hardware.

## Disclaimer

This is an independent, unofficial, community-developed project, not affiliated with or endorsed by Chihiros Aquatic Studio. “Chihiros” and other product names/trademarks belong to their respective owners.

This software is provided “as is” without warranty of any kind. Use it at your own risk; authors and contributors are not responsible for any damage, loss, equipment malfunction, or harm to aquarium equipment or livestock.
