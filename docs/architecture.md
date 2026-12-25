# Architecture

`custom_components/chihiros/lib/chihiros_led_control/` is the single canonical
location for the reusable Python library, CLI (`cli.py`), and scripted BLE test
harness (`testing.py`). Home Assistant code lives in
`custom_components/chihiros/` and imports it directly so HACS installs stay
self-contained without maintaining a separate vendored copy. `pyproject.toml`
exposes the same directory as the top-level `chihiros_led_control` package and
the `chihirosctl` CLI entrypoint.


## Device architecture

The runtime follows a metadata-driven family flow:

```text
models/profile types
        ↓
registry.py (advertised prefix → DeviceModel)
        ↓
factory.py (DeviceModel.spec → family driver)
        ↓
devices/ (LED, dosing, stirrer, heater, CO2)
        ↓
protocol/ (shared frames plus family codecs)
        ↓
transport.py (BLE lifecycle boundary)
```

`DeviceModel.spec` separates product identity from behavior. `DeviceKind`,
`LedProtocol`, and `LedFeature` are discriminators; family selection never
uses a display name. `ChihirosDevice` remains the public LED client, while
dosing pumps, magnetic stirrers, heaters, CO2 controllers, and standalone cooling fans are selected as
separate family drivers.

`custom_components/chihiros/lib/chihiros_led_control/` is the canonical package
imported by both Home Assistant and the standalone CLI/package distribution.

## Manual-dose replay verification

Run `uv --cache-dir .uv-cache run --no-sync python scripts/verify_manual_dose.py`
to explore bounded Bluetooth write failures through the real manual-dose retry
path, counting accepted run frames in a bounded simulation. It does not verify
physical device behavior or caller-initiated retries.

## Public module boundaries

Applications resolve devices through the package-level exports:

```python
from chihiros_led_control import ChihirosDevice, ChihirosFan, create_device
from chihiros_led_control.devices import ChihirosCo2Controller, ChihirosDosingPump, ChihirosHeater, ChihirosMagStirrer
from chihiros_led_control.protocol import frame, notifications
from chihiros_led_control.protocol import co2, dosing, fan, heater, led, stirrer
```

`protocol.frame` owns framing, message IDs, and checksums. `protocol.notifications`
owns notification value objects and the parsed-notification union. `protocol.led`,
`.dosing`, `.fan`, `.stirrer`, `.heater`, and `.co2` own family command and parser behavior. The
base driver owns only identity, transport submission, lifecycle, and notification
dispatch hooks; family drivers own parsing and persistent notification state.
Shared dosing wire builders support stirrer scheduling and master/slave replay
without making the stirrer a dosing-pump client. The old monolithic client and
codec modules are not compatibility entry points.

Home Assistant development fakes live under `custom_components/chihiros/fake/`
and run the real family drivers over an in-memory `FakeTransport` with compact
clock-driven simulators for LEDs and heaters (plus counter/telemetry responders
for dosing pumps and standalone fans).
## Schedule replacement failures

The BLE protocol exposes reset and add operations but no atomic replacement or
reliable read-back suitable for rollback. `set_schedule` validates the complete
replacement before resetting the device. The driver holds its schedule lock
through programming and best-effort cleanup, including cancellation, so a
failed replacement cannot later clear a newer writer's schedule. Waiting for BLE,
connecting, and syncing the clock do not invalidate an existing schedule. Only
when the reset frame is submitted can a failed replacement justify another reset
to clear partial programming. Even a rejected GATT write may have reached the
device; if cleanup also fails, the hardware contents remain uncertain.

**Custom Python transports:** Ordinary commands still call `send(frames, *,
attempts, notification_wait)`. To support LED schedule edits, controller changes,
Lite replay batches, CO2 schedule writes, and mode uncertainty tracking,
implement `ScheduleTransport.send` (see `chihiros_led_control.transport`): accept the
optional `boundary=None` keyword.
When provided, use `boundary.prelude` instead of the usual prelude on every new
connection for this batch. If `boundary.attempt_prefix` is set, call it once per
attempt after connecting and write its frame before the batch, even if the
batch is otherwise empty. Apply `boundary.write_delay` when set. After local
checks, call `boundary.before_write()` synchronously just before submitting
`frames[boundary.index]` on each attempt. The zero-based index excludes
prelude and prefix frames. Do not notify while queued or connecting. This
preserves replay for unrelated operations and lets the driver
distinguish a pre-submission error from an ambiguous write. The built-in BLE and
scripted transports implement this contract.

