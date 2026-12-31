import { join } from 'node:path';
import { test, expect } from '@playwright/test';
import { addDevice, login, onboard, request, service, ws } from './home-assistant.js';

const output = process.env.CHIHIROS_SCREENSHOT_DIR;
const dashboard = 'chihiros-cards';
const weekdays = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday'];
const weekend = ['saturday', 'sunday'];
const width = 1440;
const captureTime = new Date('2026-12-21T11:00:00Z');

test.use({ viewport: { width, height: 1100 }, deviceScaleFactor: 2, colorScheme: 'light', locale: 'en-US', timezoneId: 'UTC', actionTimeout: 10_000 });

async function configurePump(device) {
  await ws({ type: 'config_entries/update', entry_id: device.entry, title: device.title });
  await request(`/api/config/config_entries/entry/${device.entry}/reload`, {});
  const demos = [
    { liquid: 'Macronutrients', remaining: 360, mode: 'free', daily_ml: 5, points: [{ start: '08:00', end: '20:00', count: 3 }] },
    { liquid: 'Micronutrients', remaining: 140, mode: 'single', daily_ml: 2, points: [{ start: '12:00', ml: 2 }] },
  ];
  for (const [i, { liquid, remaining, ...schedule }] of demos.entries()) {
    const e = device.layout.channels[i].entities;
    await service('text', 'set_value', { entity_id: e.liquid, value: liquid });
    await service('number', 'set_value', { entity_id: e.container_size, value: 500 });
    await service('number', 'set_value', { entity_id: e.container_remaining, value: remaining });
    await service('chihiros', 'set_dosing_schedule', { device_id: device.id, channel: i + 1, compensate: false, active: true, ...schedule });
  }
}

async function configureLamp(device) {
  const schedule = { device_id: device.id, periods: [
    { start: '09:00', end: '18:00', brightness: { red: 120, green: 80, blue: 65, white: 40 }, ramp_up_minutes: 45, weekdays },
    { start: '10:00', end: '19:30', brightness: { red: 80, green: 45, blue: 70, white: 35 }, ramp_up_minutes: 60, weekdays: weekend },
  ] };
  await service('chihiros', 'set_schedule', schedule);
}

async function configureStirrer(device, pump) {
  await service('chihiros', 'set_stirrer_master', { device_id: device.id, master_device_id: pump.id });
  for (const [i, speed] of [14, 20].entries()) {
    await service('chihiros', 'set_stirrer_settings', { device_id: device.id, channel: i + 1, speed, pre_seconds: 0 });
  }
}

async function temperatureHistory(id, means) {
  const hour = 3600000;
  const start = captureTime.getTime() - means.length * hour;
  await ws({
    type: 'recorder/import_statistics',
    metadata: {
      statistic_id: id, source: 'recorder', name: null, has_sum: false, mean_type: 1,
      unit_class: 'temperature', unit_of_measurement: '°C',
    },
    stats: means.map((mean, index) => ({
      start: new Date(start + index * hour).toISOString(), mean, min: mean - 0.1, max: mean + 0.1,
    })),
  });
}

async function configureHeater(card) {
  await card.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  for (const [i, start, end, temperature] of [[1, '08:00', '22:00', '25'], [2, '22:00', '08:00', '24']]) {
    await card.getByRole('button', { name: 'Add period' }).click();
    await card.getByLabel(`Period ${i} · Start`).fill(start);
    await card.getByLabel(`Period ${i} · End`).fill(end);
    await card.getByLabel(`Period ${i} · Temp`).fill(temperature);
  }
  await card.getByRole('button', { name: 'Save and enable Auto' }).click();
  await expect(card.getByText('08:00–22:00 · 25 °C', { exact: true })).toBeVisible();
  await card.getByRole('button', { name: 'Back', exact: true }).click();
}

async function configureCo2(card) {
  await card.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  await card.getByLabel('Period 1 · Start').fill('08:00');
  await card.getByLabel('Period 1 · End').fill('12:00');
  await card.getByRole('switch', { name: /Period 1/ }).click();
  await card.getByRole('button', { name: 'Add period' }).click();
  await card.getByLabel('New period 2 · Start').fill('15:00');
  await card.getByLabel('New period 2 · End').fill('20:00');
  await card.getByRole('switch', { name: /New period 2/ }).click();
  await card.getByRole('button', { name: 'Save schedule' }).click();
  await expect(card.page().getByRole('status').filter({ hasText: 'Schedule saved.' }).last()).toBeVisible();
}

