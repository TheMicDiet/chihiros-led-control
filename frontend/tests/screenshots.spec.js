import { join } from 'node:path';
import { test, expect } from '@playwright/test';
import { addDevice, login, onboard, service, ws } from './home-assistant.js';

const output = process.env.CHIHIROS_SCREENSHOT_DIR;
const dashboard = 'chihiros-cards';
const weekdays = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday'];
const weekend = ['saturday', 'sunday'];
const width = 1440;

test.use({ viewport: { width, height: 1100 }, deviceScaleFactor: 2, colorScheme: 'light', locale: 'en-US', timezoneId: 'UTC', actionTimeout: 10_000 });

async function configurePump(device) {
  const demos = [
    { liquid: 'Macronutrients', remaining: 360, mode: 'free', daily_ml: 5, points: [{ start: '08:00', end: '20:00', count: 3 }] },
    { liquid: 'Micronutrients', remaining: 140, mode: 'single', daily_ml: 2, points: [{ start: '12:00', ml: 2 }] },
  ];
  for (const [i, { liquid, remaining, ...schedule }] of demos.entries()) {
    const e = device.layout.channels[i].entities;
    await service('text', 'set_value', { entity_id: e.liquid, value: liquid });
    await service('number', 'set_value', { entity_id: e.container_size, value: 500 });
    await service('number', 'set_value', { entity_id: e.container_remaining, value: remaining });
    await service('chihiros', 'set_dosing_schedule', { device_id: device.id, channel: i + 1, ...schedule });
  }
}

async function configureLamp(device) {
  const schedule = { device_id: device.id, periods: [
    { start: '09:00', end: '18:00', brightness: { red: 120, green: 80, blue: 65, white: 40 }, ramp_up_minutes: 45, weekdays },
    { start: '10:00', end: '19:30', brightness: { red: 80, green: 45, blue: 70, white: 35 }, ramp_up_minutes: 60, weekdays: weekend },
  ] };
  await service('chihiros', 'set_schedule', schedule);
}

async function configureStirrer(device) {
  for (const [i, speed] of [14, 20].entries()) {
    await service('number', 'set_value', { entity_id: device.layout.channels[i].entities.speed, value: speed });
    await service('chihiros', 'set_stir_schedule', {
      device_id: device.id, channel: i + 1,
      points: i === 0 ? [{ start: '07:55', minutes: 5 }, { start: '13:55', minutes: 5 }, { start: '19:55', minutes: 5 }]
        : [{ start: '11:55', minutes: 5 }],
    });
  }
}

async function configureHeater(card) {
  await card.getByRole('button', { name: 'Settings · Heater' }).click();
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
  await card.getByRole('button', { name: 'Settings · CO₂ Controller' }).click();
  await card.getByLabel('Period 1 · Start').fill('08:00');
  await card.getByLabel('Period 1 · End').fill('12:00');
  await card.getByRole('switch', { name: /Period 1/ }).click();
  await card.getByRole('button', { name: 'Add period' }).click();
  await card.getByLabel('New period 2 · Start').fill('15:00');
  await card.getByLabel('New period 2 · End').fill('20:00');
  await card.getByRole('switch', { name: /New period 2/ }).click();
  await card.getByRole('button', { name: 'Save schedule' }).click();
  await expect(card.getByText('Schedule saved.')).toBeVisible();
}

