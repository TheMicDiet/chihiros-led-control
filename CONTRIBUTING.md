# Contributing to Chihiros LED Control

Reusable library, CLI, and scripted BLE test harness code lives in
`custom_components/chihiros/lib/chihiros_led_control/`. The Home Assistant
integration lives in `custom_components/chihiros/` and imports that canonical
package directly so HACS installs stay self-contained without a duplicate copy.

See [docs/architecture.md](docs/architecture.md) for the package layout.

## Adding support for a device

Want to help add support for a device that is not listed yet? See
[docs/capturing-ble-traffic.md](docs/capturing-ble-traffic.md) for
step-by-step instructions on recording the Bluetooth traffic between the
official My Chihiros app and the device. Captures like these are how new
device protocols get reverse-engineered.

## Device write safety

Follow the [device write rules](docs/architecture.md#device-write-safety) for every new control, including CLI and card actions. In the existing CI test suites, cover cold start, reload and partial updates with simulated BLE. Assert **no unintended command** on restore or rejection, then check the exact payload after an explicit paired update. Test the first unsupported channel as well as the last supported one. A new channel count or payload needs hardware evidence, not just space in the frame.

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
simulate hardware without mocking the code under test. See [Testing Without Chihiros Hardware](docs/testing-without-hardware.md) for
boundary rules, fake devices, the scripted BLE transport, and [Docker Compose setup](docs/testing-without-hardware.md#docker-test-environment).

## Home Assistant translations

Entity names, config flows, options, issues, and exceptions live directly in
`custom_components/chihiros/translations/` (`en.json`, `de.json`, `hu.json`).
English service text comes from `services.yaml`.

Dashboard card-only strings live in `frontend/locales/` (`en.json`, `de.json`,
`hu.json`), while shared labels are imported directly from the Home Assistant
translation JSON files at build time (`npm --prefix frontend run build`).
Partial translations for new languages fall back per key to English, while
`de.json` and `hu.json` are kept complete. Run `tests/test_translations.py` to
check key parity, list lengths, placeholders, and service alignment across both
sets of files.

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
