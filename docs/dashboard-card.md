# Chihiros dashboard card

Add one **Chihiros** card per device; it shows the controls that model supports.
Screenshots show simulated devices — doses, times, and temperatures are examples.

[Setup](#add-the-card) · [Dosing pump](#dosing-pump) · [Lamp](#lamp) · [Heater](#heater) · [CO₂ controller](#co2-controller) · [Magnetic stirrer](#magnetic-stirrer) · [Cooling fan](#cooling-fan)

## Add the card

The [integration](../README.md#home-assistant) registers the card automatically; no separate download or resource is needed.

1. Add your device to the integration and refresh Home Assistant.
2. Edit your dashboard → **Add card → By card** → search for **Chihiros**.
3. Select your device, optionally add a title or enable **Compact**, and save.

**Compact** prioritizes current settings and upcoming events. Expand the card with the chevron for full schedules, charts and heater power presets. Editors always open at full size.

Existing cards and manual `/chihiros_static/chihiros-card.js` resources still work (the manual entry can be removed after upgrading).

### YAML alternative

Use `custom:chihiros-card` (existing `custom:chihiros-pump-card` configs still work). Copy the device ID after `/config/devices/device/` in the device page URL.

```yaml
type: custom:chihiros-card
device: YOUR_HOME_ASSISTANT_DEVICE_ID
title: Fertilizer # optional; defaults to device name
compact: true # optional; defaults to false
colors: ["#0d9488", "#7c3aed"] # optional; pump channel colors in order
```

- Follows HA number formatting; labels in English, German, and Hungarian.
- Icons, controls and charts follow the Home Assistant theme. Lamp channels retain their spectrum colors. Pump reservoirs use the theme accent unless a channel color is configured.
- Open schedules from the overview. For device settings, use the gear where available or tap a pump channel. **Back** returns to the overview and keeps unsaved edits in this card; reloading discards them.
- Immediate settings send when you leave a field. Schedule edits stay in the card until you save. Fix highlighted fields before saving.
- On pump, stirrer, heater backlight and fan weekday controls, use Left/Right or Home/End to move focus and Space to select a day.
- Timelines show the last saved schedule, not unapplied drafts. A dashed vertical line marks the current time.
- **Updating…** appears while a command is pending. When it clears, check the device readings or any error shown on the card.
- Use the copy icon to duplicate a lighting, heater, fan or CO₂ period or a stirrer timer. Choose new times or days before saving. Copied CO₂ periods start disabled. Heater and stirrer overlaps block saving; fan overlaps are advisory.
- Switching modes on the overview takes effect immediately. **Edit schedule** opens a draft without switching modes.

## Dosing pump

<img src="images/dashboard/pump.png" width="408" alt="Fertilizer doser with 360 of 500 mL of macronutrients and 140 of 500 mL of micronutrients. Both schedules are on.">

<img src="images/dashboard/pump-settings.png" width="408" alt="Pump schedule editor showing three doses at 08:00, 14:00 and 20:00. The pump rounds a requested 5 mL down to three 1.6 mL doses.">

- **Reservoir:** Shows estimated liquid left, today's dosed volume, and refill estimate. The dots below each channel mark today's planned doses, not confirmed deliveries. Use **Refilled** (with confirmation) for a full refill or edit **In the container now** for a partial refill.
- **Next dose:** Calculated from the active saved schedule in Home Assistant's time zone, not a draft. A compact schedule summary stays visible even while paused. Split doses on pumps with unknown rounding are marked estimated. A low-volume warning appears below 20% if alerts are enabled.
- **Dose now:** Confirms liquid and exact amount before sending a single non-retried manual dose. If HA can't confirm the result, check the pump before dosing again.
- **Edit schedule** beside **Dose now:** Pick **Once daily**, **Hourly**, **Fixed times** (≤4 doses), or **Windows** (≤2 windows). The summary beside Save shows the calculated daily amount and, for equal doses, the count and amount per dose. Check for rounding before saving. **Discard draft** restores the saved schedule. Saving keeps a paused channel paused.
- If another client changes the schedule or pauses the channel while you edit, discard the stale draft and review the latest schedule before saving again.
- **Dose delay** in channel settings applies to the whole pump, not just the selected channel.
- **Channel settings:** Tap the liquid name or reservoir to open **Container**, **Dose delay**, **Interrupt compensation** (catches up same-day missed doses after a power outage once power returns; requires a CR2032 backup battery — choose it on first schedule save if unknown), **Manual dosing**, liquid name (clear to reset), and **Maintenance**. These controls are separate from the schedule draft.
- **Maintenance:** Below **Manual dosing**, check the last calibration date, calibrate the pump, or reset the channel or lifetime total. Both resets require confirmation.
- **Calibrate pump:** An administrator can run the pump for 5 seconds, enter the measured volume, and verify a 4 mL test dose. Place the tube in a measuring cylinder before running either dose.
- **Channel color (`DYTDOSE`):** Shows the last color sent by HA unless overridden in the dashboard. Low-volume alerts highlight the reservoir rim without changing the liquid color. Reselect the same swatch to retry saving locally without re-sending BLE.
- See [dosing pumps](devices.md#dosing-pumps) for validation limits, counters, and legacy pump rules.

## Lamp

<img src="images/dashboard/light.png" width="408" alt="WRGB II Pro in Manual mode with red at 120%, green at 80%, blue at 65%, white at 40% and estimated power of 60 W.">

- **Modes:** **Manual** shows power and channel sliders; **Schedule** runs the stored program (neither is highlighted until HA records a successful mode command). Switching modes does not send drafts.
- **Power-limited lamps:** Manual, lighting period, and custom curve sliders keep each channel's full model range with a notch at 100%. The track shows the active level in the channel color, tinted available headroom, and a muted blocked zone above the app's rounded ceiling. Dragging updates estimated wattage and remaining headroom live and stops at the ceiling without changing other channels. Lower another channel to free up power. A valid blend can display slightly more than the nominal wattage. Lighting periods also keep numeric fields for exact entry, and the full program (including interpolated curve minutes across midnight) is checked on save.
- **Estimated power:** Shows estimated draw in watts with a bar against the lamp's power budget. In **Schedule** mode the estimate follows the last program HA sent, updating every minute through fades, curves and acclimatization. A dash means the current blend is unknown.
- **Daylight chart:** In Schedule mode, the colored lines show the saved program, not measured light. The dashed line marks the current time with a dot on each channel. For lighting periods, the key shows each channel’s peak programmed level before any acclimatization reduction; for custom curves, it shows the current interpolated level.
- **Manual:** **Master brightness** scales the current mix. Use the individual channels to set overdrive. On WRGB II Pro, VIVID III, and Universal WRGB, turn the lamp on and expand **Color presets** to change the mix while keeping the current master brightness where the power budget allows. Compatible RGB lamps also offer **Color temperature** (3000–13000 K).
- **VIVID III:** In Manual mode, expand **Fan** below the light controls to switch fan modes or set the speed. The fan readings stay visible when collapsed. The power display switches from 110 W to 180 W when the lamp reports a connected fan, even if it is stopped.
- **Settings:** Houses **Temporary light**, **Acclimatization**, and VIVID III fan/protection/indicator controls. Enter both fan temperatures and select **Apply temperatures**. Fan mode and speed changes apply immediately. See [lights](devices.md#lights) for rules and recovery.

### Edit schedule

Open **Edit schedule** from the overview in any mode, including during temporary light. Both editors preview power as you change levels without writing to the lamp. The complete program is checked on save.

**Lighting periods** shows the estimated peak draw for each period, with a channel slider and numeric field for exact entry on every lamp. In **Schedule** mode the overview shows today's levels; expand other days to see theirs. Expand a saved period to change it, or use **Add period** on weekday-capable lamps. **Discard draft** restores the saved schedule. **Save and enable schedule** asks for confirmation before replacing a curve, temporary light, or acclimatization.

**Intensity preview:** Each line matches the color beside its channel’s brightness field. Channels at the same level share a line with alternating colors. Drag either handle or use the arrow keys to change both fade durations together.

<img src="images/dashboard/light-periods.png" width="408" alt="WRGB II Pro lighting periods with estimated peak power of 60 W on weekdays and 41 W on weekends.">

**Custom curve** shows the estimated draw at the selected time. Drag across the graph or enter a time (`HH:MM`), then adjust the channel sliders. Use **Previous point** and **Next point** to revisit exact times. With the chart focused, arrows move through time, Page Up/Down jump to the next/previous point, and Home/End select the first/last point.

**Add point** and **Remove point** apply to all channels at that time. On power-limited lamps the curve repeats daily: `25:30` and `01:30` refer to the same point. **Preview curve** sweeps the chart cursor across the draft to show channel levels and estimated power over time without writing to the lamp. **Discard draft** restores the last sent curve when available.

<img src="images/dashboard/light-curve.png" width="408" alt="WRGB II Pro custom curve editor at noon with red at 120% and estimated power of 60 W.">

## Heater

<img src="images/dashboard/heater.png" width="408" alt="Heater in Auto with the water temperature and the last schedule sent by Home Assistant.">

- **Overview:** The header shows heating status and power. Compare water temperature with the target above the mode selector. In **Manual**, use **−**/**+** to change the target or expand **Adjust power** for the slider and presets. The stored schedule stays intact. **Auto** shows the saved schedule. Expand **Default settings** to update the shared target and power without leaving Auto.
- **History:** Expand **Water temperature · Last 24 hours** for hourly averages from Home Assistant Recorder. Gaps mean missing readings.
- **Schedule:** The stepped line shows saved targets over the day. The dashed marker shows the current time, with a dot on the active target. Gaps use the Auto defaults. The next change skips adjacent periods with the same target.
- **Edit schedule:** Compare saved vs draft periods (up to 5 non-overlapping; overnight allowed, midnight end encodes as `23:59`). **Save and enable Auto** replaces the program. To clear, remove all periods and choose **Clear schedule and select Auto**.
- **Settings:** **Configured power** (switches to Manual), **Protection temperature**, **Automatic power increase**, **Backlight** (**Off**, **On**, or daily **Schedule** via `chihiros.set_heater_backlight_schedule`), display unit, thermometer calibration, and **Reset runtime counter**. See [heaters](devices.md#heaters).

## CO2 controller

<img src="images/dashboard/co2.png" width="408" alt="CO₂ schedule with two enabled periods, 08:00–12:00 and 15:00–20:00, totaling nine hours daily.">

- **Overview:** The timeline shows enabled periods and marks the current time in Home Assistant’s local time zone. The countdown shows how long the current period has left or when the next one starts. **Scheduled on/off** describes the program, not the physical valve. The controller does not report valve position or CO₂ concentration.
- **Edit schedule (classic):** Edit times without stopping active periods; new periods start disabled. **Save schedule** applies the full list (confirms when clearing all). Turning off a saved period updates the draft too; **Discard draft** reloads the latest schedule. After an interrupted update, use **Finish clearing all periods**.
- **APRO (`DYAPRCO2`) & linked (`DYNCO2` / `DYNSCO2`):** APRO shows **Temporary override** (1–180 min with quick presets), with remaining time and **Cancel override** while active. Linked controllers show a manual valve toggle, the master light, delay offset, and shifted timeline with link/unlink and **Sync now** in **Settings**. A positive offset shifts both start and end later; a negative offset shifts both earlier.
- See [CO₂ schedule recovery](devices.md#schedule-recovery).

## Magnetic stirrer

<img src="images/dashboard/stirrer.png" width="408" alt="Magnetic stirrer linked to the Fertilizer Doser, with Macronutrients at speed 14 and Micronutrients at speed 20.">

- **Overview:** Each channel shows a switch, speed and the next standalone timer's day, time and duration. **Last command: On/Off** reflects HA's last request, not motor state.
- **Channel names:** A linked channel follows the matching pump’s liquid name unless you give the stirrer channel its own name. Clear that field to follow the pump again. If the liquid name is blank or unavailable, or you unlink the pump, the card shows your custom name or the channel number.
- **Edit channel timers:** Open the editor from a standalone channel on the overview. Set run durations in **seconds** (1–999 s), then **Save schedule** or **Discard draft**. **Reset channel** clears that channel’s saved timers.
- **Settings:** Rename channels and set **Speed** (0–20) and **Pre-run** (0–999 s before a scheduled dose or timer point) together the first time. Expand **Pump linking** to link a dosing pump and copy its saved schedule. Once linked, use **Sync now** or **Unlink pump** to restore saved [standalone timers](devices.md#timer-schedules).

## Cooling fan

<img src="images/dashboard/fan.png" width="408" alt="Cooling fan in Timed mode showing water and ambient temperatures, humidity, and scheduled speeds of 60% by day and 30% overnight.">

- **Modes:** **Manual** (on/off + 0–100% speed), **Auto** (stop/start temperature thresholds + **Eco mode**), and **Timed** (daily/overnight speed and target temperature periods).
- **Overview & charts:** Water temperature appears first, followed by ambient temperature and humidity when reported. Expand **Water temperature · Last 24 hours** for hourly averages. Gaps mean Recorder has no data. Until history is available, choose **Open temperature sensor** to inspect the current reading.
- **Speed:** Manual shows the chosen percentage. Timed shows the scheduled speed when exactly one period is active. Auto uses the temperature thresholds. These are settings, not measured motor speeds.
- **Timed schedule:** The stepped line shows today’s programmed speed, including overnight periods that started yesterday. Blank stretches have no scheduled period. The dot marks the active speed, and the next change includes temperature-only changes. Expand the schedule details to see exact times and temperatures.
- **Auto temperatures:** Edit the stop and start temperatures, then select **Apply temperatures** to send both together. The stop temperature must be lower than the start temperature after rounding to whole degrees Celsius.
- **Schedules:** Select **Set up Timed** for the first schedule, or **Edit schedule** in Timed mode. **Save and enable Timed** activates the draft. **Discard draft** reloads the latest saved periods (or the defaults if none are saved); if another client saves first, discard before saving again. **Clear schedule** removes all saved periods and returns to Manual after confirmation.
- **Settings:** **Alert** and **Calibration temperature** live in **Settings**.

## Troubleshooting

- **“Custom element doesn't exist”:** Verify the Chihiros integration is loaded, then reload the browser or companion app.
- **Device not found:** Confirm the device is loaded in Chihiros; re-select it if removed and re-added.
- **Unavailable:** Check Bluetooth. An unavailable card doesn't mean a schedule stored on the device has stopped.
