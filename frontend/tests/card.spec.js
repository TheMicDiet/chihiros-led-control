import { randomUUID } from 'node:crypto';
import { test, expect } from '@playwright/test';

const origin = 'http://127.0.0.1:8125';
const credentials = { username: 'cardtest', password: process.env.CARD_TEST_PASSWORD || randomUUID() };
let token;
let devices;

async function request(path, data, authenticated = true) {
  const response = await fetch(`${origin}${path}`, {
    method: data === undefined ? 'GET' : 'POST',
    headers: {
      ...(authenticated ? { Authorization: `Bearer ${token}` } : {}),
      ...(data === undefined ? {} : { 'Content-Type': 'application/json' }),
    },
    ...(data === undefined ? {} : { body: JSON.stringify(data) }),
  });
  const text = await response.text();
  if (!response.ok) throw new Error(`${path}: ${response.status} ${text}`);
  return text ? JSON.parse(text) : null;
}

async function ws(message) {
  const socket = new WebSocket(`${origin.replace('http:', 'ws:')}/api/websocket`);
  try {
    return await new Promise((resolve, reject) => {
      socket.onerror = () => reject(new Error('Home Assistant websocket failed'));
      socket.onmessage = ({ data }) => {
        const reply = JSON.parse(data);
        if (reply.type === 'auth_required') socket.send(JSON.stringify({ type: 'auth', access_token: token }));
        if (reply.type === 'auth_invalid') reject(new Error('Home Assistant websocket authentication failed'));
        if (reply.type === 'auth_ok') socket.send(JSON.stringify({ id: 1, ...message }));
        if (reply.type === 'result') {
          if (reply.success) resolve(reply.result);
          else reject(new Error(JSON.stringify(reply.error)));
        }
      };
    });
  } finally {
    socket.close();
  }
}

async function addDevice(suffix, details) {
  let flow = await request('/api/config/config_entries/flow', { handler: 'chihiros' });
  const path = `/api/config/config_entries/flow/${flow.flow_id}`;
  flow = await request(path, { address: `FA:CE:C0:00:00:${suffix}` });
  if (flow.type === 'form') flow = await request(path, details);
  if (flow.type !== 'create_entry') throw new Error(`Chihiros setup failed: ${JSON.stringify(flow)}`);
  const registry = await ws({ type: 'config/device_registry/list' });
  const device = registry.find((item) => item.config_entries.includes(flow.result.entry_id));
  if (!device) throw new Error(`Device missing for ${suffix}`);
  return { entry: flow.result.entry_id, id: device.id, layout: await ws({ type: 'chihiros/device_entities', device_id: device.id }) };
}

async function service(domain, action, data) {
  await request(`/api/services/${domain}/${action}`, data);
}
async function state(id) { return request(`/api/states/${id}`); }
async function optionFlow(entry, step, data) {
  let flow = await request('/api/config/config_entries/options/flow', { handler: entry });
  const path = `/api/config/config_entries/options/flow/${flow.flow_id}`;
  flow = await request(path, { next_step_id: step });
  flow = await request(path, data);
  if (flow.type !== 'create_entry') throw new Error(`Options failed: ${JSON.stringify(flow)}`);
}
async function login(page) {
  await page.goto(`${origin}/chihiros-cards/overview`);
  await page.locator('input[name="username"]').fill(credentials.username);
  await page.locator('input[name="password"]').fill(credentials.password);
  await page.getByRole('button', { name: /log in/i }).click();
  await expect(page.locator('chihiros-card h2')).toHaveCount(Object.keys(devices).length, { timeout: 15_000 });
}
async function card(page, title) {
  // Pump settings replace the device heading with the channel name.
  const cards = page.locator('chihiros-card');
  const index = (await cards.locator('h2').allTextContents()).indexOf(title);
  expect(index).toBeGreaterThanOrEqual(0);
  return cards.nth(index);
}
function field(cardElement, id) { return cardElement.locator(`input[data-entity="${id}"]`); }

