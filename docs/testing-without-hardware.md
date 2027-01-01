# Testing Without Chihiros Hardware

Test real production code at its public boundaries. Simulate the external BLE peripheral in memory; do not mock or monkeypatch drivers, services, entities, clocks, or storage.

## Test boundaries

Each test needs exactly one layer marker. Mark Home Assistant tests with `homeassistant` as well.

| Marker | Boundary | Expect |
| --- | --- | --- |
| `unit` | BLE codecs, model detection, validation | Literal wire bytes, decoded fields, or validation error |
| `component` | Driver + transport, CLI, maintenance commands | Ordered GATT transcript, notifications, output, or files |
| `integration` | Real HA config flows, services, lifecycle | Published state, reload behavior, service errors, or GATT traffic |

- HA-dependent modules must call `pytest.importorskip("homeassistant")` before importing HA-only dependencies (including `voluptuous`).
- Keep expected values inline as literals; never generate expected bytes with the encoder under test.
- Put each scenario at the lowest public boundary that reproduces the failure.

```bash
uv --cache-dir .uv-cache run --group test pytest -m 'not homeassistant'
uv --cache-dir .uv-cache run --group ha-test pytest -m homeassistant
uv --cache-dir .uv-cache run --group dev pytest
```

## Docker test environment

Docker Compose mounts `custom_components/chihiros` into `/config/custom_components/chihiros` with fake devices enabled (`CHIHIROS_FAKE_DEVICES=1`):

```bash
docker compose up
```

Open <http://localhost:8123>, complete onboarding, and add **Chihiros** under **Settings → Devices & services → Add integration**. Set `CHIHIROS_FAKE_DEVICES=0` to disable fake devices.

- **Real Bluetooth on Linux:** `docker compose -f docker-compose.bluetooth.yml up` (host networking, `NET_ADMIN`/`NET_RAW` capabilities, `/run/dbus` read-only).
- **Reset local HA state:** Stop the container and remove generated files under `dev/homeassistant/config/` while keeping `configuration.yaml`.

## Home Assistant demo devices

`custom_components/chihiros/fake/` runs the real family drivers over an in-memory `FakeTransport` with compact clock-driven simulators. Add new families by extending `FAKE_DEVICES`.

- **Lights:** `DYNW60`, `DYWPRO60`, `DYNA2`, `DYVVD3` (with fan/temps), `DYA`, `DYC`, `DYARGB`, `DYREE`, `DYRGBV`, `DYSEA`, `DYONE`, `DYTWO`, `DYNLED`
- **Dosing pumps:** `DYDOSE` (2/4 ch), `DYTDOS` (2/4 ch) with manual doses and counters
- **Stirrers:** `DYMIXR` (switches, speed/pre-run, timer schedules)
- **Heaters:** `DYHET` (shared target/power, mode, units, alarms, runtime)
- **CO₂ controllers:** `DYCO2`, `DYPCO2`, `DYAPRCO2` (multi-window daily schedules), `DYNCO2`, `DYNSCO2` (linked)
- **Cooling fans:** `DYFAN` (manual, auto thresholds, timed schedules, eco, temps)

Simulated lamps recompute channel levels each minute in HA's time zone; simulated heaters update measured power immediately and water temperature each minute (drawing no power outside saved Auto periods).

## Home Assistant Bluetooth proxy tests

`tests/ha_peripheral.py` registers an in-memory Bluetooth proxy through HA's Bluetooth API so config flows, services, registries, drivers, and the BLE transport all run unchanged. Per-family `tests/test_ha_*.py` suites (built on `tests/ha_harness.py`) assert public HA state and GATT writes.

## Scripted BLE transport

`custom_components/chihiros/lib/chihiros_led_control/testing.py` provides `ScriptedTransport`, feeding scripted bytes through the production `BleTransport` (connection setup, retries, locking, idle disconnect, pacing, and notification parsing).

```python
import asyncio

from chihiros_led_control import ChihirosDevice
from chihiros_led_control.models import DeviceModel, LedSpec, WHITE_CHANNELS
from chihiros_led_control.testing import ScriptedBLEDevice, ScriptedTransport


async def run() -> None:
    transport = ScriptedTransport()
    transport.expect(90, 4, [1], respond=[bytes.fromhex("5b 1b 0a 00 01 0a 01 ff")])
    device = ChihirosDevice(
        ScriptedBLEDevice(transport.name, transport.address),
        DeviceModel("Test", (), LedSpec(WHITE_CHANNELS)),
        transport=transport,
    )
    await device.query_status()
    await device.disconnect()
    print(device.last_runtime_notification)
    print([command.hex() for command in transport.writes])


asyncio.run(run())
```

Rules match `(command_id, mode, optional prefix)` ignoring message IDs and checksums. Use `fail=True` to simulate write errors, `realtime=False` to skip waits, and `pause(...)` to hold a GATT operation for concurrency tests. See `tests/test_scripted_transport.py`.

## Replay checks and real BLE

Run `uv --cache-dir .uv-cache run --no-sync python scripts/verify_manual_dose.py` to explore bounded ambiguous BLE writes for manual doses, calibration, and raw slave broadcasts. Automated suites cannot prove radio or firmware behavior — capture official-app traffic per [capturing-ble-traffic.md](capturing-ble-traffic.md) for physical hardware verification.
