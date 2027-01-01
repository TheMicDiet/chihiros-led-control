# Chihiros Bluetooth Protocol

Application-level BLE protocol derived from vendor apps (including My Chihiros 2.8.59), firmware inspection, and Bluetooth captures. Command framing and app routing do not guarantee behavior on every physical revision — verify against hardware captures when adding or changing models.

## BLE Transport

Most devices use a Nordic UART-style service:

| Purpose | UUID |
| --- | --- |
| Service | `6e400001-b5a3-f393-e0a9-e50e24dcca9e` |
| Write / RX | `6e400002-b5a3-f393-e0a9-e50e24dcca9e` |
| Notify / TX | `6e400003-b5a3-f393-e0a9-e50e24dcca9e` |
| CCCD | `00002902-0000-1000-8000-00805f9b34fb` |

Enable notifications by writing `01 00` to the TX CCCD. Legacy paths may instead expose `0000ffe1-0000-1000-8000-00805f9b34fb` (shared write/notify — do not mix with Nordic UART) or `0000ffab-0000-1000-8000-00805f9b34fb` (AT). `8ec90003-f315-4f60-9fb8-838830daea50` is DFU only.

- **Write pacing:** Use write-with-response when advertised (fallback to no-response on legacy endpoints), then wait **30 ms** after write completion. The app's normal queue filters out `0x5f` frames.
- **Connection lifetime:** One GATT connection is reused across transactions. Prelude (`0x5a/0x04 [1]` + `0x5a/0x09` time sync) runs once per connection. Idle timeout is 120 s; failures, cancellations, explicit `disconnect()`, HA unload, and CLI exit tear down immediately.

## Frame Format

| Offset | Name | Description |
| ---: | --- | --- |
| `0` | Command ID | Common values: `0x5a`, `0xa5`, `0x5f` |
| `1` | TX marker | `0x01` for transmitted commands |
| `2` | Length | `parameter_count + 5` (total frame length is `parameter_count + 7`) |
| `3..4` | Message ID | Big-endian incrementing counter |
| `5` | Mode | Sub-command byte |
| `6..n-2` | Parameters | Command payload |
| `n-1` | Checksum | XOR/BCC over bytes `1..n-2` |

- **Message IDs:** High and low bytes skip **only** `0x5a` (`0x59` → `0x5b`, `0xffff` → `0x0001`). Payload bytes and checksum are sent **verbatim** (no escaping), e.g. channel 0, level 90, msg ID `0001`:
  `5a 01 07 00 01 07 00 5a 5a`
- **Checksum:** `checksum = byte[1] ^ byte[2] ^ ... ^ byte[n-2]` (`& 0xFF`).

```python
def checksum(frame_without_checksum: bytes) -> int:
    value = frame_without_checksum[1]
    for item in frame_without_checksum[2:]:
        value ^= item
    return value & 0xFF
```

## LEDs

### Manual Brightness (`0x5a / 0x07`)

Payload: `[channel, brightness]`. Channels: `0` = Red (or white on mono models), `1` = Green, `2` = Blue, `3` = White (true WRGB); 8-channel NOVA (`DYSEA`) maps `0..7` to `red`, `green`, `cool_white`, `uv`, `violet`, `blue`, `warm_white`, `royal_blue`. Each channel is sent in its own frame, e.g. channel `0` at 100%: `5a 01 07 00 20 07 00 64 45`.

Library inputs use **raw model units** (default max 100; `DYRGBV` / `DYNV` / `DYNVVD` use RGB maxima `[115, 130, 200]`, sent unchanged). `NewASeriesLed` / `MagneticLed` (`DYNCM` max `125`; `DYDD` / `DYCXD` / `DYECO` max `[125, 125]`) scale as `floor(requested * 100 / max)` except `0 → 0` and `1 → 1`. Home Assistant converts percentages (`0..255` / `0..100`) to each channel's raw max.

### Auto Mode (`0x5a / 0x05`)

| Operation | Mode-switch payload | Data frames |
| --- | --- | --- |
| Custom curve | `[3, 255, 255]` (`switchToAuto`) | `0x5a / 0x06` |
| Sunrise/sunset scene | `[18, 255, 255]` (`switchToScene`) | `0xa5 / 0x19` |
| Manual | `[11, 255, 255]` (`switchToManual`) | `0x5a / 0x07` |

