# Chihiros LED Control

Control Chihiros aquarium equipment over Bluetooth Low Energy with [Home Assistant](#home-assistant) or the [Python CLI](#command-line). No vendor app required.

## Supported devices

- [Lights](docs/devices.md#lights) — set brightness, schedules and acclimatization
- [Dosing pumps](docs/devices.md#dosing-pumps) — calibrate, schedule doses and track liquid levels
- [Magnetic stirrers](docs/devices.md#magnetic-stirrers) — set speeds, run timers and link a pump
- [Heaters](docs/devices.md#heaters) — set temperatures, monitor power and check alarms
- [CO₂ controllers](docs/devices.md#co2-controllers) — schedule daily on/off periods (plus temporary overrides on `DYAPRCO2` and master-light linking on `DYNCO2` / `DYNSCO2`)
- [Cooling fans](docs/devices.md#cooling-fans) — manual speed, auto temperature thresholds, timed schedules, eco mode and probe calibration (`DYFAN` / `DYNFAN`)

[Check your model’s compatibility](docs/supported-devices.md)

## Home Assistant

<!-- ha-marketplace:exclude-start -->

[![Open Chihiros in the Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=TheMicDiet&repository=chihiros-led-control&category=integration)

On **Home Assistant 2026.11 or later**, use the button above or go to **Settings → Marketplace → Add from link** and enter `TheMicDiet/chihiros-led-control`. Connect GitHub if prompted, then select **Add** and **Install**.

<details>
<summary>Older Home Assistant versions or manual installation</summary>

**Home Assistant 2026.10 or earlier:** [Open this repository in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=TheMicDiet&repository=chihiros-led-control&category=integration), download **Chihiros** and restart Home Assistant.

**Manual installation:** Copy [`custom_components/chihiros`](custom_components/chihiros) into your Home Assistant `config/custom_components/` folder and restart Home Assistant.

</details>

<!-- ha-marketplace:exclude-end -->

After installation, restart if prompted and select your device. If setup doesn’t open automatically, go to **Settings → Devices & services → Add integration → Chihiros**.

Upgrading from v1.x? Read the [v2.0 migration guide](docs/migrating-to-v2.md).

### Dashboard preview

The optional [Chihiros dashboard card](docs/dashboard-card.md) comes with the integration. Here’s how it looks in Home Assistant with simulated devices.

[![Planted aquarium dashboard with a light, fertilizer doser, magnetic stirrer, heater, CO₂ controller and cooling fan, all with schedules configured](docs/images/dashboard/overview.png)](docs/dashboard-card.md)

## Command line

Install [uv](https://docs.astral.sh/uv/), then scan for nearby devices from the repository root:

```bash
uv --cache-dir .uv-cache run --extra cli chihirosctl list-devices
```

[CLI setup and examples](docs/cli.md)

---

[Contributing](CONTRIBUTING.md) · [Migrating to v2.0](docs/migrating-to-v2.md) · [Bluetooth protocol](docs/protocol.md) · [MIT license](LICENSE)

This community project is not affiliated with Chihiros Aquatic Studio.
[Use at your own risk](docs/supported-devices.md#disclaimer).
