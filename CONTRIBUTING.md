# Contributing to Chihiros LED Control

Reusable library and CLI code lives in `src/chihiros_led_control/`. The Home
Assistant integration lives in `custom_components/chihiros/` and imports the
vendored runtime copy from `custom_components/chihiros/vendor/` so HACS installs
do not require the top-level package.

See [docs/architecture.md](docs/architecture.md) for the package layout.

## Adding support for a device

Want to help add support for a device that is not listed yet? See
[docs/capturing-ble-traffic.md](docs/capturing-ble-traffic.md) for
step-by-step instructions on recording the Bluetooth traffic between the
official My Chihiros app and the device. Captures like these are how new
device protocols get reverse-engineered.

## Development environment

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

For local Home Assistant testing with Docker Compose, see [the Docker guide](docs/home-assistant-docker.md).
For testing without any Chihiros hardware (fake devices and a scripted BLE transport), see [the hardware-free testing guide](docs/testing-without-hardware.md).

## Updating the vendored library

After changing library code, refresh the vendored copy:

```bash
uv --cache-dir .uv-cache run python scripts/sync_vendor.py
uv --cache-dir .uv-cache run python scripts/sync_vendor.py --check
```

## Home Assistant translations

Entity names are available in English, German and Hungarian. Entities declare the
Home Assistant translation key and any placeholders directly. Edit
`custom_components/chihiros/names.py` for entity labels and
`custom_components/chihiros/pump_weekdays.py` for weekday choices, then run
`scripts/sync_translations.py`.

## Dashboard card

Edit the TypeScript sources in `frontend/`. Rebuild and commit the generated `custom_components/chihiros/www/chihiros-card.js` so HACS users don’t need Node.js.

```bash
npm --prefix frontend ci
npm --prefix frontend run build
npm --prefix frontend run check
```

For dashboard interactions, run the following with Node.js 22 and Docker.
This starts a disposable Home Assistant on `127.0.0.1:8125` using simulated
devices, runs Chromium and removes the container. It does not use your HA config.

```bash
cd frontend
npx playwright install --with-deps chromium
npm run test:e2e
```

## Releases

Successful pushes to `main` create an automatic GitHub release after the `HA Validation` workflow passes. The release workflow reads `custom_components/chihiros/manifest.json`, creates a tag named `v<version>`, and prepends `docs/releases/v<version>.md` (when present) to GitHub's generated release notes. If that tag already exists, it still ensures the release exists.