Reset payloads: custom curves use `[5, 255, 255]`, scenes use `[40, 255, 255]` (`0x28`, `resetLedQuick`).

Other observed `0x5a / 0x05` first parameters:

| Byte 0 | Meaning |
| ---: | --- |
| `3` | `switchToAuto` (custom curve) |
| `4` / `6` | Stop / start demo (old app) |
| `5` | Reset auto settings (custom curve) |
| `7` | CO₂ clear schedule slots |
| `11` (`0x0b`) | `switchToManual` |
| `17` (`0x11`) | VIVID III `autoFan` (`[0x11, 0xff, 0xff]`) |
| `18` (`0x12`) | `switchToScene` |
| `34` / `35` (`0x22`/`0x23`) | Standalone fan Eco on / off |
| `40` (`0x28`) | `resetLedQuick` (scenes) |
| `44` / `45` (`0x2c`/`0x2d`) | Heater display unit °C / °F |
| `46` / `47` (`0x2e`/`0x2f`) | Heater `setHeaterAuto` on / off |
| `48` / `49` (`0x30`/`0x31`) | VIVID III temp protection on / off |
| `50` / `51` (`0x32`/`0x33`) | VIVID III indicator LED off / on |
| `58` | Heater `heaterResetWorkTime` |

### Auto Schedule Settings (`0xa5 / 0x19`)

14-byte payload: `[sunrise_h, sunrise_m, sunset_h, sunset_m, ramp_min, weekdays, levels..., 255...]`.

- End `00:00` encodes as `23:59` (other times unchanged).
- Channel layouts: RGB `[r, g, b]`, true WRGB `[r, g, b, w]`, mono `[w, 255, 255]`, delete `[..., 255×8]`.
- Captured delete (`02:30–05:10`, 1-min ramp, everyday, msg ID `0x0017`):
  `a5 01 13 00 17 19 02 1e 05 0a 01 7f ff ff ff ff ff ff ff ff 71`
- Full replacement (`replace_settings`) syncs time, sends `5a/05 [28, ff, ff]`, selects `5a/05 [12, ff, ff]`, then writes `a5/19` entries (max 7 settings, one per day). `LedSpec.scene_min_firmware` (normally 20) gates scene replacement; custom curves stay separate.
- Lite prefixes (everyday only, in-memory replay authority for explicit `enable_auto_mode()` after full replacement; reconnects never replay automatically):
  `DYZSD DYNA2N DYNA2 DYNC2N DYCXD DYECO MDTM DYDD DYCOM DYNCM DYFISHDL DYLITE DYZLPD DYZPRO`

### Auto Curve Points (`0x5a / 0x06`)

Setup sequence: `5a/05 [05, ff, ff]` (reset) → `5a/05 [03, ff, ff]` (custom-curve mode) → point frames (30 ms apart, verbatim payload):

- **SeaLed family** (`DYNLED`, `DYSEA`, `DYNVVD`/`DYNV`, `DYNARGB`, `DYNWRGB`/`DYNW90`, `DYNA2`, `DYNC2`, `DYCOM`, ...): `[channel, hour, minute, level]`. A single-channel `DYNA2` capture confirmed this 4-byte format and showed no post-save notification; app-side interpolation is not replicated.
- **BleLed / NewBleLed family** (`DYLED`, `DYONE`, `DYTWO`, `DYWRGB`, `DYRGBV`, ...): `[channel, time_index, level]` where `time_index = minutes // 30` (remainder >14 rounds up; up to 96 slots / 48 h).

### Weekday Bitmask & Set Time (`0x5a / 0x09`)

| Day | Mon | Tue | Wed | Thu | Fri | Sat | Sun | Everyday |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Value | `64` | `32` | `16` | `8` | `4` | `2` | `1` | `127` |

Time sync (`0x5a / 0x09`): `[year - 2000, month, weekday_1_to_7, hour, minute, second]` (ISO weekday Monday=`1`..Sunday=`7`; older Magic 2.6.0e used day-of-month).

### Status & Snapshot Notifications

