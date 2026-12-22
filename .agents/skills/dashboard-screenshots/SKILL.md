---
name: dashboard-screenshots
description: Refresh the Chihiros Home Assistant dashboard screenshots in the README and dashboard-card guide. Use when asked for updated screenshots or a new dashboard capture.
---

# Refresh dashboard screenshots

From the repository root, with Docker running and Node.js 22+ installed:

```sh
npm --prefix frontend ci
npm --prefix frontend exec -- playwright install --with-deps chromium
npm --prefix frontend run screenshots
```

If the bundle check reports a stale dashboard bundle, run `npm --prefix frontend run build` and rerun the capture. If port 8125 is occupied, set `HA_PORT` to a free local port; do not stop the existing service. The command starts a fresh, loopback-only Home Assistant container with simulated devices and replaces the eight PNGs under `docs/images/dashboard/` only after capture succeeds. Do not use a personal Home Assistant instance or pair real hardware.

The fixture is `frontend/tests/screenshots.spec.js`. Show one planted aquarium with one device per family: light, fertilizer doser, stirrer, heater, CO₂ controller, and cooling fan. Save schedules on every device. Give the dosing channels distinct liquid names, nonempty container levels, and enabled schedules. Keep the legacy dosing windows example that rounds 5 mL to three 1.6 mL doses unless the guide changes. Prepare examples through the Home Assistant API or visible controls, never by editing page state.

Open the new overview, individual cards, and pump schedule editor. Check for clipped controls, unavailable devices, and empty schedules; verify that the README and `docs/dashboard-card.md` alt text match the current images. Update the fixture or alt text if needed, then rerun the capture. Include the PNGs in the change.
