# Supported devices

Choose a device family below for its Home Assistant controls. For command-line use, see the [CLI guide](cli.md).

## [Lights](lights.md)

- A Series
- C II (RGB, White)
- Commander 1
- Commander 4
- Commander X
- [LED A2](https://www.chihirosaquaticstudio.com/products/chihiros-a-ii-built-in-bluetooth)
- New C
- RGB+APLUS
- RGB VIVID
- RGB VIVID II
- SEA_LED (WRGB)
- Tiny Terrarium Egg
- Universal WRGB
- [WRGB II](https://www.chihirosaquaticstudio.com/products/chihiros-wrgb-ii-led-built-in-bluetooth) (Regular, Pro, Slim; Pro is true WRGB)
- WRGB VIVID III (true WRGB, including fan speed control and fan RPM/temperature sensors)
- X300 (white/warm)
- Z Light TINY

Scene scheduling is available on supported lamps. Other LED models may work but have not been tested.

## Other devices

| Device | Bluetooth name prefix | Controls |
| --- | --- | --- |
| [Dosing pump](dosing-pumps.md) | `DYDOSE` / `DYDOSED` (four-channel legacy), `DYTDOS` / `DYNDOS` (generic) | Manual doses, schedules, calibration, counters and container levels |
| [Magnetic stirrer](stirrers.md) | `DYMIXR` | Channel switches, speed, pre-run, timers and pump linking |
| [Heater](heaters.md) | `DYHET`, `DYH1T` | Temperature, power, protection, calibration, schedules, display units, runtime and alarms |
| [CO₂ controller](co2.md) | `DYCO2` (Classic), `DYPCO2` (Pro), `DYAPRCO2` (APRO), `DYNCO2` / `DYNSCO2` (linked) | Up to five daily periods; temporary override on `DYAPRCO2`; master-light linking on `DYNCO2` / `DYNSCO2` |
| Standalone cooling fan | `DYFAN`, `DYNFAN` | Manual speed, auto temperature thresholds, timed schedules, alert, calibration, eco mode, and live temperature sensor |

Before connecting a previously programmed DYDOSE-8, read the [upgrade instructions](dosing-pumps.md#scheduling-a-legacy-dosing-pump) and [legacy firmware limits](protocol.md#legacy-dydose--dydosed-firmware).

## Finding controls in Home Assistant

Entity names are available in English, German and Hungarian. Everyday controls sit under *Controls*, settings under *Configuration*, and
troubleshooting counters under *Diagnostic*. Channel entities start with the
channel (`Pump 1 …`, `Stir channel 1 …`) so they sort together.

## Compatibility notes

Protocol research uses Magic App sources, the My Chihiros Flutter binary and Bluetooth captures. A command verified against the app is not necessarily tested on physical hardware.

The Bluetooth command format and known modes are documented in
[the protocol guide](protocol.md). Corrections in
[issue #133](https://github.com/TheMicDiet/chihiros-led-control/issues/133)
use My Chihiros **2.8.59, versionCode 759**, not 2.8.61. Scripted BLE checks
exercise the production transport, but cannot establish physical-device
compatibility. Official-app HCI comparison on representative hardware remains
required for the changed radio/protection behavior and legacy framing.

## Disclaimer

This is an independent, unofficial, community-developed project. It is not
affiliated with, endorsed by, sponsored by, or otherwise associated with
Chihiros Aquatic Studio.

“Chihiros” and any other product names or trademarks referenced by this
project belong to their respective owners.

This software is provided “as is” and without warranties of any kind, whether
express or implied. You use it entirely at your own risk. The authors and
contributors are not responsible for any damage, loss, injury, equipment
malfunction, data loss, or other consequences resulting from the use of this
project, including damage to aquarium equipment, livestock, or other property.