test.describe.configure({ mode: 'serial' });
test.beforeAll(async () => {
  test.setTimeout(240_000);
  await expect.poll(async () => {
    try { return (await fetch(`${origin}/api/onboarding`)).ok; } catch { return false; }
  }, { timeout: 180_000, intervals: [1000, 2000, 5000] }).toBe(true);
  const client = `${origin}/`;
  const user = await request('/api/onboarding/users', { client_id: client, name: 'Card Test', ...credentials, language: 'en' }, false);
  const response = await fetch(`${origin}/auth/token`, { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body: new URLSearchParams({ grant_type: 'authorization_code', code: user.auth_code, client_id: client }) });
  if (!response.ok) throw new Error(`Token exchange: ${response.status} ${await response.text()}`);
  token = (await response.json()).access_token;
  await request('/api/onboarding/core_config', {});
  await request('/api/onboarding/analytics', {});
  await request('/api/onboarding/integration', { client_id: client, redirect_uri: client });
  devices = {
    pump: await addDevice('04', { pump_count: 2 }),
    heater: await addDevice('10'),
    co2: await addDevice('11'),
    stirrer: await addDevice('0F', { stirrer_channel_count: 2 }),
    fan: await addDevice('05'),
  };
  await ws({ type: 'lovelace/resources/create', res_type: 'module', url: '/chihiros_static/chihiros-card.js' });
  await ws({ type: 'lovelace/dashboards/create', url_path: 'chihiros-cards', title: 'Chihiros', icon: 'mdi:fishbowl', show_in_sidebar: true, require_admin: false });
  await ws({ type: 'lovelace/config/save', url_path: 'chihiros-cards', config: { title: 'Chihiros', views: [{ title: 'Overview', path: 'overview', type: 'masonry', cards: Object.entries(devices).map(([name, device]) => ({ type: 'custom:chihiros-card', device: device.id, title: `Test ${name}` })) }] } });
});
test.beforeEach(async ({ page }) => { await login(page); });

test('invalid schedule draft cannot save or enable the previous values', async ({ page }) => {
  const pump = await card(page, 'Test pump');
  const channel = devices.pump.layout.channels[0].entities;
  await service('number', 'set_value', { entity_id: channel.daily_dose, value: 4 });
  await expect.poll(async () => Number((await state(channel.daily_dose)).state)).toBe(4);
  await expect(pump.getByRole('switch', { name: /Pump 1 schedule/ })).toBeDisabled();
  await pump.getByRole('button', { name: 'Pump 1 settings' }).click();
  const draft = field(pump, channel.daily_dose);
  await expect(draft).toBeVisible();
  await expect(pump.getByRole('button', { name: 'Save schedule' })).toBeEnabled();
  await draft.fill('999999');
  await draft.blur();
  await expect(pump.getByRole('button', { name: 'Save schedule' })).toBeDisabled();
  await pump.getByRole('button', { name: 'Back' }).click();
  await expect(pump.getByRole('switch', { name: /Pump 1 schedule/ })).toBeDisabled();
  expect((await state(channel.schedule)).state).toBe('off');
  await pump.getByRole('button', { name: 'Pump 1 settings' }).click();
  await draft.fill('5');
  await draft.blur();
  await pump.getByRole('button', { name: 'Save schedule' }).click();
  await expect(pump.getByText('Schedule saved · still paused.')).toBeVisible();
  const saved = await state(channel.schedule);
  expect(saved.state).toBe('off');
  expect(saved.attributes.saved_schedule.daily_ml).toBe(5);
  await pump.getByRole('button', { name: 'Monday' }).click();
  await pump.getByRole('button', { name: 'Back' }).click();
  await expect(pump.getByText(/Draft changed/)).toBeVisible();
  await expect(pump.getByRole('switch', { name: /Pump 1 schedule/ })).toBeEnabled();
});

test('clearing a liquid name restores the pump label', async ({ page }) => {
  const pump = await card(page, 'Test pump');
  const channel = devices.pump.layout.channels[0].entities;
  await service('text', 'set_value', { entity_id: channel.liquid, value: 'Trace elements' });
  await expect(pump.getByText('Trace elements', { exact: true })).toBeVisible();
  await pump.getByRole('button', { name: 'Pump 1 settings' }).click();
  const liquid = field(pump, channel.liquid);
  await liquid.fill('');
  await liquid.blur();
  await pump.getByRole('button', { name: 'Back' }).click();
  await expect(pump.locator('article').first().getByRole('strong')).toHaveText('Pump 1');
  expect((await state(channel.liquid)).state).not.toBe('Trace elements');
});

