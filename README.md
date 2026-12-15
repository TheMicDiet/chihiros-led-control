# Chihiros LED Control

Control Chihiros aquarium equipment over Bluetooth Low Energy with [Home Assistant](#home-assistant) or the [Python CLI](#command-line). No vendor app required.

## Supported devices

- [Lights](docs/lights.md) — set brightness, schedules and acclimatization
- [Dosing pumps](docs/dosing-pumps.md) — calibrate, schedule doses and track liquid levels
- [Magnetic stirrers](docs/stirrers.md) — set speeds, run timers and link a pump
- [Heaters](docs/heaters.md) — set temperatures, monitor power and check alarms
- [CO₂ controllers](docs/co2.md) — schedule daily on/off periods

[Check your model’s compatibility](docs/supported-devices.md)

## Home Assistant

[![Open Chihiros in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=themicdiet&repository=chihiros-led-control&category=Integration)

1. Download **Chihiros** in HACS and restart Home Assistant.
2. Open **Settings → Devices & services → Add integration**.
3. Search for **Chihiros** and select your device.

<details>
<summary>Custom HACS repository or manual installation</summary>

**Custom HACS repository:** Add `https://github.com/TheMicDiet/chihiros-led-control` as an **Integration**, then follow the steps above.

**Without HACS:** Copy [`custom_components/chihiros`](custom_components/chihiros) into your Home Assistant `config/custom_components/` folder. Restart Home Assistant and continue from step 2.

</details>

The integration includes an optional dashboard card.
[See screenshots and add the card](docs/dashboard-card.md).

## Command line

Install [uv](https://docs.astral.sh/uv/), then scan for nearby devices from the repository root:

```bash
uv --cache-dir .uv-cache run --extra cli chihirosctl list-devices
```

[CLI setup and examples](docs/cli.md)

---

[Contributing](CONTRIBUTING.md) · [Bluetooth protocol](docs/protocol.md) · [MIT license](LICENSE)

This community project is not affiliated with Chihiros Aquatic Studio.
[Use at your own risk](docs/supported-devices.md#disclaimer).