- **Query:** `5a 01 06 00 04 04 01 06` (`0x5a / 0x04 [1]`).
- **Runtime response (`0x5b / 0x0a`):** byte `1` is protocol/fw version; bytes `[6..7]` big-endian minutes (e.g. `5b 17 0a 00 01 0a 01 ff ff ff ff 13 88 8c` = `511` min, valid XOR checksum). Legacy `0xb5` frames store 32-bit seconds at `[6..9]`.
- **Schedule snapshot (`0x5b / 0xfe`):** offset `25` holds `[hour, minute, level]` triples (`00 00 00` = unused). Trailing byte is not a simple XOR checksum.

### Other Confirmed LED Commands

| Cmd | Mode | Params | Meaning |
| ---: | ---: | --- | --- |
| `0x5a` | `0x04` | `[1]` | Query runtime/status |
| `0x5a` | `0x06` | 3 or 4 bytes | Auto-curve point (BleLed vs SeaLed) |
| `0x5a` | `0x07` | `[ch, level]` | Manual brightness |
| `0x5a` | `0x09` | 6 bytes | Set device time |
| `0x5a` | `0x0f` | `[speed_pct]` | VIVID III fan speed (0–100) |
| `0xa5` | `0x19` | 14 bytes | Add/update/delete auto schedule |

### VIVID III Fan & Switches

Periodic status (`0x5b / 0x0b`, ~3 s interval; trailing byte not XOR checksum):
`5b 1b 10 00 01 0b 02 58 19 00 01 00 00 00 00 00 48 22`

| Offset | Meaning |
| ---: | --- |
| `1` | Firmware/protocol version |
| `6..7` | Big-endian fan RPM (`0x0258` = 600 rpm) |
| `8` | Temperature (°C) |
| `10` | Fan present (`1` = present; do not map to temp protection) |
| `16` | Uptime counter |

| Action | Frame | Payload |
| --- | --- | --- |
| Manual fan speed | `0x5a / 0x0f` | `[speed_pct]` (min 25%) |
| Fan auto mode | `0x5a / 0x05` | `[0x11, 0xff, 0xff]` |
| Fan start/stop temps | `0xa5 / 0x2d` | `[start, stop]` in °C, both required |
| Temp protection on / off | `0x5a / 0x05` | `[0x30\|0x31, 0xff, 0xff]` (`5a 01 08 00 01 05 30 ff ff 3d` / `...31 ff ff 3c`) |
| Indicator LED on / off | `0x5a / 0x05` | `[0x33\|0x32, 0xff, 0xff]` (`5a 01 08 00 01 05 33 ff ff 3e` / `...32 ff ff 3f`) |

A static `0x5b / 0x36` notification also follows auth/status queries and is ignored.

## Observed Command Families & Doctor

| Command ID | Observed modes |
| ---: | --- |
| `0x5a` (`90`) | `0x04`, `0x05`, `0x06`, `0x07`, `0x09`, `0x0f`, `0x16`, `0x2b`, `0x2f`, `0x30` |
| `0x5f` (`95`) | `0x01`, `0x02` |
| `0xa5` (`165`) | `0x01`, `0x02`, `0x04`, `0x05`, `0x14`, `0x15`, `0x19`, `0x1b`, `0x1f`, `0x20`, `0x2d`, `0x37`, `0x38`, `0x3d`, `0x41`, `0x42`, `0xae` |

Doctor commands (old Chihiros Magic app): `0xa5/0x01 [time_hi, time_lo]` (duration), `0xa5/0x02 [1|2|3]` (on / off / status).

## Dosing Pumps

Legacy four-channel profile: `DYDOSE` / `DYDOSED` (`ch` 0–3). Generic profile: `DYTDOS` / `DYNDOS` (`ch` 0–3; Chihiros sells 2- and 4-channel units). Volume words are big-endian tenths of a mL (`105.5 mL` = `(4, 31)`).

### Commands & Notifications