test('an invalid CO₂ time cannot enable the old period', async ({ page }) => {
  const co2 = await card(page, 'Test co2');
  const parts = devices.co2.layout.parts;
  await service('switch', 'turn_off', { entity_id: parts.co2_schedule });
  await co2.getByRole('button', { name: 'Settings · Test co2' }).click();
  await expect(co2.getByRole('switch', { name: 'Period 1' })).toBeEnabled();
  // Valid HTML time, rejected by HA because it ends before the start.
  await field(co2, parts.co2_end).fill('08:00');
  const toggle = co2.getByRole('switch', { name: 'Period 1' });
  await toggle.click();
  await expect(field(co2, parts.co2_end)).toHaveAttribute('aria-invalid', 'true');
  await expect(co2.getByRole('switch', { name: 'Period 1' })).toBeDisabled();
  expect((await state(parts.co2_schedule)).state).toBe('off');
});

test('rapid heater target edit is committed before switching to Auto', async ({ page }) => {
  const heater = await card(page, 'Test heater');
  const parts = devices.heater.layout.parts;
  await service('select', 'select_option', { entity_id: parts.heater_mode, option: 'manual' });
  const initial = Number((await state(parts.heater_temperature)).state);
  await heater.getByRole('button', { name: 'Raise target temperature' }).click();
  await heater.getByRole('button', { name: 'Auto', exact: true }).click();
  await expect.poll(async () => Number((await state(parts.heater_temperature)).state)).toBeGreaterThan(initial);
  await expect.poll(async () => (await state(parts.heater_mode)).state.toLowerCase()).toBe('auto');
});

test('cancelling a heater schedule clear preserves Manual mode', async ({ page }) => {
  const heater = await card(page, 'Test heater');
  const parts = devices.heater.layout.parts;
  await service('select', 'select_option', { entity_id: parts.heater_mode, option: 'manual' });
  await heater.getByRole('button', { name: 'Settings · Test heater' }).click();
  const clear = heater.getByRole('button', { name: 'Clear schedule and select Auto' });
  const dialogPromise = page.waitForEvent('dialog');
  const click = clear.click();
  const dialog = await dialogPromise;
  expect(dialog.message()).toContain('Clear the entire stored heater schedule');
  await dialog.dismiss();
  await click;
  expect((await state(parts.heater_mode)).state).toBe('manual');
});

test('confirmation doses the displayed amount even if another client changes the volume', async ({ page }) => {
  const pump = await card(page, 'Test pump');
  const channel = devices.pump.layout.channels[0].entities;
  await service('number', 'set_value', { entity_id: channel.dose_volume, value: 2.5 });
  await expect(pump.getByRole('button', { name: /Dose now · 2.5 mL/ })).toBeVisible();
  const before = await state(channel.dosed_today);
  expect(before.attributes.unit_of_measurement).toBe('fl. oz.');
  const dialogPromise = page.waitForEvent('dialog');
  const click = pump.getByRole('button', { name: /Dose now · 2.5 mL/ }).click();
  const dialog = await dialogPromise;
  expect(dialog.message()).toContain('2.5 mL');
  await service('number', 'set_value', { entity_id: channel.dose_volume, value: 8 });
  await dialog.accept();
  await click;
  const mlPerFluidOunce = 29.5735295625;
  await expect.poll(async () => (Number((await state(channel.dosed_today)).state) - Number(before.state)) * mlPerFluidOunce)
    .toBeCloseTo(2.5, 1);
  await expect(pump.getByText('0.0845 fl. oz. dosed today')).toBeVisible();
});

test('linking a pump unlocks pre-run without a page reload', async ({ page }) => {
  // HA coalesces registry updates for 30 seconds before reloading the entry.
  test.setTimeout(60_000);
  const stirrer = await card(page, 'Test stirrer');
  await stirrer.getByRole('button', { name: 'Settings · Test stirrer' }).click();
  await expect(stirrer.getByText(/Link a dosing pump/i)).toBeVisible();
  const preRun = devices.stirrer.layout.channels[0].entities.pre_run;
  await expect(field(stirrer, preRun)).toHaveCount(0);
  await service('chihiros', 'set_stirrer_master', {
    device_id: devices.stirrer.id, master_device_id: devices.pump.id, mirror: false,
  });
  await expect(field(stirrer, preRun)).toBeEnabled({ timeout: 45_000 });
  await field(stirrer, preRun).fill('45');
  await field(stirrer, preRun).blur();
  await expect.poll(async () => Number((await state(preRun)).state)).toBe(45);
});