test('capture dashboard documentation', async ({ page }) => {
  test.skip(!output, 'Run npm run screenshots to capture in an isolated Home Assistant instance.');
  test.setTimeout(240_000);
  await onboard('Aquarium Demo');
  const devices = {
    light: { ...await addDevice('02'), title: 'WRGB II Pro' },
    pump: { ...await addDevice('04', { pump_count: 2 }), title: 'Fertilizer Doser', colors: ['#15803d', '#c2410c'] },
    stirrer: { ...await addDevice('0F', { stirrer_channel_count: 2 }), title: 'Magnetic Stirrer' },
    co2: { ...await addDevice('11'), title: 'CO₂ Controller' },
    fan: { ...await addDevice('15'), title: 'Cooling Fan' },
    heater: { ...await addDevice('10'), title: 'Heater' },
  };
  await ws({ type: 'lovelace/dashboards/create', url_path: dashboard, title: 'Chihiros', icon: 'mdi:fishbowl', show_in_sidebar: true, require_admin: false });
  await ws({ type: 'lovelace/config/save', url_path: dashboard, config: { title: 'Chihiros', views: [{
    title: 'Aquarium', path: 'overview', type: 'masonry', cards: Object.values(devices).map(({ id, title, colors }) => ({ type: 'custom:chihiros-card', device: id, title, colors })),
  }] } });
  await configurePump(devices.pump);
  await configureLamp(devices.light);
  await configureStirrer(devices.stirrer, devices.pump);
  await service('chihiros', 'set_fan_schedule', { device_id: devices.fan.id, periods: [
    { start: '09:00', end: '18:00', speed: 60, weekdays: 127 },
    { start: '22:00', end: '06:00', speed: 30, weekdays: 127 },
  ] });

  await temperatureHistory(devices.heater.layout.parts.heater_current_temperature_celsius, [
    24.7, 24.9, 25, 25.1, 25.2, 25, 25.1, 25, 24.9, 24.8, 24.9, 24.7,
    24.5, 24.3, 24.2, 24, 24.1, 24, 23.9, 24, 23.8, 23.7, 23.8, 24,
  ]);
  await temperatureHistory(devices.fan.layout.parts.fan_temperature_celsius, [
    26.4, 26.8, 27, 27.1, 26.9, 27.2, 27.1, 26.7, 26.5, 26.3, 26.2, 26,
    25.7, 25.6, 25.3, 25.2, 25.4, 25.3, 25.5, 25.4, 25.6, 25.9, 26.1, 26.4,
  ]);
  await page.clock.setFixedTime(captureTime);
  await login(page, `/${dashboard}/overview`, Object.keys(devices).length);
  const allCards = page.locator('chihiros-card');
  const card = (key) => allCards.filter({ has: page.getByRole('heading', { name: devices[key].title, exact: true }) });
  await service('chihiros', 'set_heater_auto_defaults', { device_id: devices.heater.id, temperature_c: 25, power_watts: 200 });
  await configureHeater(card('heater'));
  await configureCo2(card('co2'));
  await page.reload(); // Return to the overview with no focused controls or transient success messages.

  await expect(card('heater').getByText('Next: 22:00')).toBeVisible();
  await expect(card('co2').getByText('9 h daily', { exact: true })).toBeVisible();
  await expect(card('pump').getByText(/360 \/ 500 mL/)).toBeVisible();
  await expect(card('pump').getByText(/140 \/ 500 mL/)).toBeVisible();
  await expect(card('light').getByText(/Red 120%/)).toBeVisible();
  await expect(card('light').getByText(/^\d+ W$/)).toBeVisible();
  await expect(card('light').getByRole('img', { name: /Red 120%.*Blue 65%.*Now: 11:00/ })).toBeVisible();
  await expect(card('pump').getByRole('img', { name: /08:00 · 1.6 mL, 14:00 · 1.6 mL, 20:00 · 1.6 mL/ })).toBeVisible();
  await expect(card('heater').getByText('Target', { exact: true })).toBeVisible();
  await expect(card('heater').getByText('Heating · Power: 30 W')).toBeVisible();
  const schedule = card('heater').getByRole('img', { name: /08:00–22:00 · 25 °C.*22:00–08:00 · 24 °C/ });
  await expect(schedule).toBeVisible();
  const levels = await schedule.locator('.schedule-level').evaluateAll((labels) =>
    labels.sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top).map((label) => label.textContent));
  expect(levels).toEqual(['25 °C', '24 °C']);
  await expect(schedule.getByText('08:00')).toBeVisible();
  await expect(schedule.getByText('22:00')).toBeVisible();
  for (const device of ['heater', 'fan']) {
    const history = card(device).getByRole('region', { name: 'Water temperature · Last 24 hours' });
    const toggle = card(device).locator('summary').filter({ hasText: 'Water temperature · Last 24 hours' });
    await expect(history).toBeHidden();
    await toggle.click();
    await expect(history.getByRole('img')).toBeVisible();
    await toggle.click();
    await expect(history).toBeHidden();
  }
  await page.mouse.move(0, 0);
  await page.evaluate(() => window.scrollTo(0, 0));
  await expect(card('light').getByText(/unsaved draft/)).toHaveCount(0);
  await expect(card('pump').getByRole('switch', { name: /Pump [12] schedule/, checked: true })).toHaveCount(2);
  const speed = card('fan').getByRole('img', { name: /Scheduled speed: 09:00–18:00 · 60%.*22:00–06:00 · 30%/ });
  await expect(speed.locator('.schedule-level')).toHaveText(['0%', '50%', '100%']);
  await expect(speed.locator('.setpoint')).toHaveCount(3);
  await expect(card('fan').getByText('Next: 18:00')).toBeVisible();
  await expect(card('stirrer').getByText(/Linked pump: Fertilizer Doser/)).toBeVisible();
  await expect(card('stirrer').getByRole('switch', { name: 'Macronutrients' })).toBeVisible();
  await expect(card('stirrer').getByRole('switch', { name: 'Micronutrients' })).toBeVisible();
  await page.evaluate(() => document.fonts.ready.then(() => undefined));

  const dashboardHeight = await allCards.evaluateAll((cards) => Math.ceil(Math.max(...cards.map((el) => el.getBoundingClientRect().bottom))) + 12);
  await page.setViewportSize({ width, height: dashboardHeight });
  const options = { animations: 'disabled', scale: 'device' };
  await page.screenshot({ ...options, path: join(output, 'overview.png') });
  for (const key of ['pump', 'heater', 'co2', 'stirrer', 'fan']) {
    await card(key).screenshot({ ...options, path: join(output, `${key}.png`) });
  }
  // Keep the schedule in the overview and show the same blend's wattage in manual mode.
  await service('chihiros', 'set_led_levels', { device_id: devices.light.id, levels: [120, 80, 65, 40] });
  await expect(card('light').getByRole('slider', { name: /Red brightness/ })).toHaveValue('120');
  await expect(card('light').getByText(/^\d+ W$/)).toBeVisible();
  await card('light').screenshot({ ...options, path: join(output, 'light.png') });
  const editPump = card('pump').getByRole('button', { name: 'Edit schedule · Pump 1' });
  await editPump.click();
  const editor = allCards.filter({ has: page.getByRole('heading', { name: 'Macronutrients · Pump 1', exact: true }) });
  await expect(editor.getByText(/5 mL requested/)).toBeVisible();
  await expect(editor.locator('.dose-times')).toContainText('14:00');
  // Fit the tall editor in one viewport so the sticky HA toolbar cannot cover its heading.
  const editorHeight = await editor.evaluate((el) => Math.ceil(el.getBoundingClientRect().height));
  await page.setViewportSize({ width, height: editorHeight + 128 });
  await expect.poll(async () => (await editor.boundingBox()).y).toBeGreaterThanOrEqual(56);
  await page.mouse.move(0, 0);
  await editor.screenshot({ ...options, path: join(output, 'pump-settings.png') });

  const lamp = card('light');
  const edit = lamp.getByRole('button', { name: 'Edit schedule', exact: true });
  await configureLamp(devices.light);
  await edit.click();
  await expect(lamp.getByText('Estimated peak power')).toHaveCount(2);
  await lamp.locator('summary').filter({ hasText: /^Period 2/ }).click();
  await expect(lamp.getByText('41 W', { exact: true })).toBeVisible();
  const lampHeight = await lamp.evaluate((el) => Math.ceil(el.getBoundingClientRect().height));
  await page.setViewportSize({ width, height: lampHeight + 128 });
  await page.evaluate(() => window.scrollTo(0, 0));
  await expect.poll(async () => (await lamp.boundingBox()).y).toBeGreaterThanOrEqual(56);
  await page.mouse.move(0, 0);
  await lamp.screenshot({ ...options, path: join(output, 'light-periods.png') });

  const times = [420, 480, 600, 720, 900, 1050, 1140];
  const blends = [
    [0, 0, 0, 0], [25, 10, 20, 5], [95, 55, 60, 30], [120, 80, 65, 40],
    [105, 65, 70, 30], [55, 25, 40, 15], [0, 0, 0, 0],
  ];
  const curve = Object.fromEntries([0, 1, 2, 3].map((ch) => [ch, times.map((minute, i) => [minute, blends[i][ch]])]));
  await service('chihiros', 'set_auto_curve', { device_id: devices.light.id, curve });
  await page.reload();
  await edit.click();
  const time = lamp.getByRole('textbox', { name: 'Time', exact: true });
  await time.fill('12:00');
  await time.blur();
  await expect(lamp.getByText('60 W', { exact: true })).toBeVisible();
  await page.mouse.move(0, 0);
  await lamp.screenshot({ ...options, path: join(output, 'light-curve.png') });

  // The delivered daily amount remains visible alongside the save action.
  await page.setViewportSize({ width: 360, height: 800 });
  await page.reload();
  await editPump.click();
  const dailyDose = editor.getByLabel('Daily dose (mL)');
  await dailyDose.click();
  await dailyDose.fill('5.2');
  await expect(editor.getByText('5.1 mL/day · 3 × 1.7 mL')).toBeInViewport();
  await editor.getByRole('button', { name: 'Save schedule' }).click();
  const dialog = editor.getByRole('dialog');
  await expect(dialog).toContainText('Macronutrients');
  await expect(dialog).toContainText('5.1 mL');
  await dialog.getByRole('button', { name: 'Cancel' }).click();
});