test('capture dashboard documentation', async ({ page }) => {
  test.skip(!output, 'Run npm run screenshots to capture in an isolated Home Assistant instance.');
  test.setTimeout(240_000);
  await onboard('Aquarium Demo');
  const devices = {
    light: { ...await addDevice('02'), title: 'WRGB II Pro' },
    pump: { ...await addDevice('04', { pump_count: 2 }), title: 'Fertilizer Doser', colors: ['#0d9488', '#7c3aed'] },
    stirrer: { ...await addDevice('0F', { stirrer_channel_count: 2 }), title: 'Magnetic Stirrer' },
    heater: { ...await addDevice('10'), title: 'Heater' },
    co2: { ...await addDevice('11'), title: 'CO₂ Controller' },
    fan: { ...await addDevice('15'), title: 'Cooling Fan' },
  };
  await ws({ type: 'lovelace/dashboards/create', url_path: dashboard, title: 'Chihiros', icon: 'mdi:fishbowl', show_in_sidebar: true, require_admin: false });
  await ws({ type: 'lovelace/config/save', url_path: dashboard, config: { title: 'Chihiros', views: [{
    title: 'Aquarium', path: 'overview', type: 'masonry', cards: Object.values(devices).map(({ id, title, colors }) => ({ type: 'custom:chihiros-card', device: id, title, colors })),
  }] } });
  await configurePump(devices.pump);
  await configureLamp(devices.light);
  await configureStirrer(devices.stirrer);
  await service('chihiros', 'set_fan_schedule', { device_id: devices.fan.id, periods: [
    { start: '09:00', end: '18:00', speed: 60, weekdays: 127 },
    { start: '22:00', end: '06:00', speed: 30, weekdays: 127 },
  ] });

  await page.clock.setFixedTime(new Date('2026-12-21T11:00:00Z')); // Monday; show the same schedule marker in each run.
  await login(page, `/${dashboard}/overview`, Object.keys(devices).length);
  const allCards = page.locator('chihiros-card');
  const card = (key) => allCards.filter({ has: page.getByRole('heading', { name: devices[key].title, exact: true }) });
  await configureHeater(card('heater'));
  await configureCo2(card('co2'));
  await page.reload(); // Return to the overview with no focused controls or transient success messages.

  await expect(card('heater').getByText('08:00–22:00 · 25 °C', { exact: true })).toBeVisible();
  await expect(card('co2').getByText(/Scheduled daily: 9 h/)).toBeVisible();
  await expect(card('pump').getByText(/360 \/ 500 mL/)).toBeVisible();
  await expect(card('pump').getByText(/140 \/ 500 mL/)).toBeVisible();
  await expect(card('light').getByText(/Red 120%/)).toBeVisible();
  await expect(card('light').getByText(/^\d+ \/ 72 W$/)).toBeVisible();
  await expect(card('light').getByText(/unsaved draft/)).toHaveCount(0);
  await expect(card('pump').getByRole('switch', { name: /Pump [12] schedule/, checked: true })).toHaveCount(2);
  await expect(card('fan').getByText(/22:00–06:00 · 30%/)).toBeVisible();
  await expect(card('stirrer').getByRole('img')).toHaveCount(2);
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
  await expect(card('light').getByText(/^\d+ \/ 72 W$/)).toBeVisible();
  await card('light').screenshot({ ...options, path: join(output, 'light.png') });
  await card('pump').getByRole('button', { name: 'Pump 1 settings' }).first().click();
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
  const lampHeight = await lamp.evaluate((el) => Math.ceil(el.getBoundingClientRect().height));
  await page.setViewportSize({ width, height: lampHeight + 128 });
  await page.mouse.move(0, 0);
  await lamp.screenshot({ ...options, path: join(output, 'light-periods.png') });

  const times = [420, 480, 600, 720, 900, 1050, 1140];
  const levels = [
    [0, 0, 0, 0], [25, 10, 20, 5], [95, 55, 60, 30], [120, 80, 65, 40],
    [105, 65, 70, 30], [55, 25, 40, 15], [0, 0, 0, 0],
  ];
  const curve = Object.fromEntries([0, 1, 2, 3].map((ch) => [ch, times.map((minute, i) => [minute, levels[i][ch]])]));
  await service('chihiros', 'set_auto_curve', { device_id: devices.light.id, curve });
  await page.reload();
  await edit.click();
  const time = lamp.getByRole('textbox', { name: 'Time', exact: true });
  await time.fill('12:00');
  await time.blur();
  await expect(lamp.getByText('60 / 72 W', { exact: true })).toBeVisible();
  await page.mouse.move(0, 0);
  await lamp.screenshot({ ...options, path: join(output, 'light-curve.png') });
});
