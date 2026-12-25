# Chihiros dashboard card

Add one **Chihiros** card per device. Choose a device and the card shows the
controls its model supports. The screenshots show a simulated planted aquarium
in Home Assistant. The doses, times and temperatures are examples, not recommendations.

[Setup](#add-the-card) · [Dosing pump](#dosing-pump) · [Lamp](#lamp) ·
[Heater](#heater) · [CO₂ controller](#co2-controller) · [Magnetic stirrer](#magnetic-stirrer) · [Cooling fan](#cooling-fan)

## Add the card

The [Chihiros integration](../README.md#home-assistant) registers the optional card
automatically. No separate download or dashboard resource is needed.

1. Add your device to the integration and refresh the Home Assistant page.
2. Edit your dashboard, select **Add card → By card**, and search for **Chihiros**.
3. Select your device, optionally give the card a title, and save. Repeat
   this step to add another device.

Existing cards and manually registered resources still work. You can remove
the old `/chihiros_static/chihiros-card.js` resource entry after upgrading.

### YAML alternative

Use `custom:chihiros-card` for all device types. Existing
`custom:chihiros-pump-card` configurations still work.

To find the device ID, open
**Settings → Devices & services → Devices**, select the device, and copy the
ID after `/config/devices/device/` in its URL. Use that ID, not an entity ID
or Bluetooth address.

```yaml
type: custom:chihiros-card
device: YOUR_HOME_ASSISTANT_DEVICE_ID
title: Fertilizer # optional; defaults to the device name
colors: ["#0d9488", "#7c3aed"] # optional; pump channel colors in order
```

The card follows your Home Assistant number format. Labels are available in
English, German and Hungarian. The sliders icon opens **Settings**; on a pump, tap
the channel that you want to edit. The back arrow returns to the main view without discarding unsaved schedule
edits in this card (reloading the page discards them). Immediate settings send
when you leave a field. Correct highlighted fields before saving or enabling a
period. Timelines show the last saved schedule, not unapplied drafts.

## Dosing pump

<img src="images/dashboard/pump.png" width="408" alt="Fertilizer doser with 360 of 500 mL of macronutrients and 140 of 500 mL of micronutrients. Both schedules are on.">

The ring shows the estimated amount left in each container. After a full
refill, open that channel's settings, select **Refilled** under **Container**,
and confirm to reset the level to the container size. For a partial refill,
edit **In the container now** instead.

**Dose now** sends a single manual dose, even if the schedule is off.
Check the liquid and amount in the confirmation before proceeding. The
card sends exactly the confirmed amount, even if another user changes the
manual dose meanwhile. It never retries automatically. If Home Assistant can't
confirm the result, check the pump before dosing again to avoid a double dose.

### Set up a dosing schedule

<img src="images/dashboard/pump-settings.png" width="408" alt="Pump schedule editor showing three doses at 08:00, 14:00 and 20:00. The pump rounds a requested 5 mL down to three 1.6 mL doses.">

Select the days to run. The daily amount applies **on each selected day**,
not across the week.

| Card option | Pump mode | What to set |
| --- | --- | --- |
| Once daily | Single | One time and the full daily amount. |
| Hourly | 24 hours | Daily amount and the minute of each hour. Minimum 4.8 mL per day. |
| Fixed times | Timer | A time and amount for each dose. **Add dose** allows up to four. |
| Windows | Custom | A daily amount split equally between all doses. Set the start, end and dose count. **Add window** allows a second window. |

Use the minus button to remove a row. Each dose must be at least 0.2 mL.
Windows must last at least 30 minutes and end on the same day. Set up to
24 doses in total, with no two doses at the same minute.

Check the times and total above **Save schedule**. On legacy DYDOSE pumps,
a 5 mL request split into three doses gives 1.6 mL each, or 4.8 mL on
each selected day. The card warns when rounding reduces the total.
Other pumps show estimated times and amounts for split doses.

Select **Save schedule** to apply the draft. If the channel was paused,
it stays paused. Return to the main view and turn on the channel's
schedule switch when you're ready.

**Container** and **Manual dosing** settings take effect independently of
**Save schedule**. Changing **Manual dose** sets the amount for the next
**Dose now** action; it doesn't dispense liquid.
Clear **Liquid** to revert to the channel name. For calibration, start
**Calibrate pump**, then choose the channel under **Settings → System → Repairs**.

On DYTDOSE pumps, **Channel color** uses the My Chihiros palette. The selected
swatch shows the last color sent by Home Assistant, not the current device
setting. The container ring uses that color unless a dashboard color override
or a low-container warning takes precedence. If the pump accepts a color
but Home Assistant cannot save it, select the same color again to retry
saving without sending another command to the pump.

The schedule switch always controls the **saved** program, never an edited
draft. Save once before turning it on. Programs that don't fit the editor
remain available through `chihiros.set_dosing_schedule`. The daily total is
marked as estimated when a channel has no pump-reported counter.

## Lamp

<img src="images/dashboard/light.png" width="408" alt="WRGB II Pro with separate weekday and weekend lighting periods, channel levels and fade times.">

**Manual** shows the power switch and channel sliders.
**Schedule** runs the program already on the lamp. The card shows the
last program Home Assistant sent, not a live measurement, with a timeline for
today's active period. Switching modes does not send draft changes.
Neither mode is selected until Home Assistant has a record of a successful
mode command. On the overview, **Edit schedule** appears in **Schedule** mode,
when mode is unknown, or when there are unsaved draft changes (hidden during
temporary light); it is always available in **Settings**.

Open **Edit schedule → Lighting periods** to edit the period draft. Choose the
start, end, ramp length and brightness of each channel. On lamps with weekday
support, **Add period**
lets you give different days different settings. A number under a day shows
which other period owns it. Selecting the day moves it to the period you're
editing. Leave a day unassigned for no scheduled lighting that day.
Other lamps use one period every day. **Use saved schedule** resets the
local card draft to the last complete schedule you sent, before any
acclimatization adjustments, without writing to the lamp. Unsaved edits stay
in this card until saved or discarded by reloading the page.

The same ramp applies at sunrise and sunset. Both must fit in the period.
An end of `00:00` is sent as `23:59`; other overnight ranges aren't supported.
**Save and enable schedule** replaces the entire program. It asks for
confirmation when overwriting a custom curve or ending temporary light or
acclimatization.

Open **Edit schedule → Custom curve** to edit the curve. Tap or drag across the graph
to pick a time, or enter it in the **Time** field. Adjusting a channel slider
sets a point for that channel at that time. **Add point** fills in the other
channels at the selected time; **Remove point** removes that time from all
channels. **Save and enable curve** replaces the lamp's program and selects
**Schedule**. **Use last sent curve** resets the local card draft without
changing the lamp. Switch to **Lighting periods** to edit the separate period
draft.

**Settings** is separate from the schedule editor. It contains temporary
light, acclimatization, and device-specific controls.

**Temporary light** shows its brightness, remaining time and what it will
restore. **Acclimatization** gradually increases the saved levels. It requires
an enabled schedule and a complete scene program sent by Home Assistant. See
[light schedules](lights.md) for timer recovery and advanced actions.

On compatible lamps, **Fan Auto** uses the start and stop temperatures,
independently of the lighting schedule. Choose **Fan Manual** for the speed slider.
Fan settings, temperature protection and the indicator LED take effect immediately.

## Heater

<img src="images/dashboard/heater.png" width="408" alt="Heater in Auto with the water temperature and the last schedule sent by Home Assistant.">

**Water temperature** and **Current power** are measurements. The highlighted
mode is the last one Home Assistant selected, not a reading from the heater.

- **Manual** maintains one target. Use **−** or **+** to
  change it. The target is a setting, not a measurement. Selecting Manual
  leaves the stored schedule intact.
- **Auto** runs the program already on the heater. It does **not**
  send your draft. If Home Assistant has no record of the program, the heater
  may still have one.

Open **Edit schedule** (shown on the overview in **Auto** mode or when a draft
has unsaved changes, and also available via **Settings → Edit schedule**) to
compare the last schedule sent with your draft. Unsaved schedule edits stay in
this card until saved or discarded by reloading the page. Use **Add period**
and the minus buttons to edit up to five non-overlapping periods. **Save and
enable Auto** replaces the entire program. Overnight periods are allowed; a
midnight end is sent as 23:59. To clear the program, remove all draft periods,
then choose **More actions → Clear schedule and select Auto** and confirm.

Changing **Configured power** selects Manual. **Automatic power increase**
lets the heater raise its wattage in either mode. It is not an on/off switch.
The device display unit is independent of Home Assistant's units. For
calibration, use a separate thermometer and confirm the measured temperature.

## CO2 controller

<img src="images/dashboard/co2.png" width="408" alt="CO₂ schedule with two enabled periods, 08:00–12:00 and 15:00–20:00, totaling nine hours daily.">

The overview shows the saved daily periods, total scheduled time, next start
and, during a period, its end time. The marker and **Now** label use Home Assistant's time zone.
Switches enable periods, not the valve. **The controller does not report
valve position or CO₂ concentration.**

In **Settings**, edit times without stopping an active period. Enter 24-hour
times (for example `08:30`). Use **Add period** and the minus buttons to change the list.
New periods start disabled. Up to five periods can be saved, including
disabled ones. Enabled periods need at least one minute between them and
cannot cross midnight.

On `DYAPRCO2` controllers, **Temporary override (APRO)** can turn the output
on or off for 1–180 minutes. The overview shows the remaining time and lets
you cancel the override, even when no daily periods are configured.

On `DYNCO2` and `DYNSCO2` controllers, the card shows the linked master light,
the configured delay offset, and the shifted daily schedule timeline. Open
**Settings** to link or unlink a master light, change the delay offset, or
select **Sync now** to re-sync from the linked light.

**Save schedule** applies the full program (it asks for confirmation only
when removing all periods). Until then, edits stay in this card, even when
you go back to the overview. Turning off a saved period there also turns
it off in the draft without applying any other edits. Save or discard the
draft before turning periods back on. Reloading the page discards edits.
If another client changed the schedule, **Discard changes** loads the latest times.

Changing the enabled times replaces the controller's program, including
any periods set in the vendor app. Editing only disabled periods does not
write to the controller. After an interrupted update, **Finish clearing all
periods** applies to the whole controller. Then enable the periods you want.
See [CO₂ schedule recovery](co2.md#schedule-recovery-and-bluetooth-outages).

## Magnetic stirrer

<img src="images/dashboard/stirrer.png" width="408" alt="Two stirrer channels with speeds of 14 and 20 and timelines showing three timers and one timer, respectively.">

Each channel has its own switch and speed slider. **Set speed** on a stopped
channel is the configured speed, not a running motor. The stirrer doesn't
report its motor state, so **Last command: On/Off** shows what Home Assistant
last requested, not whether the motor is turning. Speed ranges from 0 to 20.

In the stirrer card’s **Settings → Master pump**, choose a dosing pump and
select **Link pump**. Linking copies any saved pump program. Use **Sync now**
to copy it again, or **Unlink pump** to restore the stirrer’s saved
[standalone timers](stirrers.md#timer-schedules). To switch pumps, unlink first.

**Pre-run** sets how long to stir *before a scheduled dose*, not a manual
runtime. Allow about 30 seconds after linking for the pre-run fields to appear,
then enter 0–999 seconds per channel. Edit the schedule on the linked pump.

## Cooling fan

<img src="images/dashboard/fan.png" width="408" alt="Cooling fan in Timed mode showing water and ambient temperatures, humidity, and a timeline with daytime and overnight periods.">

Standalone Chihiros cooling fans (`DYFAN` / `DYNFAN`) support three modes:

- **Manual:** on/off switch and fixed speed slider (0–100%).
- **Auto:** temperature hysteresis using **Fan stop temperature** and **Fan start temperature**.
- **Timed:** saved daily or overnight speed periods with a 24-hour timeline and **Eco mode**.

The live water temperature appears in all three modes, alongside live ambient
temperature and humidity readings when reported. When Home Assistant
Recorder has data, the card also shows the last 24 completed hours of hourly
temperature readings, with the low, high, and average in Home Assistant's units.
Select **Timed** to set up
the first schedule; in **Timed** mode, select **Edit schedule** to set up or
change the schedule.
**Save and enable Timed** switches to Timed mode. **Clear schedule** asks for
confirmation and returns the fan to Manual. **Alert temperature** and
**Calibration temperature** are in **Settings**.

## Troubleshooting

- **Card missing or “Custom element doesn't exist”:** Confirm the Chihiros
  integration is loaded, then reload the browser or reopen the companion app.
- **Device not found:** Check that the device is loaded in the Chihiros
  integration. Re-select it in the card editor if you removed and re-added it.
- **Unavailable:** Check the Bluetooth connection. An unavailable card
  doesn't mean a program stored on the device has stopped.