test('fan temperature uses the Home Assistant Fahrenheit unit', async ({ page }) => {
  const fan = await card(page, 'Test fan');
  await service('fan', 'set_percentage', { entity_id: devices.fan.layout.parts.fan, percentage: 50 });
  await expect.poll(async () => (await state(devices.fan.layout.parts.fan_temperature_celsius)).state).not.toBe('unknown');
  const temperature = await state(devices.fan.layout.parts.fan_temperature_celsius);
  expect(temperature.attributes.unit_of_measurement).toBe('°F');
  const displayed = new Intl.NumberFormat('en', { maximumFractionDigits: 1 }).format(Number(temperature.state));
  await expect(fan.getByText(`${displayed} °F`, { exact: false })).toBeVisible();
  await fan.getByRole('button', { name: 'Settings · Test fan' }).click();
  await fan.getByRole('button', { name: 'Fan Auto', exact: true }).click();
  await expect.poll(async () => (await state(devices.fan.layout.parts.fan)).attributes.preset_mode).toBe('Auto');
  await fan.getByRole('button', { name: 'Fan Manual', exact: true }).click();
  await expect.poll(async () => (await state(devices.fan.layout.parts.fan)).attributes.preset_mode).toBe('Manual');
  const speed = fan.getByRole('slider', { name: 'Manual fan speed' });
  await speed.press('Home');
  await expect.poll(async () => (await state(devices.fan.layout.parts.fan)).attributes.percentage).toBe(0);
  await speed.press('End');
  await expect.poll(async () => (await state(devices.fan.layout.parts.fan)).attributes.percentage).toBe(100);
});

test('cancelling light replacement keeps manual mode and rejects overnight drafts', async ({ page }) => {
  const fan = await card(page, 'Test fan');
  const parts = devices.fan.layout.parts;
  await service('switch', 'turn_off', { entity_id: parts.auto_mode });
  await fan.getByRole('button', { name: 'Settings · Test fan' }).click();
  const replace = fan.getByRole('button', { name: 'Replace light schedule' });
  await field(fan, parts.light_on_time).fill('10:00');
  await field(fan, parts.light_off_time).fill('08:00');
  await field(fan, parts.light_off_time).blur();
  await expect(replace).toBeDisabled();
  await field(fan, parts.light_off_time).fill('00:00');
  await field(fan, parts.light_off_time).blur();
  const dialogPromise = page.waitForEvent('dialog');
  const click = replace.click();
  const dialog = await dialogPromise;
  expect(dialog.message()).toContain('switch to Auto');
  await dialog.dismiss();
  await click;
  expect((await state(parts.auto_mode)).state).toBe('off');
});

test('temporary light distinguishes manual settings from current output', async ({ page }) => {
  const lamp = await card(page, 'Test fan');
  const parts = devices.fan.layout.parts;
  await service('light', 'turn_off', { entity_id: parts.rgbw });
  await lamp.getByRole('button', { name: /Temporary light · 15 min/ }).click();
  await expect(lamp.getByText(/min remaining/)).toBeVisible();
  await expect(lamp.getByText(/Last manual setting/)).toBeVisible();
  await expect(lamp.getByRole('switch', { name: 'Test fan · Lamp', exact: true })).toHaveCount(0);
  await lamp.getByRole('button', { name: 'End temporary light' }).click();
  await expect.poll(async () => (await state(parts.light_temporary_light)).state).toBe('off');
  expect((await state(parts.rgbw)).state).toBe('off');
});

test('CO₂ periods appear and disappear without reloading the dashboard', async ({ page }) => {
  const co2 = await card(page, 'Test co2');
  await expect(co2.getByRole('switch', { name: 'Period 1' })).toBeVisible();
  await optionFlow(devices.co2.entry, 'co2_add_schedule', { start: '15:00:00', end: '20:00:00' });
  await expect(co2.getByRole('switch', { name: 'Period 2' })).toBeVisible();
  await optionFlow(devices.co2.entry, 'co2_remove_schedule', { row_id: '2' });
  await expect(co2.getByRole('switch', { name: 'Period 2' })).toHaveCount(0);
  await expect(co2.getByRole('switch', { name: 'Period 1' })).toBeVisible();
});
