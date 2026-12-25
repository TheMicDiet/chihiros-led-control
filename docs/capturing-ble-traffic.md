# Capturing Bluetooth Traffic From Chihiros Devices

Record BLE traffic between the My Chihiros app and a device to reverse-engineer new models or protocols. The recommended Android method requires no root.

## What to capture

Run one slow, deliberate session (~5 s between actions; note clock times) and repeat it once so command patterns are easy to spot. Disable unrelated Bluetooth devices (watch, earbuds, car) first.

1. Connect to the device.
2. Toggle power on, then off.
3. Try several main values (brightness, temperature, dose, speed).
4. Exercise secondary features (schedule, timer, calibration).
5. Refresh/read status, then disconnect.

## Method 1 (recommended): Android HCI snoop log

1. **Enable developer options:** Settings → About phone → tap **Build number** 7 times.
2. **Enable logging:** Settings → Developer options → **Bluetooth HCI snoop log**. Restart Bluetooth if needed; note start/end times (old entries may remain).
3. **Perform actions** slowly in My Chihiros and record timestamps.
4. **Stop logging:** Toggle Bluetooth off/on to flush, disable **Bluetooth HCI snoop log**, wait a few seconds.
5. **Retrieve `btsnoop_hci.log`:**
   - **File manager / USB:** Often at internal storage root as `btsnoop_hci.log`.
   - **adb:** Enable USB debugging, install [platform-tools](https://developer.android.com/tools/releases/platform-tools), then run `adb pull /sdcard/btsnoop_hci.log` or `adb bugreport` (extract `FS/data/misc/bluetooth/logs/btsnoop_hci.log` from the zip).

Attach `btsnoop_hci.log` to the GitHub issue (note that raw logs include Bluetooth addresses and unrelated device traffic).

### Optional: inspect in Wireshark

Open the log in [Wireshark](https://www.wireshark.org/) and filter with `btatt`:
- Phone → device: `btatt.opcode == 0x12` (Write Request) or `0x52` (Write Command)
- Device → phone: `btatt.opcode == 0x1b` (Handle Value Notification)

## Method 2 (optional): nRF Connect GATT check

With [nRF Connect for Android](https://www.nordicsemi.com/Products/Development-tools/nrf-connect-for-mobile), note the advertised name (e.g. `DY...`) and screenshot the service/characteristic list to confirm whether it uses Nordic UART (`6e400001-b5a3-f393-e0a9-e50e24dcca9e`).

## If you only have an iPhone

iOS has no equivalent no-root HCI snoop workflow. Borrowing an Android phone for ~10 minutes is fastest; otherwise mention it on the issue.

## Issue checklist

- [ ] Capture file (`btsnoop_hci.log`)
- [ ] Phone model and Android version
- [ ] My Chihiros app version
- [ ] Product/model variant and firmware version (if shown)
- [ ] Advertised device name
- [ ] Actions performed with approximate times
- [ ] (Optional) nRF Connect service screenshot
