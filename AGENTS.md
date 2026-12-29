# Chihiros repository guide

## Code and runtime copies

- `custom_components/chihiros/lib/chihiros_led_control/` is the single canonical location for the BLE drivers (LEDs, dosing pumps, magnetic stirrers, heaters, CO2 controllers, and cooling fans), the `chihirosctl` CLI (`cli.py`), and the scripted BLE test harness (`testing.py`). See [the architecture guide](docs/architecture.md) for family boundaries and state ownership.
- `custom_components/chihiros/` is the Home Assistant integration. It imports that package directly so HACS installs stay self-contained without a vendored copy or sync step. `pyproject.toml` exposes the same directory as the top-level `chihiros_led_control` package and `chihirosctl` entrypoint.

## Device write guardrails

Follow [device write safety](docs/architecture.md#device-write-safety) and [contributor test requirements](CONTRIBUTING.md#device-write-safety). Restore for display only; never invent missing settings or enable unconfirmed channel bytes. Cover rejection and reload with assertions on actual BLE traffic.

## Local validation

Always pass `--cache-dir .uv-cache` to `uv`. The repo defaults to Python 3.14, which CI uses for Home Assistant tests. The library supports Python 3.13.2 and later; keep library code compatible with Ruff's `py313` target. Ruff uses a 120-character line limit and a maximum cyclomatic complexity of 10.

| Task | Command |
| --- | --- |
| Library tests without Home Assistant | `uv --cache-dir .uv-cache run --group test pytest -m 'not homeassistant'` |
| Home Assistant tests | `uv --cache-dir .uv-cache run --group ha-test pytest -m homeassistant` |
| Full suite | `uv --cache-dir .uv-cache run --group dev pytest` |
| Pre-commit checks | `uv --cache-dir .uv-cache run --group lint pre-commit run --all-files` |
| CLI help | `uv --cache-dir .uv-cache run --extra cli chihirosctl --help` |

Each test needs exactly one layer marker: `unit`, `component`, or `integration`. Mark HA-dependent tests with `homeassistant` in addition to their layer. In HA-dependent test modules, call `pytest.importorskip("homeassistant")` before importing HA-only dependencies, including `voluptuous`; pytest imports modules before applying `-m`. Verify dependency isolation in a fresh environment with only the `test` group; an existing `dev` environment can hide missing imports. Put regressions at the lowest public boundary that reproduces the failure. Use real local code and simulated external hardware; do not add mocks, monkeypatching, or assertions about private calls. See [Testing Without Chihiros Hardware](docs/testing-without-hardware.md#test-boundaries) for examples.

`docker compose up` starts Home Assistant with fake Chihiros devices enabled. See [Docker test environment](docs/testing-without-hardware.md#docker-test-environment) for testing with real BLE on Linux.