| Cmd | Mode | Params | Meaning |
| ---: | ---: | --- | --- |
| `0xa5` | `0x1b` | `[ch, 0, 2, vol_hi, vol_lo]` | Legacy manual dose (increments lifetime + today), e.g. `A5 01 0A 00 06 1B 00 00 02 00 14 00` |
| `0xa5` | `0x1b` | `[ch, 0, 0, vol_hi, vol_lo]` | Legacy calibration verification (lifetime only); generic manual dose |
| `0xa5` | `0x1b` | `[ch, freq, 1, first?0:1, vol_hi, vol_lo]` | `dosingSet`: weekday mask + daily volume (`[255, 255]` = null) |
| `0xa5` | `0x20` | `[ch, compensate?1:0, active?1:0]` | Activation/compensation (clears slots on legacy firmware) |
| `0xa5` | `0x16` | `[ch, sec?255, vol_int, vol_frac]` | Calibration (`sec`=255 omits run; frac rounded half-up, may be `100`) |
| `0xa5` | `0x05` | `[ch+25, 255, 255]` | Reset channel programming |
| `0xa5` | `0x05` | `[ch+21, 255, 255]` | Reset channel lifetime counter |
| `0xa5` | `0x1f` | `[enabled?1:0]` | Dose delay flag |
| `0xa5` | `0x3b` | `[ch, color]` | Channel color (`DYTDOSE` / new gen) |
| `0xa5` | `0x04` | `[4]` / `[5]` | Query lifetime (`0x5b/0x1e`) / today (`0x5b/0x22`) |

Notifications (`0x5b` uplink):

- `0x1e` (lifetime) / `0x22` (today): per channel `i`, `(data[6+2i] << 8 | data[7+2i]) * 100` µL. Example: `5b 10 10 00 01 1e 04 1f 00 00` (`105.5 mL`, `0 mL`).
- `0xfe` (DYDOSE-8 50-byte snapshot on `0x5a/0x04 [1]`): offsets `9, 18, 27, 36` hold firmware mode `0`=single, `1`=auto, `2`=timer, `3`=free, `4`=inactive.

Schedule mode frames (flush batched frames once payload exceeds 50 bytes, max 54):

| Index | Mode | Frame |
| ---: | --- | --- |
| `0` | single | `(0xa5, 21)`: `[ch, 0, h, m, vol_hi, vol_lo]` |
| `1` | auto (24h) | `(0xa5, 21)`: `[ch, 1, h, m, vol_hi, vol_lo]` |
| `2` | free | `(0xa5, 23)`: `[ch] + [sh, sm, eh, em, count] * N` (end hour unwrapped past 24; no volume) |
| `3` | timer | `(0xa5, 21)`: `[ch, 3] + [h, m, vol_hi, vol_lo] * N` |

### Legacy DYDOSE / DYDOSED Firmware

- **Weekdays:** Clock IDs `1..7` map to mask bits `6..0` (Monday=`1` / `0x40`, Sunday=`7` / `0x01`, everyday=`0x7f`). Raw `frequency` is passed through; clock sync does not rewrite stored masks.
- **Daily settings & inhibit latch:** Subtype `0x01` stores mask and daily volume; `first?0:1 == 1` sets a same-day scheduled-dose inhibit latch (cleared at rollover after `00:00`). Both pump APIs query `0xa5/0x04 [5]`, wait 700 ms, and derive `first` from `cached_today == 0`. Verified legacy `0x22` replies are 15 bytes (length `0x0a`, 4 big-endian 0.1 mL words at offsets `6..13`, checksum `frame[14] == XOR(frame[1:11])`).
- **Clear/resume (`0x20`):** Writes compensation flag and clears mode, slots, and free count (keeps mask, daily volume, counters, and inhibit latch); ignores active flag.
- **Calibration (`0x16`):** Any `sec != 0xff` runs a fixed 100-tick (~5 s) dose; `0xff` stores measured volume.
- **Reset selectors (`0x05`):** `21–24` clear lifetime, `25–28` clear slots/counters/compensation/run latch (not inhibit latch), `29–32` clear today. Never use generic formulas beyond channel `3` (ranges overlap).
- **24-slot capacity:** Drops writes beyond 24 slots.

| Mode | Legacy scheduler behavior |
| --- | --- |
| Single | First slot time + daily volume (ignores slot volume) |
| Auto | Configured minute each hour, `floor(daily / 24)` in 0.1 mL |
| Timer | Each slot's own volume |
| Free | `floor(daily / total_count)` in 0.1 mL; spacing `floor((end − start) / (count − 1))` (same-day only) |

## Magnetic Stirrers (`DYMIXR`)

Uses shared dosing timer framing (`minutes = dosage_ml / 0.6`). Fire-and-forget (no notification parsing).

