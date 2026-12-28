# Chihiros dashboard card

Add one **Chihiros** card per device; it shows the controls that model supports.
Screenshots show simulated devices — doses, times, and temperatures are examples.

[Setup](#add-the-card) · [Dosing pump](#dosing-pump) · [Lamp](#lamp) · [Heater](#heater) · [CO₂ controller](#co2-controller) · [Magnetic stirrer](#magnetic-stirrer) · [Cooling fan](#cooling-fan)

## Add the card

The [integration](../README.md#home-assistant) registers the card automatically; no separate download or resource is needed.

1. Add your device to the integration and refresh Home Assistant.
2. Edit your dashboard → **Add card → By card** → search for **Chihiros**.
3. Select your device, optionally add a title, and save.

Existing cards and manual `/chihiros_static/chihiros-card.js` resources still work (the manual entry can be removed after upgrading).

### YAML alternative

Use `custom:chihiros-card` (existing `custom:chihiros-pump-card` configs still work). Copy the device ID after `/config/devices/device/` in the device page URL.

```yaml
type: custom:chihiros-card
device: YOUR_HOME_ASSISTANT_DEVICE_ID
title: Fertilizer # optional; defaults to device name
colors: ["#0d9488", "#7c3aed"] # optional; pump channel colors in order
```

- Follows HA number formatting; labels in English, German, and Hungarian.
- Open **Settings** via the sliders icon (or tap a pump channel). The back arrow keeps unsaved edits in this card; reloading discards them.
- Immediate settings send on blur; fix highlighted fields before saving.
- Timelines show the last saved schedule, not unapplied drafts.

## Dosing pump

<img src="images/dashboard/pump.png" width="408" alt="Fertilizer doser with 360 of 500 mL of macronutrients and 140 of 500 mL of micronutrients. Both schedules are on.">

<img src="images/dashboard/pump-settings.png" width="408" alt="Pump schedule editor showing three doses at 08:00, 14:00 and 20:00. The pump rounds a requested 5 mL down to three 1.6 mL doses.">

- **Container ring:** Shows estimated liquid left. Use **Refilled** (with confirmation) for a full refill or edit **In the container now** for a partial refill.
- **Dose now:** Confirms liquid and exact amount before sending a single non-retried manual dose. If HA can't confirm the result, check the pump before dosing again.
- **Schedule editor:** Pick **Once daily**, **Hourly**, **Fixed times** (≤4 doses), or **Windows** (≤2 windows). Review the computed times, daily total, and rounding warning above **Save schedule**. Saving keeps a paused channel paused.
- **Independent controls:** **Container**, **Manual dose**, **Liquid** (clear to reset name), and **Calibrate pump** take effect separately from **Save schedule**.
- **Channel color (`DYTDOSE`):** Shows the last color sent by HA (dashboard overrides and low-container warnings take precedence). Reselect the same swatch to retry saving locally without re-sending BLE.
- See [dosing pumps](devices.md#dosing-pumps) for validation limits, counters, and legacy pump rules.

## Lamp

<img src="images/dashboard/light.png" width="408" alt="WRGB II Pro in Manual mode with red at 120%, green at 80%, blue at 65%, white at 40% and estimated power against a 72 W budget.">

- **Modes:** **Manual** shows power and channel sliders; **Schedule** runs the stored program (neither is highlighted until HA records a successful mode command). Switching modes does not send drafts.
- **Power-limited lamps:** Manual sliders show the highest level each channel can reach while the others stay fixed. Lower another channel to free up power. Lighting periods and curves accept overdrive up to each channel's model limit, with the combined budget checked on save.
- **Estimated power:** Shows estimated draw and budget in watts. In **Schedule** mode the estimate follows the last program HA sent, updating every minute through fades, curves and acclimatization. A dash means the current blend is unknown.
- **Settings:** Houses **Temporary light**, **Acclimatization**, and VIVID III fan/protection/indicator controls (immediate writes). See [lights](devices.md#lights) for rules and recovery.

### Edit schedule

Open **Edit schedule** from **Settings** or from the overview in **Schedule** mode, when the mode is unknown, or when you have unsaved edits. Both editors preview power as you change levels without writing to the lamp. The complete program is checked on save.

**Lighting periods** shows the estimated peak draw for each period. Use **Add period** to assign different days on lamps with weekday support. **Use saved schedule** resets the local draft without writing. **Save and enable schedule** asks for confirmation before replacing a curve, temporary light, or acclimatization.

<img src="images/dashboard/light-periods.png" width="408" alt="WRGB II Pro lighting periods with estimated peak power of 60 out of 72 W on weekdays and 41 out of 72 W on weekends.">

**Custom curve** shows the estimated draw at the selected time. Drag across the graph or enter a time (`HH:MM`), then adjust the channel sliders. **Add point** and **Remove point** apply to all channels at that time. **Use last sent curve** resets the local draft.

<img src="images/dashboard/light-curve.png" width="408" alt="WRGB II Pro custom curve editor at noon with red at 120% and estimated power of 60 out of 72 W.">

## Heater

<img src="images/dashboard/heater.png" width="408" alt="Heater in Auto with the water temperature and the last schedule sent by Home Assistant.">

- **Overview:** Live **Water temperature** and **Current power**; highlighted mode is the last one HA selected. **Manual** shows **−**/**+** target buttons (leaves the stored schedule intact).
- **Edit schedule:** Compare saved vs draft periods (up to 5 non-overlapping; overnight allowed, midnight end encodes as `23:59`). **Save and enable Auto** replaces the program. To clear, remove all periods and choose **More actions → Clear schedule and select Auto**.
- **Settings:** **Configured power** (switches to Manual), **Protection temperature**, **Automatic power increase**, **Backlight**, display unit, thermometer calibration, and **More actions → Reset runtime counter**. See [heaters](devices.md#heaters).

## CO2 controller

<img src="images/dashboard/co2.png" width="408" alt="CO₂ schedule with two enabled periods, 08:00–12:00 and 15:00–20:00, totaling nine hours daily.">

- **Overview:** Saved daily periods, total time, next start/end, and **Now** marker in HA's time zone. The controller does not report valve position or CO₂ concentration.
- **Settings (classic):** Edit 24-hour times without stopping active periods; new periods start disabled. **Save schedule** applies the full list (confirms when clearing all). Turning off a saved period updates the draft too; **Discard changes** reloads if another client changed the schedule. After an interrupted update, use **Finish clearing all periods**.
- **APRO (`DYAPRCO2`) & linked (`DYNCO2` / `DYNSCO2`):** APRO shows **Temporary override** (1–180 min) and remaining time. Linked controllers show the master light, delay offset, and shifted timeline with link/unlink and **Sync now** in **Settings**.
- See [CO₂ schedule recovery](devices.md#schedule-recovery).

## Magnetic stirrer

<img src="images/dashboard/stirrer.png" width="408" alt="Two stirrer channels with speeds of 14 and 20 and timelines showing three timers and one timer, respectively.">

- **Overview:** Per-channel switch and speed (0–20). **Last command: On/Off** reflects HA's last request, not motor state.
- **Settings → Master pump:** Link a dosing pump (copies its saved schedule), **Sync now**, or **Unlink pump** (restores saved [standalone timers](devices.md#timer-schedules)). Allow ~30 s after linking for **Pre-run** (0–999 s before a scheduled dose) to appear.

## Cooling fan

<img src="images/dashboard/fan.png" width="408" alt="Cooling fan in Timed mode showing water and ambient temperatures, humidity, and a timeline with daytime and overnight periods.">

- **Modes:** **Manual** (on/off + 0–100% speed), **Auto** (stop/start temperature thresholds), and **Timed** (daily/overnight speed periods + **Eco mode**).
- **Overview & charts:** Shows live water temperature (plus ambient temperature and humidity when reported) and the last 24 completed hourly Recorder readings (low/high/average).
- **Schedules & settings:** Select **Timed** or **Edit schedule** to edit periods; **Save and enable Timed** activates them, **Clear schedule** confirms and returns to Manual. **Alert** and **Calibration temperature** live in **Settings**.

## Troubleshooting

- **“Custom element doesn't exist”:** Verify the Chihiros integration is loaded, then reload the browser or companion app.
- **Device not found:** Confirm the device is loaded in Chihiros; re-select it if removed and re-added.
- **Unavailable:** Check Bluetooth. An unavailable card doesn't mean a schedule stored on the device has stopped.
