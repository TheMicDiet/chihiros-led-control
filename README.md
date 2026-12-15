# Chihiros LED Control

Control Chihiros aquarium equipment over Bluetooth Low Energy from **Home Assistant**
or the **Python CLI**. No vendor app required.

## Supported devices

See the [model list and compatibility notes](docs/supported-devices.md), or open a Home Assistant guide:

- [Lights](docs/lights.md) — brightness, schedules and acclimatization
- [Dosing pumps](docs/dosing-pumps.md) — calibration, schedules and container levels
- [Magnetic stirrers](docs/stirrers.md) — speed, timers and pump linking
- [Heaters](docs/heaters.md) — temperature, power and alarms
- [CO₂ controllers](docs/co2.md) — daily on/off periods

> [!WARNING]
> **Upgrading a DYDOSE-8 previously programmed by Home Assistant or the CLI?**
> Disable its channels before connecting. Old schedules can run on the wrong days.
> Follow the [pump upgrade instructions](docs/dosing-pumps.md#scheduling-a-legacy-dosing-pump).

## Home Assistant

[![Open Chihiros in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=themicdiet&repository=chihiros-led-control&category=Integration)

1. Open the link above, or add `https://github.com/TheMicDiet/chihiros-led-control` as a custom **Integration** repository in HACS.
2. Download **Chihiros** and restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration → Chihiros** and select your device.

Without HACS, copy `custom_components/chihiros` into your Home Assistant `config/custom_components/` folder, then restart and follow step 3.

The optional [dashboard card](docs/dashboard-card.md) comes with the integration. See the guide for setup and screenshots.

## Command line

With [uv](https://docs.astral.sh/uv/) installed, run this from the repository root to discover nearby devices:

```bash
uv --cache-dir .uv-cache run --extra cli chihirosctl list-devices
```

[CLI examples](docs/cli.md) · [Contributing](CONTRIBUTING.md) · [Bluetooth protocol](docs/protocol.md)

Unofficial community project, not affiliated with Chihiros Aquatic Studio. Use at your own risk. [Disclaimer](docs/supported-devices.md#disclaimer) · [MIT license](LICENSE)