## Home Assistant state policy

Choose how to initialize an entity from what it represents, not its device family:

| State | Initialization and updates |
| --- | --- |
| Device reports (fan RPM, heater alarms, pump counters) | Start `unknown`; publish device data when it arrives. A stored schedule is not a report of the active mode, and zero RPM does not identify the fan preset. |
| Active operation without readback (lamp Schedule, heater Mode) | Restore the last successfully commanded mode; start `unknown` without one. Never infer mode from settings, schedule points, or a driver default. |
| Write-only configuration (display unit, protection switches) | Restore only a valid saved value and mark it assumed; otherwise start `unknown`. Driver defaults used to construct a command do not establish device state. |
| Home Assistant-owned values (quick-dose amount, local dose totals) | Persist and restore normally. No device confirmation is expected. |

`unknown` means there is no state value to publish; availability separately
tracks whether a device is reachable. Restore entity state without re-sending
settings. Reapplying settings to hardware is a separate policy, not state
restoration. Home Assistant keeps mode history per config entry, independent of
entity state and the driver's schedule replay state. This avoids treating a
legacy displayed default as a successful command. A failure before a possibly
mode-changing frame leaves that history intact. A failure or cancellation after
one may have been submitted clears the history and shows `unknown` until the
next successful mode command.

Other entities still have legacy behavior:

- **Lights** restore their previous on/off state along with brightness and color.
  Separate the remembered manual settings from active output before changing
  restoration; a running schedule can change output without notifying HA.
- **Stirrers** restore the last manual start/stop command, not actual motion.
  That flag also controls whether a speed edit reissues a manual run. Separate
  the displayed state from this write decision before changing restoration.
- **VIVID III fans** restore the last preset and speed, reapply saved Auto, and
  re-send the saved thresholds. Verify hardware retention before changing that
  replay policy. The RPM sensor already reports actual speed independently.

## State ownership and recovery

- LED mode changes and full schedule/curve replacements share a device lock in
  Home Assistant. Only successful full replacements retain reconnect replay
  authority. The library and CLI also retain incremental scene edits, which
  relinquish replay authority before writing.
- CO2 stores all periods per config entry and exposes them on a single
  `switch.co2_schedule` entity. Editing individual periods uses
  `chihiros.set_co2_schedule`, while toggling the switch enables or disables
  the complete saved set under the same lock used for recovery. Before writing,
  Home Assistant records which windows may need clearing if it stops
  mid-update. First or renewed availability replays the enabled set only on
  profiles with known volatile slots. Pending clears take precedence; routine
  clock sync never changes slots.
- Heater and stirrer controls commit local setpoints after successful writes.
  Start/stop and paired stirrer settings share the same channel lock. A failed
  or cancelled BLE batch can still have partially changed physical state.
- Fan temperature controls share one locked start/stop pair. Startup restoration
  snapshots the saved pair once, including a disabled partner. Only successful
  user commands supersede queued fan Auto or temperature restoration. The shared
  restore remains active while either temperature number is present; removing
  the last number cancels and awaits it. Renaming the sole enabled number resumes an unfinished snapshot on
  re-addition. The fan's Auto restore also resumes after an entity-ID rename,
  without resetting command revisions; unloading still cancels pending restores.
  The fan also persists its last nonzero manual speed while off.
- Pump and stirrer programming derive first-of-day flags while holding the
  channel lock through programming, recording, and mirroring. Only an actual
  daily-volume setting consumes the stamp. Once a pump write succeeds, a local
  persistence error does not prevent attempts to update every linked slave;
  service errors distinguish storage and mirror failures from pump failure.
- Midnight callbacks preserve doses already recorded after lazy date rollover.
  Reset scheduling survives persistence errors and stops when the entry closes.
- Setup registers cleanup as resources are acquired, unwinding subscriptions,
  timers, platforms, services, and the client if loading fails or is cancelled.

Manual dosing, timed calibration, and opaque raw-frame sends use a single
transport attempt. A failed write can already have been accepted, so raw
master/slave broadcasts are not automatically replayed. Structured idempotent
programming retains its normal retry budget. None of these policies establishes
physical device behavior or makes caller-initiated retries safe.
