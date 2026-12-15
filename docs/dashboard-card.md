# Chihiros dashboard card

Add one **Chihiros** card per device. Choose a device and the card shows the
controls its model supports. The screenshots below use simulated devices in
Home Assistant. The doses, times and temperatures are examples, not recommendations.

[Setup](#add-the-card) · [Dosing pump](#dosing-pump) · [Lamp](#lamp) ·
[Heater](#heater) · [CO₂ controller](#co2-controller) · [Magnetic stirrer](#magnetic-stirrer)

## Add the card

The optional card comes with the [Chihiros integration](../README.md#home-assistant).
No separate Marketplace download is needed. Add your device to the integration first.

1. As an administrator, open **Settings → Dashboards → ⋮ → Resources**.
   If **Resources** is hidden, enable **Advanced Mode** in your profile.
2. Select **Add resource**. Enter `/chihiros_static/chihiros-card.js` and
   choose **JavaScript module**. Register this resource **once**, even if
   you have several devices.
3. Reload the page. Edit your dashboard, select **Add card**, and search
   for **Chihiros**.
4. Select your device, optionally give the card a title, and save. Repeat
   this step to add another device.

### YAML alternative

Existing `custom:chihiros-pump-card` configurations still work. For new
cards, use `custom:chihiros-card` for all device types.

After registering the resource, you can also add a manual card. Open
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
English and Hungarian. The sliders icon opens **Settings**; on a pump, use
the icon on the channel you want to edit. The back arrow returns to the
main view without discarding changes already stored in Home Assistant.

## Dosing pump

<img src="images/dashboard/pump.png" width="408" alt="Two pump channels: Macronutrients has 67% left and its schedule is on; Micronutrients has 13% left and its schedule is off.">

The ring shows the estimated amount left in each container. After a full
refill, select **Refilled** and confirm to reset the level to the container
size. For a partial refill, edit **In the container now** in that channel's
settings instead.

**Dose now** sends a single manual dose, even if the schedule is off.
Check the liquid and amount in the confirmation before proceeding. The
button is disabled while the request is pending. If Home Assistant can't
confirm the result, check the pump before dosing again to avoid a double dose.

### Set up a dosing schedule

<img src="images/dashboard/pump-settings.png" width="408" alt="Pump 1 editor with Monday, Wednesday and Friday selected, a single 5 mL dose at 10:00, and confirmation that saving left the channel paused.">

1. Open the channel's settings. Choose **Single**, **24 hours**, **Timer**
   or **Custom**. Select at least one weekday.
2. Set the time and amount. Check the summary above **Save schedule**.
   In the example, the pump will dispense 5 mL once on each selected day,
   not 5 mL spread over the week.
3. Select **Save schedule** to send the draft to the pump. If the channel
   was paused, it stays paused. Return to the main view and turn on the
   channel's schedule switch when you're ready.

**Container** and **Manual dosing** settings take effect independently of
**Save schedule**. Changing **Manual dose** sets the amount for the next
**Dose now** action; it doesn't dispense liquid.

## Lamp

<img src="images/dashboard/light.png" width="408" alt="WRGB II Pro in manual mode with separate red, green, blue and white sliders and a draft from 08:00 to 20:00.">

Use the header switch for power and the sliders for brightness. The number
of sliders depends on the lamp. Fan controls appear on compatible models.

**Auto mode** runs the program already on the lamp. The timeline marked
**Schedule draft** previews the settings in Home Assistant, not a readback.
On supported lamps, **Replace light schedule** replaces the stored program
with one daily scene. For a short override, use **Temporary light** instead.
See [light schedules](lights.md) for restore behavior and
acclimatization.

## Heater

<img src="images/dashboard/heater.png" width="408" alt="Heater measuring 76.1 °F and drawing 30 W, with a 78.8 °F target in Manual mode.">

The large temperature is the reading; **Target** is the setpoint. Changing
the target with **−** or **+** switches the heater to **Manual**. **Waiting
for readings** means measurements haven't arrived, not that the heater is off.

**Auto** runs the stored program. In settings, **Save schedule** replaces it
with up to five non-overlapping periods and selects Auto. Equal start and end
times mark an unused period. Saving with all periods unused clears the program.

## CO2 controller

<img src="images/dashboard/co2.png" width="408" alt="Two enabled CO₂ periods, 08:00–12:00 and 15:00–20:00, with the next scheduled change at 20:00.">

The header projects the current state and next change from the enabled
periods. It **doesn't measure valve position or CO₂ concentration**. The
triangle above the 24-hour bar marks the current time in Home Assistant's
time zone.

To edit a period, open settings, switch it off, change the times, then
switch it back on to apply them. To add or remove a period, go to
**Settings → Devices & services → Chihiros** and select **Configure** for
the controller. [CO₂ schedule limits](co2.md#daily-schedules)
apply to all enabled periods.

## Magnetic stirrer

<img src="images/dashboard/stirrer.png" width="408" alt="Channel 1 running at speed 14 and channel 2 stopped with a set speed of 20.">

Each channel has its own switch and speed slider. **Set speed** on a stopped
channel is the configured speed, not a running motor. The stirrer doesn't
report its state, so **Running** and **Stopped** reflect Home Assistant's
last command. The optional pre-run setting is for a stirrer linked to a
pump; its number entity is disabled by default.

## Troubleshooting

- **Card missing or “Custom element doesn't exist”:** Check the resource URL
  and module type, then reload the browser or reopen the companion app.
- **Device not found:** Check that the device is loaded in the Chihiros
  integration. Re-select it in the card editor if you removed and re-added it.
- **Unavailable:** Check the Bluetooth connection. An unavailable card
  doesn't mean a program stored on the device has stopped.