| Cmd | Mode | Params | Meaning |
| ---: | ---: | --- | --- |
| `0xa5` | `42` | `[ch, sec_hi, sec_lo, speed]` | Pre-stir seconds (0–999) + speed (0–20), both required |
| `0xa5` | `20` | `[min, sec, 8 channel bytes]` | Manual run/stop on channels 1–4 (`255`=ignore, `1`=run, `0`=stop; `min/sec=255` unlimited). Trailing four channel bytes stay `255`. |

Speed changes stop the channel, resend `(0xa5, 42)`, and restart. Do not rely on finite duration bytes to stop a stirrer.

## Heaters (`DYHET` / `DYH1T`)

| Cmd | Mode | Params | Meaning |
| ---: | ---: | --- | --- |
| `0x5a` | `43` (`0x2b`) | `[flag, whole, hundredths, power]` | Shared target (e.g. 36.9 °C = `[36, 90]`) & power (`power * 10` W). Flag `0` = manual; `1` = keep mode |
| `0x5a` | `47` (`0x2f`) | `[whole, hundredths]` | Overheat protection limit |
| `0x5a` | `48` (`0x30`) | `[whole, hundredths]` | Calibration reference temperature |
| `0xa5` | `56` (`0x38`) | `[lvl, lvl, lvl, lvl, 127]` or `[sh, sm, eh, em, mask]` | Backlight always on (`200`) / off (`100`), or scheduled |
| `0x5a` | `5` | `[11\|18\|40\|46\|47\|44\|45\|58, 255, 255]` | Manual, Auto, Delete scenes, Auto-power on/off, °C/°F, Reset runtime |
| `0xa5` | `25` (`0x19`) | `[sh, sm, eh, em, 0, mask, whole, hundredths, 255...]` | Scene entry (after `5a/05 [40]`, `5a/05 [18]`, and `5a/43` flag `1`) |

`set_temperature` walks in 0.1 °C manual-pair steps (30 ms paced); `set_power` and `set_manual_state` send one pair.

### Notifications (`0x5b`)

| Mode | Length | Fields | Meaning |
| ---: | ---: | --- | --- |
| `0x25` | 13 | `data[6..7]` = measured W, `data[10..11]` = temp × 10 (BE) | Periodic measurement (not target) |
| `0x0b` | 18 | `data[12] * 10` = configured W, `data[13..16]` = heating s (BE) | Configured power + heating seconds |
| `0x0a` | 16 | `data[7..8]` = runtime h (BE), `data[14]` = alarm bitfield | Cleaning runtime + alarms |

```text
5b 06 0e 01 7b 25 00 1e 0b ff 00 fa 00               # 30 W measured, 25.0 °C
5b 01 10 00 01 0b 00 00 00 00 00 00 14 00 0b 33 50 22 # 200 W configured, 734032 s
5b 06 0e 00 01 0a 00 00 cb ff ff ff 22 05 00 22       # 203 h runtime, alarm 0
```

Alarm bits (`data[14]`): `0x01` no water flow, `0x02` power too low, `0x04` water overheat, `0x08` needs cleaning (~1944 h), `0x10` exceeds protection temp, `0x20` heating failure, `0x40` sensor failure.

## CO2 Controllers (`DYCO2`, `DYPCO2`, `DYAPRCO2`)

| Cmd | Mode | Params | Meaning |
| ---: | ---: | --- | --- |
| `0x5a` | `5` | `[7, 255, 255]` | Clear schedule slots |
| `0x5a` | `22` (`0x16`) | `[hour, minute, val]` | Open (`0x64`), close (`0x00`), or unused (`0x6f`) |
| `0x5f` | `1` | `[sh, sm, eh, em, enabled]` | App window frame (ignored by v3 fw; sent for parity) |
| `0xa5` | `20` (`0x14`) | Override payload | `DYAPRCO2` temporary open/close/cancel |

Version-3 `DYPCO2` / `DYAPRCO2` firmware clears its 40-entry RAM table on reboot (`5a/04 [1]` + `5a/09` cannot restore it); HA replays enabled windows on startup and after BLE outages. `DYCO2` retention is unverified (clock sync only). `DYNCO2` and `DYNSCO2` use the linked-light CO₂ protocol — see `protocol/co2.py`.

## Standalone Cooling Fans (`DYFAN`, `DYNFAN`)

See `protocol/fan.py` for standalone cooling fan commands and telemetry notifications.
