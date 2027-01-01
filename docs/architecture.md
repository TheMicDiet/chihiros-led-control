# Architecture

`custom_components/chihiros/lib/chihiros_led_control/` is the single canonical package for the BLE library, `chihirosctl` CLI (`cli.py`), and scripted BLE harness (`testing.py`). `custom_components/chihiros/` imports it directly so HACS installs stay self-contained; `pyproject.toml` exposes the same directory as the top-level package.

## Device architecture

```text
models/profile types
        ↓
registry.py (advertised prefix → DeviceModel)
        ↓
factory.py (DeviceModel.spec → family driver)
        ↓
devices/ (LED, dosing, stirrer, heater, CO2, fan)
        ↓
protocol/ (shared frames plus family codecs)
        ↓
transport.py (BLE lifecycle boundary)
```

Family selection uses `DeviceModel.spec` (`DeviceKind`, `LedProtocol`, `LedFeature`), never display names. Public entrypoints:

```python
from chihiros_led_control import ChihirosDevice, ChihirosFan, create_device
from chihiros_led_control.devices import ChihirosCo2Controller, ChihirosDosingPump, ChihirosHeater, ChihirosMagStirrer
from chihiros_led_control.protocol import co2, dosing, fan, frame, heater, led, notifications, stirrer
```

- `protocol.frame`: framing, message IDs, checksums.
- `protocol.notifications`: parsed notification objects and union.
- `protocol.{led,dosing,fan,stirrer,heater,co2}`: family command builders and parsers.
- Base driver: identity, transport submission, lifecycle, and notification dispatch hooks. Shared dosing builders support stirrer scheduling and master/slave replay.
- `custom_components/chihiros/fake/`: development demo devices running real drivers over an in-memory `FakeTransport`.

## Schedule replacement failures

The BLE protocol has no atomic replacement or rollback readback. `set_schedule` validates the full replacement before resetting, and holds the schedule lock through programming and best-effort cleanup (including cancellation). Only after the reset frame may have been submitted does a failure trigger a cleanup reset.

Custom transports implementing `ScheduleTransport.send` (see `chihiros_led_control.transport`) accept optional `boundary=None`: use `boundary.prelude` on new connections, run `boundary.attempt_prefix` once per attempt before the batch, apply `boundary.write_delay`, and call `boundary.before_write()` synchronously right before submitting `frames[boundary.index]`.

## Home Assistant state policy

| State | Initialization and updates |
| --- | --- |
| Device reports (fan RPM, heater alarms, pump counters) | Start `unknown`; publish when device data arrives. |
| Active operation without readback (lamp Schedule, heater Mode) | Restore last successfully commanded mode per config entry; start `unknown` without one. Clear on ambiguous failure. |
| Write-only config (display unit, protection switches) | Restore valid saved value as assumed; otherwise `unknown`. |
| HA-owned values (quick-dose amount, local dose totals) | Persist and restore normally. |

Lights restore previous on/off, brightness, and color even though schedules run without notifying HA. A restored stirrer command is for display only: it cannot authorize a motor restart on a speed change. VIVID III fans restore preset, speed and temperatures without sending them to the lamp.

### Device write safety

- Restoring an entity must not issue a settings or actuation command. Keep any firmware-required recovery separate and limited to programs explicitly owned by Home Assistant.
- For a partial update, use only a reported or successfully configured companion value. Never promote a display fallback or an unverified legacy default to write authority. Preserve explicit zero and false.
- Resolve companions under the write lock. Validate the entire change **before** any mode switch, reset, motor stop or configuration write. Reject incomplete updates with `ServiceValidationError` naming the paired action. Update the cache only after success.
- Keep unconfirmed channel bytes untouched. To expand a manual control, record the model, firmware, captured command and observed physical effect first.

## State ownership and recovery

- **LEDs:** Mode changes and full replacements share a device lock. Only explicit `enable_auto_mode()` retains in-memory replay authority; reconnects never replay schedules automatically. Opt-in periodic sync offers `off`/`clock` on flash-backed non-Lite LEDs (RTC clock sync only) and adds `full` on Lite LEDs (preserving `last_sent` history if interrupted, with bounded retry), with independent daily time and startup/reconnect triggers.
- **CO₂:** Periods live per config entry on `switch.*_co2_schedule`, locked with recovery. HA records pending clears before writing and always finishes interrupted pending clears immediately when availability returns. Background sync uses the shared `PeriodicSyncScheduler` (default `off`): `off`/`clock` on flash-backed profiles (`DYCO2`, `DYNCO2`/`DYNSCO2`), plus `full` on volatile-RAM profiles (`DYPCO2`, `DYAPRCO2`), with independent daily time and startup/reconnect triggers. Linked CO₂ full sync skips unknown/partial/writing/curve master lights so it never wipes CO₂ scenes.
- **Heaters & stirrers:** Commit local setpoints after successful writes; start/stop and paired settings share a channel lock.
- **Fans:** Start/stop temperature controls share one locked pair. Only confirmed VIVID III pairs may seed later writes; older displayed temperatures are not proof that the user chose them. Last nonzero manual speed persists while off.
- **Dosing & midnight rollover:** Channel lock wraps programming, recording, and mirroring. Persistence failures after a pump write still attempt slave updates. Midnight callbacks keep doses recorded after lazy rollover. Dosing pumps allow opt-in `clock`-only periodic sync (never schedule replay; `chihiros.sync_device` supports `scope: clock` only).
- **Lifecycle & single-attempt writes:** Setup unwinds acquired resources on failure/cancel. Manual dosing, timed calibration, and opaque raw-frame broadcasts use a single transport attempt (no automatic replay).
