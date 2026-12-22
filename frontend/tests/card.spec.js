import { randomUUID } from 'node:crypto';
import { test, expect } from '@playwright/test';

const origin = `http://127.0.0.1:${process.env.HA_PORT || 8125}`;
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
    apro: await addDevice('12'),
    stirrer: await addDevice('0F', { stirrer_channel_count: 2 }),
    fan: await addDevice('05'),
    wrgb: await addDevice('02'),
    coolingFan: await addDevice('15'),
    generic: await addDevice('14', { pump_count: 2 }),
    newCo2: await addDevice('16'),
  };
  await ws({ type: 'lovelace/dashboards/create', url_path: 'chihiros-cards', title: 'Chihiros', icon: 'mdi:fishbowl', show_in_sidebar: true, require_admin: false });
  await ws({ type: 'lovelace/config/save', url_path: 'chihiros-cards', config: { title: 'Chihiros', views: [{ title: 'Overview', path: 'overview', type: 'masonry', cards: Object.entries(devices).map(([name, device]) => ({ type: 'custom:chihiros-card', device: device.id, title: `Test ${name}` })) }] } });
});
test.beforeEach(async ({ page }) => { await login(page); });

test('cards in a Sections dashboard survive state updates during layout discovery', async ({ page }) => {
  const probe = 'sensor.chihiros_sections_probe';
  await request(`/api/states/${probe}`, { state: 'before' });
  await ws({ type: 'lovelace/dashboards/create', url_path: 'chihiros-sections', title: 'Chihiros Sections', show_in_sidebar: false, require_admin: false });
  await ws({ type: 'lovelace/config/save', url_path: 'chihiros-sections', config: {
    title: 'Chihiros Sections', views: [{ title: 'Sections', path: 'sections', type: 'sections', sections: [{
      type: 'grid', cards: [
        { type: 'custom:chihiros-card', device: devices.pump.id, title: 'Sections pump' },
        { type: 'custom:chihiros-card', device: devices.wrgb.id, title: 'Sections lamp' },
        { type: 'entity', entity: probe },
      ],
    }] }],
  } });

  // Hold real discovery responses while HA forwards its grid layout and publishes a state update.
  const held = [];
  let release = false;
  await page.routeWebSocket('**/api/websocket', (client) => {
    const server = client.connectToServer();
    const discoveryIds = new Set();
    client.onMessage((data) => {
      for (const msg of [JSON.parse(data.toString())].flat()) {
        if (msg.type === 'chihiros/device_entities') discoveryIds.add(msg.id);
      }
      server.send(data);
    });
    server.onMessage((data) => {
      const parsed = JSON.parse(data.toString());
      const messages = [parsed].flat();
      const delayed = messages.filter((msg) => msg.type === 'result' && discoveryIds.has(msg.id));
      if (release || !delayed.length) {
        client.send(data);
        return;
      }
      const remaining = messages.filter((msg) => !delayed.includes(msg));
      const send = (items) => client.send(JSON.stringify(Array.isArray(parsed) ? items : items[0]));
      if (remaining.length) send(remaining);
      for (const msg of delayed) {
        discoveryIds.delete(msg.id);
        held.push(() => send([msg]));
      }
    });
  });
  const section = page.locator('hui-grid-section');
  try {
    await page.goto(`${origin}/chihiros-sections/sections`);
    await expect.poll(() => held.length).toBe(2);
    const probeCard = section.locator('hui-entity-card');
    await expect(probeCard.getByText('before', { exact: true })).toBeVisible();
    await request(`/api/states/${probe}`, { state: 'after' });
    await expect(probeCard.getByText('after', { exact: true })).toBeVisible();
  } finally {
    release = true;
    held.forEach((send) => send());
  }
  await expect(section.locator('chihiros-card h2')).toHaveText(['Sections pump', 'Sections lamp']);
  await expect(section.locator('hui-error-card')).toHaveCount(0);
});

test('Chihiros appears once in the card picker with or without a legacy resource', async ({ page }) => {
  async function expectCardPickerEntry() {
    await page.getByRole('button', { name: 'Edit dashboard', exact: true }).click();
    await page.getByRole('button', { name: 'Add card', exact: true }).click();
    await page.getByRole('button', { name: 'Browse all cards', exact: true }).click();
    const entry = page.locator('hui-card-picker').getByText('Chihiros', { exact: true });
    await expect(entry).toHaveCount(1);
    await expect(entry).toBeVisible();
    await page.locator('hui-dialog-create-card').getByRole('button', { name: 'Close', exact: true }).click();
    await page.getByRole('button', { name: 'Done', exact: true }).click();
  }

  await expectCardPickerEntry();
  const resource = await ws({
    type: 'lovelace/resources/create', res_type: 'module', url: '/chihiros_static/chihiros-card.js',
  });
  try {
    await page.reload();
    await expect(page.locator('chihiros-card h2')).toHaveCount(Object.keys(devices).length);
    await expectCardPickerEntry();
  } finally {
    await ws({ type: 'lovelace/resources/delete', resource_id: resource.id });
  }
});

// Channel 2 is reserved for these journeys; clear every optional row so each
// case starts independently of the schedule left by the preceding case.
async function pumpScheduleEditor(page) {
  const pump = await card(page, 'Test pump');
  const e = devices.pump.layout.channels[1].entities;
  if ((await state(e.schedule)).state === 'on') await service('switch', 'turn_off', { entity_id: e.schedule });
  for (let slot = 1; slot <= 4; slot++) {
    await service('number', 'set_value', { entity_id: e[`timer_${slot}_ml`], value: 0 });
  }
  for (let window = 1; window <= 2; window++) {
    await service('number', 'set_value', { entity_id: e[`window_${window}_count`], value: 0 });
  }
  await service('select', 'select_option', { entity_id: e.days, option: 'monday' });
  await pump.getByRole('button', { name: 'Pump 2 settings' }).click();
  await expect(pump.getByRole('button', { name: 'Monday' })).toHaveAttribute('aria-pressed', 'true');
  return { pump, e, save: pump.getByRole('button', { name: 'Save schedule' }) };
}

async function setScheduleField(pump, id, value) {
  const input = field(pump, id);
  await input.fill(String(value));
  await input.blur();
  if (value.includes(':')) {
    await expect.poll(async () => (await state(id)).state.slice(0, 5)).toBe(value);
  } else {
    await expect.poll(async () => Number((await state(id)).state)).toBe(Number(value));
  }
}

async function selectScheduleMode(pump, e, label, mode) {
  await pump.getByRole('button', { name: label, exact: true }).click();
  await expect.poll(async () => (await state(e.schedule_type)).state).toBe(mode);
}

async function savePausedSchedule(pump, e, mode) {
  await expect(pump.getByRole('button', { name: 'Save schedule' })).toBeEnabled();
  await pump.getByRole('button', { name: 'Save schedule' }).click();
  await expect.poll(async () => (await state(e.schedule)).attributes.schedule_dirty).toBe(false);
  await expect.poll(async () => (await state(e.schedule)).attributes.saved_schedule?.type).toBe(mode);
  const saved = await state(e.schedule);
  expect(saved.state).toBe('off');
  return saved.attributes.saved_schedule;
}

test('pump 2 once daily saves its selected weekdays while paused', async ({ page }) => {
  test.setTimeout(60_000);
  const { pump, e } = await pumpScheduleEditor(page);
  await selectScheduleMode(pump, e, 'Once daily', 'single');
  await setScheduleField(pump, e.dose_time, '07:35');
  await setScheduleField(pump, e.daily_dose, '2.5');
  await pump.getByRole('button', { name: 'Tuesday' }).click();
  await expect(pump.getByRole('button', { name: 'Tuesday' })).toHaveAttribute('aria-pressed', 'true');
  const saved = await savePausedSchedule(pump, e, 'single');
  expect(saved.days).toBe('monday_tuesday');
  expect(saved.daily_ml).toBe(2.5);
  expect(saved.points).toHaveLength(1);
  expect(saved.points[0]).toMatchObject({ start_hour: 7, start_minute: 35, volume_ml: 2.5 });
  await pump.getByRole('button', { name: 'Back' }).click();
  await pump.getByRole('button', { name: 'Pump 2 settings' }).click();
  await expect(pump.getByRole('button', { name: 'Monday' })).toHaveAttribute('aria-pressed', 'true');
  await expect(pump.getByRole('button', { name: 'Tuesday' })).toHaveAttribute('aria-pressed', 'true');
});

test('pump 2 hourly validates and displays the quantized delivered volume', async ({ page }) => {
  test.setTimeout(60_000);
  const { pump, e, save } = await pumpScheduleEditor(page);
  await selectScheduleMode(pump, e, 'Hourly', 'auto');
  await setScheduleField(pump, e.hourly_minute, '17');
  await setScheduleField(pump, e.daily_dose, '4.7');
  await expect(save).toBeDisabled();
  await setScheduleField(pump, e.daily_dose, '5');
  await expect(pump.getByText('24 × 0.2 mL = 4.8 mL', { exact: false })).toBeVisible();
  await expect(pump.getByText(/5 mL requested/)).toBeVisible();
  await pump.locator('summary').click();
  const times = pump.locator('.dose-times span');
  await expect(times).toHaveCount(24);
  await expect(times.first()).toHaveText('00:17');
  await expect(times.last()).toHaveText('23:17');
  await expect(save).toBeEnabled();
  await setScheduleField(pump, e.daily_dose, '4.8');
  await expect(pump.getByText('24 × 0.2 mL = 4.8 mL', { exact: false })).toBeVisible();
  await expect(pump.getByText(/5 mL requested/)).toHaveCount(0);
  await expect(pump.getByText(/4.8 mL requested/)).toHaveCount(0);
  const saved = await savePausedSchedule(pump, e, 'auto');
  expect(saved.days).toBe('monday');
  expect(saved.daily_ml).toBe(4.8);
  expect(saved.points).toHaveLength(1);
  expect(saved.points[0]).toMatchObject({ start_hour: 0, start_minute: 17 });
});

test('pump 2 fixed times adds blank rows, rejects duplicates, and removes doses', async ({ page }) => {
  test.setTimeout(60_000);
  const { pump, e, save } = await pumpScheduleEditor(page);
  await selectScheduleMode(pump, e, 'Fixed times', 'timer');
  await expect(field(pump, e.timer_1_ml)).toHaveValue(/^0(?:\.0+)?$/);
  await expect(field(pump, e.timer_2_ml)).toHaveCount(0);
  await expect(save).toBeDisabled();
  await pump.getByRole('button', { name: 'Add dose', exact: true }).click();
  await expect(field(pump, e.timer_2_ml)).toHaveValue(/^0(?:\.0+)?$/);
  await expect(field(pump, e.timer_3_ml)).toHaveCount(0);
  await setScheduleField(pump, e.timer_1_time, '08:15');
  await setScheduleField(pump, e.timer_1_ml, '0.1');
  await expect(save).toBeDisabled();
  await setScheduleField(pump, e.timer_1_ml, '1.2');
  await setScheduleField(pump, e.timer_2_time, '08:15');
  await setScheduleField(pump, e.timer_2_ml, '0.8');
  await expect(save).toBeDisabled();
  await setScheduleField(pump, e.timer_2_time, '18:45');
  const saved = await savePausedSchedule(pump, e, 'timer');
  expect(saved.days).toBe('monday');
  expect(saved.daily_ml).toBe(2);
  expect(saved.points).toHaveLength(2);
  expect(saved.points[0]).toMatchObject({ start_hour: 8, start_minute: 15, volume_ml: 1.2 });
  expect(saved.points[1]).toMatchObject({ start_hour: 18, start_minute: 45, volume_ml: 0.8 });
  await pump.getByRole('button', { name: 'Remove dose 2' }).click();
  await expect.poll(async () => Number((await state(e.timer_2_ml)).state)).toBe(0);
  await expect(field(pump, e.timer_2_ml)).toHaveCount(0);
  const afterRemoval = await savePausedSchedule(pump, e, 'timer');
  expect(afterRemoval.points).toHaveLength(1);
  expect(afterRemoval.points[0]).toMatchObject({ start_hour: 8, start_minute: 15, volume_ml: 1.2 });
});

test('pump 2 windows validate dose times and limits, and remove windows', async ({ page }) => {
  test.setTimeout(60_000);
  const { pump, e, save } = await pumpScheduleEditor(page);
  await selectScheduleMode(pump, e, 'Windows', 'free');
  await expect(field(pump, e.window_1_count)).toHaveValue(/^0(?:\.0+)?$/);
  await expect(field(pump, e.window_2_count)).toHaveCount(0);
  await expect(save).toBeDisabled();
  await setScheduleField(pump, e.daily_dose, '5');
  await setScheduleField(pump, e.window_1_start, '08:00');
  await setScheduleField(pump, e.window_1_end, '08:20');
  await setScheduleField(pump, e.window_1_count, '3');
  await expect(save).toBeDisabled();
  await setScheduleField(pump, e.window_1_end, '20:00');
  await expect(pump.getByText('3 × 1.6 mL = 4.8 mL', { exact: false })).toBeVisible();
  const times = pump.locator('.dose-times');
  await expect(times).toContainText('08:00');
  await expect(times).toContainText('14:00');
  await expect(times).toContainText('20:00');
  await pump.getByRole('button', { name: 'Add window', exact: true }).click();
  await expect(field(pump, e.window_2_count)).toHaveValue(/^0(?:\.0+)?$/);
  await setScheduleField(pump, e.window_2_start, '14:00');
  await setScheduleField(pump, e.window_2_end, '18:00');
  await setScheduleField(pump, e.window_2_count, '2');
  await expect(save).toBeDisabled();
  await setScheduleField(pump, e.window_2_start, '21:00');
  await setScheduleField(pump, e.window_2_end, '22:00');
  await setScheduleField(pump, e.daily_dose, '0.9');
  await expect(save).toBeDisabled();
  await setScheduleField(pump, e.daily_dose, '10');
  await setScheduleField(pump, e.window_1_count, '24');
  await expect(save).toBeDisabled();
  await setScheduleField(pump, e.window_1_count, '3');
  await setScheduleField(pump, e.daily_dose, '5');
  const saved = await savePausedSchedule(pump, e, 'free');
  expect(saved.days).toBe('monday');
  expect(saved.daily_ml).toBe(5);
  expect(saved.points).toHaveLength(2);
  expect(saved.points[0]).toMatchObject({ start_hour: 8, start_minute: 0, duration_minutes: 720, number: 3 });
  expect(saved.points[1]).toMatchObject({ start_hour: 21, start_minute: 0, duration_minutes: 60, number: 2 });
  await pump.getByRole('button', { name: 'Remove window 2' }).click();
  await expect.poll(async () => Number((await state(e.window_2_count)).state)).toBe(0);
  await expect(field(pump, e.window_2_count)).toHaveCount(0);
  const afterRemoval = await savePausedSchedule(pump, e, 'free');
  expect(afterRemoval.points).toHaveLength(1);
  expect(afterRemoval.points[0]).toMatchObject({ start_hour: 8, start_minute: 0, duration_minutes: 720, number: 3 });
});

test('generic pump keeps estimated window timing without DYDOSE rounding', async ({ page }) => {
  const pump = await card(page, 'Test generic');
  const e = devices.generic.layout.channels[0].entities;
  await pump.getByRole('button', { name: 'Pump 1 settings' }).click();
  await selectScheduleMode(pump, e, 'Windows', 'free');
  await setScheduleField(pump, e.daily_dose, '5');
  await setScheduleField(pump, e.window_1_start, '08:00');
  await setScheduleField(pump, e.window_1_end, '20:00');
  await setScheduleField(pump, e.window_1_count, '3');
  await expect(pump.getByText('Estimated schedule')).toBeVisible();
  await expect(pump.getByText('3 × 1.667 mL ≈ 5 mL')).toBeVisible();
  await expect(pump.locator('.dose-times span')).toHaveText(['08:00', '12:00', '16:00']);
  await expect(pump.getByText(/5 mL requested/)).toHaveCount(0);
});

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
  await expect(pump.getByRole('button', { name: 'Refilled' })).toHaveCount(0);
  await pump.getByRole('button', { name: 'Pump 1 settings' }).click();
  await expect(pump.getByRole('button', { name: 'Refilled' })).toBeVisible();
  const liquid = field(pump, channel.liquid);
  await liquid.fill('');
  await liquid.blur();
  await pump.getByRole('button', { name: 'Back' }).click();
  await expect(pump.locator('article').first().getByRole('strong')).toHaveText('Pump 1');
  await expect(pump.locator('article').first().locator('small')).toHaveCount(0);
  expect((await state(channel.liquid)).state).not.toBe('Trace elements');
});

async function confirmDialog(scope, accept = true) {
  const dialog = scope.getByRole('dialog');
  await expect(dialog).toBeVisible();
  const message = await dialog.locator('p').textContent();
  await dialog.locator('.actions button').nth(accept ? 1 : 0).click();
  await expect(dialog).toBeHidden();
  return message ?? '';
}

async function confirmCo2(scope, button, accept = true) {
  await button.click();
  return confirmDialog(scope, accept);
}

test('CO₂ can pause a saved period without applying or dropping an invalid draft', async ({ page }) => {
  const co2 = await card(page, 'Test co2');
  const parts = devices.co2.layout.parts;
  const now = new Date();
  await page.clock.setFixedTime(now);
  const { time_zone: timeZone } = await request('/api/config');
  const clock = new Intl.DateTimeFormat('en-GB', { timeZone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(now);
  await service('switch', 'turn_on', { entity_id: parts.co2_schedule });
  await expect(co2.getByText(`Now: ${clock}`, { exact: true })).toBeVisible();
  await expect(co2.getByRole('img', { name: `09:00–17:00, Now: ${clock}` })).toBeVisible();
  await co2.getByRole('button', { name: 'Settings · Test co2' }).click();
  const end = co2.getByLabel('Period 1 · End');
  const save = co2.getByRole('button', { name: 'Save schedule' });
  await expect(co2.getByRole('switch', { name: /Period 1/ })).toHaveAttribute('aria-checked', 'true');
  await expect(end).toBeEnabled();
  for (const invalid of ['08:00', '09:00', '']) {
    await end.fill(invalid);
    await expect(end).toHaveAttribute('aria-invalid', 'true');
    await expect(save).toBeDisabled();
  }
  await end.fill('');
  await co2.getByRole('button', { name: 'Back' }).click();
  await expect(co2.getByText('Period 1 · 09:00–17:00')).toBeVisible();
  const period = co2.getByRole('switch', { name: /Period 1/ });
  await period.click();
  await expect(period).toHaveAttribute('aria-checked', 'false');
  await expect(period).toBeDisabled();
  expect((await state(parts.co2_end)).state).toBe('17:00:00');

  await co2.getByRole('button', { name: 'Settings · Test co2' }).click();
  await expect(end).toHaveValue('');
  await expect(period).toHaveAttribute('aria-checked', 'false');
  await end.fill('17:15');
  await expect(save).toBeEnabled();
  await save.click();
  await expect(co2.getByText('Schedule saved.')).toBeVisible();
  expect((await state(parts.co2_end)).state).toBe('17:15:00');
  expect((await state(parts.co2_schedule)).state).toBe('off');
});

test('rapid heater target edit is committed before switching to Auto', async ({ page }) => {
  const heater = await card(page, 'Test heater');
  const parts = devices.heater.layout.parts;
  await expect(heater.getByText('Water temperature')).toBeVisible();
  await heater.getByRole('button', { name: 'Manual', exact: true }).click();
  const initial = Number((await state(parts.heater_temperature)).state);
  await heater.getByRole('button', { name: 'Raise target temperature' }).click();
  await heater.getByRole('button', { name: 'Auto', exact: true }).click();
  await expect(heater.getByRole('button', { name: 'Raise target temperature' })).toHaveCount(0);
  await expect(heater.getByText(/no saved schedule on record/)).toBeVisible();
  await expect.poll(async () => Number((await state(parts.heater_temperature)).state)).toBeGreaterThan(initial);
  await expect.poll(async () => (await state(parts.heater_mode)).state.toLowerCase()).toBe('auto');
});

test('cancelling a heater schedule clear preserves Manual mode', async ({ page }) => {
  const heater = await card(page, 'Test heater');
  const parts = devices.heater.layout.parts;
  await service('select', 'select_option', { entity_id: parts.heater_mode, option: 'manual' });
  await heater.getByRole('button', { name: 'Settings · Test heater' }).click();
  await heater.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  await expect(heater.locator('header.head p.sub')).toHaveText('Edit schedule');
  const clear = heater.getByRole('button', { name: 'Clear schedule and select Auto' });
  const add = heater.getByRole('button', { name: 'Add period' });
  await expect(add).toBeEnabled();
  for (const accent of ['#FFD600', '#FFF', '#000', 'rgb(255 214 0 / 10%)']) {
    await heater.evaluate((element, value) => element.style.setProperty('--primary-color', value), accent);
    await add.hover();
    const contrast = await add.evaluate((element) => {
      const ctx = document.createElement('canvas').getContext('2d');
      const luminance = (color) => {
        ctx.clearRect(0, 0, 1, 1);
        ctx.fillStyle = color;
        ctx.fillRect(0, 0, 1, 1);
        const [r, g, b] = Array.from(ctx.getImageData(0, 0, 1, 1).data, (byte) => {
          const value = byte / 255;
          return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
        });
        return 0.2126 * r + 0.7152 * g + 0.0722 * b;
      };
      const style = getComputedStyle(element);
      const [dark, light] = [luminance(style.color), luminance(style.backgroundColor)].sort((a, b) => a - b);
      return (light + 0.05) / (dark + 0.05);
    });
    expect(contrast, `primary button contrast with ${accent}`).toBeGreaterThanOrEqual(4.5);
  }
  await heater.evaluate((element) => element.style.removeProperty('--primary-color'));
  await expect(clear).toBeHidden();
  await heater.getByText('More actions', { exact: true }).press('Enter');
  await expect(clear).toBeVisible();
  await clear.click();
  expect(await confirmDialog(heater, false)).toContain('Clear the entire stored heater schedule');
  expect((await state(parts.heater_mode)).state).toBe('manual');
});

test('heater Auto uses the last saved program, not the draft or automatic power switch', async ({ page }) => {
  const heater = await card(page, 'Test heater');
  const p = devices.heater.layout.parts;
  const settings = heater.getByRole('button', { name: 'Settings · Test heater' });
  const edit = heater.getByRole('button', { name: 'Edit schedule', exact: true });
  const back = heater.getByRole('button', { name: 'Back', exact: true });
  const auto = heater.getByRole('button', { name: 'Auto', exact: true });
  const manual = heater.getByRole('button', { name: 'Manual', exact: true });
  const unit = (await state(p.heater_scene_1_temperature)).attributes.unit_of_measurement;
  const high = unit === '°F' ? '86' : '30';
  const low = unit === '°F' ? '68' : '20';
  const saved = heater.getByText(`22:00–08:00 · ${high} ${unit}`, { exact: true });
  const dirty = heater.getByText(/Selecting Auto does not apply the draft/);

  await manual.click();
  await expect(edit).toHaveCount(0);
  await settings.click();
  await edit.click();
  // Cover a full day so the simulated heating state is independent of test time.
  for (const [n, start, end] of [[1, '22:00', '08:00'], [2, '08:00', '22:00']]) {
    await heater.getByRole('button', { name: 'Add period' }).click();
    await setScheduleField(heater, p[`heater_scene_${n}_start`], start);
    await setScheduleField(heater, p[`heater_scene_${n}_end`], end);
    await setScheduleField(heater, p[`heater_scene_${n}_temperature`], high);
  }
  await expect(dirty).toBeVisible();
  const save = heater.getByRole('button', { name: 'Save and enable Auto' });
  await setScheduleField(heater, p.heater_scene_2_end, '23:00');
  await save.click();
  await expect(heater.getByRole('alert')).toHaveText(/Schedule update not confirmed.*before saving again/);
  expect((await state(p.heater_mode)).state).toBe('manual');
  expect((await state(p.heater_scene_2_end)).state.slice(0, 5)).toBe('23:00');
  await setScheduleField(heater, p.heater_scene_2_end, '22:00');
  await save.click();
  await expect(saved).toBeVisible();
  await expect(dirty).toHaveCount(0);
  await setScheduleField(heater, p.heater_scene_1_temperature, low);
  await setScheduleField(heater, p.heater_scene_2_temperature, low);
  await expect(dirty).toBeVisible();
  await back.click();
  const power = heater.getByRole('switch', { name: /Automatic power increase/ });
  await power.click();
  await expect(power).toHaveAttribute('aria-checked', 'true');
  await back.click();
  await expect(auto).toHaveAttribute('aria-pressed', 'true');
  await expect(saved).toBeVisible();
  await expect(dirty).toBeVisible();
  await expect(edit).toBeVisible();
  await expect(heater.getByText(/Heating · 30 W/)).toBeVisible();

  await manual.click();
  await expect(heater.getByRole('button', { name: 'Raise target temperature' })).toBeVisible();
  await expect(saved).toHaveCount(0);
  await expect(edit).toBeVisible();
  await auto.click();
  await expect(saved).toBeVisible();
  await expect(dirty).toBeVisible();
  await expect.poll(async () => (await state(p.heater_measured_power_watts)).state).toBe('30');

  await edit.click();
  await heater.getByRole('button', { name: 'Remove period 1' }).click();
  await expect.poll(async () => (await state(p.heater_scene_1_end)).state.slice(0, 5)).toBe('22:00');
  await heater.getByRole('button', { name: 'Remove period 1' }).click();
  await expect.poll(async () => (await state(p.heater_scene_2_end)).state.slice(0, 5)).toBe('08:00');
  await heater.getByText('More actions', { exact: true }).click();
  await heater.getByRole('button', { name: 'Clear schedule and select Auto' }).click();
  await confirmDialog(heater, true);
  await expect(heater.getByText(/last cleared the schedule/)).toBeVisible();
  await back.click();
  await expect(auto).toHaveAttribute('aria-pressed', 'true');
  await expect(heater.getByText('Not heating')).toBeVisible();
  await expect(dirty).toHaveCount(0);
});

test('confirmation doses the displayed amount even if another client changes the volume', async ({ page }) => {
  const pump = await card(page, 'Test pump');
  const channel = devices.pump.layout.channels[0].entities;
  await service('number', 'set_value', { entity_id: channel.dose_volume, value: 2.5 });
  await expect(pump.getByRole('button', { name: /Dose now · 2.5 mL/ })).toBeVisible();
  const before = await state(channel.dosed_today);
  expect(before.attributes.unit_of_measurement).toBe('fl. oz.');
  await pump.getByRole('button', { name: /Dose now · 2.5 mL/ }).click();
  const dialog = pump.getByRole('dialog', { name: 'Dose now · 2.5 mL' });
  await expect(dialog).toBeVisible();
  await expect(dialog).toHaveAccessibleDescription(/2\.5 mL/);
  await service('number', 'set_value', { entity_id: channel.dose_volume, value: 8 });
  await dialog.locator('.actions button').nth(1).click();
  await expect(dialog).toBeHidden();
  const mlPerFluidOunce = 29.5735295625;
  await expect.poll(async () => (Number((await state(channel.dosed_today)).state) - Number(before.state)) * mlPerFluidOunce)
    .toBeCloseTo(2.5, 1);
  await expect(pump.getByText('0.0845 fl. oz. dosed today')).toBeVisible();
});

test('a lost dose acknowledgement tells the operator to check the pump without resending', async ({ page }) => {
  // Forward real HA traffic, but lose the first dose acknowledgment after HA executes it.
  let dropped = false;
  await page.routeWebSocket('**/api/websocket', (client) => {
    const server = client.connectToServer();
    let doseId;
    client.onMessage((data) => {
      const msg = JSON.parse(data.toString());
      if (msg.type === 'call_service' && msg.domain === 'chihiros' && msg.service === 'dose_ml') doseId = msg.id;
      server.send(data);
    });
    server.onMessage((data) => {
      const msg = JSON.parse(data.toString());
      if (!dropped && doseId !== undefined && msg.id === doseId && msg.type === 'result' && msg.success) {
        dropped = true;
        void client.close({ code: 1011, reason: 'Connection lost' });
        return;
      }
      client.send(data);
    });
  });
  const channel = devices.generic.layout.channels[0].entities;
  await service('number', 'set_value', { entity_id: channel.dose_volume, value: 2.5 });
  const before = Number((await state(channel.dosed_today)).state);
  await page.reload();
  await expect(page.locator('chihiros-card h2')).toHaveCount(Object.keys(devices).length);
  const pump = await card(page, 'Test generic');
  await pump.getByRole('button', { name: /Dose now · 2.5 mL · Test generic · Pump 1/ }).click();
  await confirmDialog(pump, true);
  await expect(pump.getByRole('alert')).toHaveText('Dose not confirmed. Check the pump before dosing again.');
  await expect(pump.getByRole('button', { name: /retry/i })).toHaveCount(0);
  await expect.poll(async () => (Number((await state(channel.dosed_today)).state) - before) * 29.5735295625).toBeCloseTo(2.5, 1);
});

test('stirrer reports both channel commands rather than motor motion', async ({ page }) => {
  const stirrer = await card(page, 'Test stirrer');
  const first = stirrer.getByRole('switch', { name: /Channel 1/ });
  await expect(stirrer.getByText('Last commands: 0 on · 2 off')).toBeVisible();
  await first.click();
  await expect(stirrer.getByText('Last commands: 1 on · 1 off')).toBeVisible();
  await expect(stirrer.getByText('Last command: On', { exact: true })).toBeVisible();
  await expect(stirrer.getByText('Last command: Off', { exact: true })).toBeVisible();
  await first.click();
  await expect(first).toHaveAttribute('aria-checked', 'false');
});

test('stirrer keeps its layout across an entry reload', async ({ page }) => {
  const stirrer = await card(page, 'Test stirrer');
  await stirrer.getByRole('button', { name: 'Settings · Test stirrer' }).click();
  const picker = stirrer.getByRole('combobox', { name: 'Master pump' });
  await expect(picker.locator('option[value="FA:CE:C0:00:00:04"]')).toHaveCount(1);
  await stirrer.evaluate((element) => {
    const observer = new MutationObserver(() => {
      if (element.textContent.includes('This device is not a Chihiros device')) element.dataset.discoveryFailed = 'true';
    });
    observer.observe(element, { childList: true, subtree: true, characterData: true });
  });
  await request(`/api/config/config_entries/entry/${devices.stirrer.entry}/reload`, {});
  await expect(picker.locator('option[value="FA:CE:C0:00:00:04"]')).toHaveCount(1);
  await expect(stirrer).not.toHaveAttribute('data-discovery-failed', 'true');
});

test('linking a pump replaces standalone stirrer controls without a page reload', async ({ page }) => {
  // HA coalesces registry updates for 30 seconds before reloading the entry.
  test.setTimeout(60_000);
  const stirrer = await card(page, 'Test stirrer');
  const device_id = devices.stirrer.id;
  expect((await ws({ type: 'chihiros/device_entities', device_id })).linked).toBe(false);
  const settings = stirrer.getByRole('button', { name: 'Settings · Test stirrer' });
  const back = stirrer.getByRole('button', { name: 'Back', exact: true });
  const timeline = stirrer.getByRole('img', { name: /08:15 · 12 min/ });
  await service('chihiros', 'set_stir_schedule', {
    device_id, channel: 1, active: true, points: [{ start: '08:15', minutes: 12 }],
  });
  await expect(timeline).toBeVisible();
  await settings.click();
  const start = stirrer.getByLabel('Start time');
  await expect(start).toHaveValue('08:15');
  const preRun = devices.stirrer.layout.channels[0].entities.pre_run;
  await expect(field(stirrer, preRun)).toHaveCount(0);
  await stirrer.getByRole('combobox', { name: 'Master pump' }).selectOption('FA:CE:C0:00:00:04');
  await stirrer.getByRole('button', { name: 'Link pump', exact: true }).click();
  try {
    await expect(stirrer.getByText(/Edit the schedule on the linked pump\./)).toBeVisible();
    await expect.poll(async () => (await ws({ type: 'chihiros/device_entities', device_id })).linked).toBe(true);
    await expect(start).toHaveCount(0);
    await service('chihiros', 'set_dosing_schedule', {
      device_id: devices.pump.id, channel: 2, mode: 'timer', daily_ml: 1, active: false,
      points: [{ start: '10:15', ml: 1 }],
    });
    await stirrer.getByRole('button', { name: 'Sync now', exact: true }).click();
    await expect(stirrer.getByText('Stirrer channels synced from linked pump.')).toBeVisible();
    await expect(field(stirrer, preRun)).toBeEnabled({ timeout: 45_000 });
    await field(stirrer, preRun).fill('45');
    await field(stirrer, preRun).blur();
    await expect.poll(async () => Number((await state(preRun)).state)).toBe(45);
    await back.click();
    await expect(stirrer.getByText(/Linked pump:/)).toBeVisible();
    await expect(timeline).toHaveCount(0);
    await settings.click();
    await stirrer.getByRole('button', { name: 'Unlink pump', exact: true }).click();
    await confirmDialog(stirrer, true);
    await expect(start).toHaveValue('08:15');
    await back.click();
    await expect(timeline).toBeVisible();
  } finally {
    await service('chihiros', 'set_stirrer_master', { device_id });
  }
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

async function lightField(lamp, name, value, period = 1) {
  const input = lamp.getByLabel(`Period ${period} · ${name}`, { exact: true });
  await input.fill(String(value));
  await input.blur();
}

test('keyboard Settings focus returns to the selected pump channel', async ({ page }) => {
  const pump = await card(page, 'Test pump');
  const settings = pump.getByRole('button', { name: 'Pump 2 settings' });
  const back = pump.getByRole('button', { name: 'Back', exact: true });
  await settings.press('Enter');
  await expect(back).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(settings).toBeFocused();
});

test('light editor rejects overnight drafts and keeps keyboard focus in the card', async ({ page }) => {
  const fan = await card(page, 'Test fan');
  const parts = devices.fan.layout.parts;
  const manual = fan.getByRole('button', { name: 'Manual', exact: true });
  const schedule = fan.getByRole('button', { name: 'Schedule', exact: true });
  await expect(fan.getByText('Mode unknown. Select Manual or Schedule to take control.')).toBeVisible();
  await expect(manual).toHaveAttribute('aria-pressed', 'false');
  await expect(schedule).toHaveAttribute('aria-pressed', 'false');
  await manual.click();
  await expect(manual).toHaveAttribute('aria-pressed', 'true');
  const edit = fan.getByRole('button', { name: 'Edit schedule', exact: true });
  const settings = fan.getByRole('button', { name: 'Settings · Test fan' });
  const back = fan.getByRole('button', { name: 'Back', exact: true });
  await expect(edit).toHaveCount(0);
  await settings.click();
  await edit.press('Enter');
  await expect(back).toBeFocused();
  await back.press('Enter');
  await expect(edit).toBeFocused();
  await back.press('Enter');
  await expect(settings).toBeFocused();
  await expect(edit).toHaveCount(0);
  await settings.click();
  await edit.press('Enter');
  await expect(back).toBeFocused();
  const replace = fan.getByRole('button', { name: 'Save and enable schedule' });
  await lightField(fan, 'Start', '10:00');
  await lightField(fan, 'End', '08:00');
  await expect(replace).toBeDisabled();
  await expect(fan.getByRole('button', { name: 'Use saved schedule' })).toHaveCount(0);
  await lightField(fan, 'End', '10:00');
  await expect(replace).toBeDisabled();
  await lightField(fan, 'End', '00:00');
  await expect(replace).toBeEnabled();
  await back.press('Enter');
  await expect(edit).toBeVisible();
  await expect(edit).toBeFocused();
  await back.press('Enter');
  await expect(settings).toBeFocused();
  await expect(edit).toBeVisible();
  expect((await state(parts.auto_mode)).state).toBe('off');
});

test('temporary light distinguishes manual settings from current output', async ({ page }) => {
  const lamp = await card(page, 'Test fan');
  const parts = devices.fan.layout.parts;
  await service('light', 'turn_off', { entity_id: parts.rgbw });
  await lamp.getByRole('button', { name: /Temporary light · 15 min/ }).click();
  await expect(lamp.getByText(/min remaining/)).toBeVisible();
  await expect(lamp.getByText(/Restores the previous manual levels/)).toBeVisible();
  await expect(lamp.getByText(/min remaining · 50%/)).toBeVisible();
  await expect(lamp.getByRole('slider')).toHaveCount(0);
  await expect(lamp.getByRole('switch', { name: 'Test fan · Lamp', exact: true })).toHaveCount(0);
  await expect(lamp.getByRole('button', { name: 'Edit schedule', exact: true })).toHaveCount(0);
  await expect(lamp.getByText(/unsaved draft changes/)).toHaveCount(0);
  await lamp.getByRole('button', { name: 'End temporary light' }).click();
  await expect.poll(async () => (await state(parts.light_temporary_light)).state).toBe('off');
  expect((await state(parts.rgbw)).state).toBe('off');
});

test('light schedule separates weekday RGBW levels, active schedule and later draft changes', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const lamp = await card(page, 'Test fan');
  const p = devices.fan.layout.parts;
  const settings = lamp.getByRole('button', { name: 'Settings · Test fan' });
  const edit = lamp.getByRole('button', { name: 'Edit schedule', exact: true });
  const back = lamp.getByRole('button', { name: 'Back', exact: true });
  const schedule = lamp.getByRole('button', { name: 'Schedule', exact: true });
  const manual = lamp.getByRole('button', { name: 'Manual', exact: true });
  const acclim = lamp.getByRole('switch', { name: /Acclimatization/ });
  const save = lamp.getByRole('button', { name: 'Save and enable schedule' });
  await schedule.click();
  await expect(lamp.getByText(/no schedule on record/)).toBeVisible();
  await settings.click();
  await expect(acclim).toBeDisabled();
  await expect(save).toHaveCount(0);
  await back.click();
  await edit.click();
  await lightField(lamp, 'Start', '08:00');
  await lightField(lamp, 'End', '10:00');
  await lightField(lamp, 'Ramp (min)', 61);
  await expect(lamp.getByText(/at most 60 min/)).toBeVisible();
  await expect(save).toBeDisabled();
  await lightField(lamp, 'Ramp (min)', 30);
  await expect(lamp.getByText('Sunrise 08:00–08:30 · Sunset 09:30–10:00')).toBeVisible();
  await lightField(lamp, 'Red (%)', 101);
  await expect(save).toBeDisabled();
  for (const [name, level] of Object.entries({ Red: 75, Green: 40, Blue: 62, White: 30 })) {
    await lightField(lamp, `${name} (%)`, level);
  }
  await lamp.getByRole('button', { name: 'Add period' }).click();
  await expect(save).toBeDisabled();
  const saturday = lamp.getByRole('button', { name: 'Period 2 · Saturday' });
  await expect(saturday).toHaveAccessibleDescription('Assigned to Period 1');
  await saturday.click();
  await expect(lamp.getByRole('status').filter({ hasText: 'Saturday moved from Period 1 to Period 2.' })).toBeVisible();
  await lamp.getByRole('button', { name: 'Period 2 · Sunday' }).click();
  await expect(lamp.getByRole('button', { name: 'Period 1 · Sunday' })).toHaveAttribute('aria-pressed', 'false');
  await lightField(lamp, 'End', '19:30', 2);
  await lightField(lamp, 'Blue (%)', 90, 2);
  await expect(save).toBeEnabled();
  await save.click();
  const savedLevels = lamp.getByText('Red 75% · Green 40% · Blue 90% · White 30%', { exact: true });
  await expect(savedLevels).toBeVisible();
  const saved = (await state(p.light_schedule_apply)).attributes.saved_periods;
  expect(saved[0].brightness).toEqual({ red: 75, green: 40, blue: 62, white: 30 });
  expect(saved[1].weekdays).toEqual(['saturday', 'sunday']);
  expect(saved[1].brightness.blue).toBe(90);
  await lightField(lamp, 'Blue (%)', 10, 2);
  await expect(lamp.getByText(/unsaved draft changes/)).toBeVisible();
  await expect(savedLevels).toBeVisible();
  await back.click();
  await settings.click();
  await expect(acclim).toBeEnabled();
  await acclim.click();
  await expect(lamp.getByText(/50% of scheduled levels/)).toBeVisible();
  await acclim.click();
  await expect(acclim).toHaveAttribute('aria-checked', 'false');
  await expect(lamp.getByText(/Changes here apply immediately/)).toBeVisible();
  const protection = lamp.getByRole('switch', { name: /Temperature protection/i });
  const protectionBefore = (await state(p.temp_protect)).state;
  await protection.click();
  await expect.poll(async () => (await state(p.temp_protect)).state).toBe(protectionBefore === 'on' ? 'off' : 'on');
  expect((await state(p.light_schedule_apply)).attributes.saved_periods).toEqual(saved);
  await back.click();
  await expect(lamp.getByText('Red 75% · Green 40% · Blue 90% · White 30%', { exact: true })).toBeVisible();
  await expect(lamp.getByRole('slider')).toHaveCount(0);
  await manual.click();
  await expect(lamp.getByRole('slider')).toHaveCount(4);
  await schedule.click();
  await expect(lamp.getByText('Red 75% · Green 40% · Blue 90% · White 30%', { exact: true })).toBeVisible();
  await lamp.getByRole('button', { name: /Temporary light · 15 min · 50%/ }).click();
  await expect(lamp.getByText(/Resumes the schedule/)).toBeVisible();
  await lamp.getByRole('button', { name: 'End temporary light' }).click();
  await expect(schedule).toHaveAttribute('aria-pressed', 'true');
  await edit.click();
  await expect(lamp.getByLabel('Period 2 · Blue (%)')).toHaveValue('10');
  await lamp.getByRole('button', { name: 'Remove period 2' }).click();
  await expect(lamp.getByLabel('Period 2 · Blue (%)')).toHaveCount(0);
  await expect.poll(async () => (await state(p.light_schedule_apply)).attributes.draft_periods.length).toBe(1);
  expect((await state(p.light_schedule_apply)).attributes.saved_periods).toEqual(saved);
  await lamp.getByRole('button', { name: 'Use saved schedule' }).click();
  await confirmDialog(lamp, true);
  await expect(lamp.getByLabel('Period 2 · Blue (%)')).toHaveValue('90');
  await expect(lamp.getByText(/unsaved draft changes/)).toHaveCount(0);
  expect((await state(p.light_schedule_apply)).attributes.draft_periods).toEqual(saved);
});

test('lamp schedule tabs separate modes and share the curve draft with native controls', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 840 });
  const lamp = await card(page, 'Test fan');
  const p = devices.fan.layout.parts;
  const scene = { device_id: devices.fan.id, periods: [{ start: '08:00', end: '17:00', brightness: 70 }] };
  await service('chihiros', 'set_schedule', scene);
  await service('chihiros', 'update_light_draft', scene);
  const last = await state(p.last_schedule_sent);
  const mode = lamp.getByRole('group', { name: 'Mode', exact: true });
  await expect(mode.getByRole('button')).toHaveText(['Manual', 'Schedule']);
  const edit = lamp.getByRole('button', { name: 'Edit schedule', exact: true });
  const periods = lamp.getByRole('tab', { name: 'Lighting periods', exact: true });
  const curveTab = lamp.getByRole('tab', { name: 'Custom curve', exact: true });
  const back = lamp.getByRole('button', { name: 'Back', exact: true });
  await edit.press('Enter');
  await expect(periods).toHaveAttribute('aria-selected', 'true');
  await back.press('Enter');
  await expect(edit).toBeFocused();
  await edit.press('Enter');
  await periods.press('ArrowRight');
  await expect(curveTab).toBeFocused();
  await expect(curveTab).toHaveAttribute('aria-selected', 'true');
  const chart = lamp.getByRole('img', { name: /^Draft curve: time and brightness/ });
  const time = lamp.getByRole('textbox', { name: 'Time', exact: true });
  const red = lamp.getByRole('slider', { name: 'Red', exact: true });
  const save = lamp.getByRole('button', { name: 'Save and enable curve' });
  const add = lamp.getByRole('button', { name: 'Add point', exact: true });
  const remove = lamp.getByRole('button', { name: 'Remove point', exact: true });
  await expect(chart).toBeVisible();
  const curve = lamp.locator('section').filter({ has: page.getByRole('img', { name: /^Draft curve: time and brightness/ }) });
  await expect(curve.getByRole('slider')).toHaveCount(4);
  await expect(save).toBeDisabled();

  await chart.scrollIntoViewIfNeeded();
  const plot = await chart.boundingBox();
  await page.mouse.move(plot.x + plot.width * 0.4, plot.y + plot.height / 2);
  await page.mouse.down();
  await page.mouse.move(plot.x + plot.width * (185 / 350), plot.y + plot.height / 2, { steps: 6 });
  await page.mouse.up();
  await expect(time).toHaveValue(/^1[12]:/);
  await time.fill('09:00');
  await time.blur();
  await expect(time).toHaveValue('09:00');
  await red.press('End');
  await expect.poll(async () => (await state(p.light_curve_channel)).attributes.draft_curve).toEqual({ 0: [[540, 100]] });
  await service('select', 'select_option', { entity_id: p.light_curve_channel, option: 'red' });
  await service('number', 'set_value', { entity_id: p.light_curve_level, value: 35 });
  await expect(red).toHaveValue('35');

  await time.fill('25:30');
  await time.blur();
  await add.click();
  await expect(chart.getByText('48:00', { exact: true })).toBeVisible();
  await expect.poll(async () => (await state(p.light_curve_apply)).attributes.draft_point_count).toBe(5);
  await remove.click();
  await expect.poll(async () => (await state(p.light_curve_apply)).attributes.draft_point_count).toBe(1);
  expect((await state(p.last_schedule_sent)).state).toBe(last.state);

  await save.click();
  await confirmDialog(lamp, false);
  expect((await state(p.last_schedule_sent)).state).toBe(last.state);
  await save.click();
  await confirmDialog(lamp, true);
  await expect(lamp.getByText('Home Assistant last sent a custom curve. 1 point.')).toBeVisible();
  expect((await state(p.last_schedule_sent)).attributes.curve).toEqual({ 0: [[540, 35]] });
  await time.fill('09:00');
  await time.blur();
  await remove.click();
  await expect(save).toBeDisabled();
  const restore = lamp.getByRole('button', { name: 'Use last sent curve' });
  await restore.click();
  await confirmDialog(lamp, true);
  await expect(red).toHaveValue('35');
  await expect(restore).toHaveCount(0);
  await back.click();
  const dirty = lamp.getByText(/unsaved draft changes/);
  await expect(dirty).toHaveCount(0);
  await service('chihiros', 'update_light_draft', {
    ...scene, periods: [{ ...scene.periods[0], end: '18:00' }],
  });
  await expect(dirty).toBeVisible();
  await service('chihiros', 'update_light_draft', scene);
  await expect(dirty).toHaveCount(0);
  await edit.click();
  await expect(curveTab).toHaveAttribute('aria-selected', 'true');
  await curveTab.press('Home');
  await expect(periods).toBeFocused();
  await lamp.getByRole('button', { name: 'Save and enable schedule' }).click();
  await confirmDialog(lamp, true);
  await expect(lamp.locator('.light-plan')).toBeVisible();
  expect((await state(p.light_curve_apply)).attributes.draft_point_count).toBe(1);
  await page.goto(`${origin}/config/devices/device/${devices.fan.id}`);
  await expect(page.getByText('Curve draft channel', { exact: true })).toBeVisible();
  await expect(page.getByText('Replace and enable light curve', { exact: true })).toBeVisible();
});

test('lamp keeps the dirty notice when a revert never reaches Home Assistant', async ({ page }) => {
  const device_id = devices.fan.id;
  const scene = { device_id, periods: [{ start: '08:00', end: '17:00', brightness: 70 }] };
  const draft = { device_id, periods: [{ ...scene.periods[0], end: '18:00' }] };
  await service('chihiros', 'set_schedule', scene);
  await service('chihiros', 'update_light_draft', draft);
  let disconnect;
  let intercepted = false;
  let connections = 0;
  await page.routeWebSocket('**/api/websocket', (client) => {
    connections += 1;
    const server = client.connectToServer();
    client.onMessage((data) => {
      const msg = JSON.parse(data.toString());
      if (!intercepted && msg.type === 'call_service' && msg.domain === 'chihiros' &&
          msg.service === 'update_light_draft') {
        intercepted = true;
        disconnect = () => client.close({ code: 1011, reason: 'Connection lost' });
        return;
      }
      server.send(data);
    });
  });
  await page.reload();
  await expect(page.locator('chihiros-card h2')).toHaveCount(Object.keys(devices).length);
  const lamp = await card(page, 'Test fan');
  const dirty = lamp.getByText(/unsaved draft changes/);
  const edit = lamp.getByRole('button', { name: 'Edit schedule', exact: true });
  await edit.click();
  await lamp.getByRole('button', { name: 'Use saved schedule' }).click();
  await confirmDialog(lamp, true);
  await expect.poll(() => intercepted).toBe(true);
  await lamp.getByRole('button', { name: 'Back', exact: true }).click();
  await expect(dirty).toBeVisible();

  await disconnect();
  await expect.poll(() => connections).toBeGreaterThan(1);
  await expect(dirty).toBeVisible();
  expect((await state(devices.fan.layout.parts.light_schedule_apply)).attributes.draft_periods[0].end).toBe('18:00');
  await edit.click();
  await expect(lamp.getByRole('button', { name: 'Back', exact: true })).toBeVisible();
  await expect(dirty).toBeVisible();
  await lamp.getByRole('button', { name: 'Use saved schedule' }).click();
  await confirmDialog(lamp, true);
  await expect(dirty).toHaveCount(0);
});

test('lamp keeps a queued revert marked unsaved before Home Assistant sees the edit', async ({ page }) => {
  const scene = { device_id: devices.fan.id, periods: [{ start: '08:00', end: '17:00', brightness: 70 }] };
  await service('chihiros', 'set_schedule', scene);
  await service('chihiros', 'update_light_draft', scene);
  let forwardEdit;
  await page.routeWebSocket('**/api/websocket', (client) => {
    const server = client.connectToServer();
    client.onMessage((data) => {
      const msg = JSON.parse(data.toString());
      if (!forwardEdit && msg.type === 'call_service' && msg.domain === 'chihiros' &&
          msg.service === 'update_light_draft') {
        forwardEdit = () => server.send(data);
        return;
      }
      server.send(data);
    });
  });
  await page.reload();
  await expect(page.locator('chihiros-card h2')).toHaveCount(Object.keys(devices).length);
  const lamp = await card(page, 'Test fan');
  const dirty = lamp.getByText(/unsaved draft changes/);
  await lamp.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  await lightField(lamp, 'End', '18:00');
  await expect.poll(() => !!forwardEdit).toBe(true);
  await lamp.getByRole('button', { name: 'Use saved schedule' }).click();
  await confirmDialog(lamp, true);
  await lamp.getByRole('button', { name: 'Back', exact: true }).click();
  expect((await state(devices.fan.layout.parts.light_schedule_apply)).attributes.schedule_dirty).toBe(false);
  await expect(dirty).toBeVisible();
  forwardEdit();
  await expect(dirty).toHaveCount(0);
});

test('dual-mode lamp flags the dirty tab and offers Discard draft when no saved scene exists', async ({ page }) => {
  const device_id = devices.wrgb.id;
  const p = devices.wrgb.layout.parts;
  await service('chihiros', 'set_auto_curve', { device_id, curve: { 0: [[540, 50]] } });
  await service('chihiros', 'update_light_curve_draft', { device_id, curve: { 0: [[540, 50]] } });
  await service('chihiros', 'update_light_draft', {
    device_id,
    periods: [{ start: '00:00', end: '22:00', ramp_up_minutes: 0, weekdays: ['everyday'], brightness: 100 }],
  });
  const lamp = await card(page, 'Test wrgb');
  await expect(lamp.getByText(/Lighting periods.*unsaved draft changes/)).toBeVisible();
  await lamp.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  const periodsTab = lamp.getByRole('tab', { name: 'Lighting periods', exact: true });
  const curveTab = lamp.getByRole('tab', { name: 'Custom curve', exact: true });
  await expect(periodsTab).toHaveAttribute('data-dirty', 'true');
  await expect(curveTab).not.toHaveAttribute('data-dirty');
  await expect(curveTab).toHaveAttribute('aria-selected', 'true');
  await periodsTab.click();
  await expect(lamp.getByRole('button', { name: 'Use saved schedule' })).toHaveCount(0);
  await lamp.getByRole('button', { name: 'Discard draft' }).click();
  await confirmDialog(lamp, true);
  await expect(periodsTab).not.toHaveAttribute('data-dirty');
  await lamp.getByRole('button', { name: 'Back', exact: true }).click();
  await expect(lamp.getByText(/unsaved draft changes/)).toHaveCount(0);
  expect((await state(p.light_curve_apply)).attributes.saved_curve).toEqual({ 0: [[540, 50]] });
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

test('CO₂ confirms a complete draft, validates gaps and preserves concurrent edits', async ({ page }) => {
  const co2 = await card(page, 'Test co2');
  const p = devices.co2.layout.parts;
  await service('switch', 'turn_on', { entity_id: p.co2_schedule });
  const settings = co2.getByRole('button', { name: 'Settings · Test co2' });
  const save = co2.getByRole('button', { name: 'Save schedule' });
  const add = co2.getByRole('button', { name: 'Add period' });
  const back = co2.getByRole('button', { name: 'Back' });
  const first = co2.getByRole('switch', { name: /Period 1/ });
  await settings.click();
  await co2.getByLabel('Period 1 · Start').fill('08:00');
  await co2.getByLabel('Period 1 · End').fill('12:00');
  await add.click();
  await expect(save).toBeDisabled();
  const second = co2.getByRole('switch', { name: /New period 2/ });
  await expect(second).toHaveAttribute('aria-checked', 'false');
  await co2.getByLabel('New period 2 · End').fill('20:00');
  const start = co2.getByLabel('New period 2 · Start');
  await start.fill('11:00');
  await expect(save).toBeEnabled();
  await second.click();
  for (const value of ['11:00', '12:00']) {
    await start.fill(value);
    await expect(co2.getByText(/Conflicts with Period 1/)).toBeVisible();
    await expect(save).toBeDisabled();
  }
  await start.fill('12:01');
  await expect(save).toBeEnabled();
  await start.fill('15:00');
  await expect(co2.getByText(/Scheduled daily: 9 h · 2 of 2 enabled/)).toBeVisible();
  await save.click();
  await expect(co2.getByText('Schedule saved.')).toBeVisible();
  await back.click();
  await expect(co2.getByText(/Next start:/)).toBeVisible();
  await expect(co2.getByText(/does not report valve position/)).toBeVisible();
  await expect(co2.getByRole('img', { name: /08:00–12:00, 15:00–20:00/ })).toBeVisible();
  await first.click();
  await expect(co2.getByText(/Scheduled daily: 5 h · 1 of 2 enabled/)).toBeVisible();
  await settings.click();
  await co2.getByLabel('Period 1 · Start').fill('07:30');
  await service('time', 'set_value', { entity_id: p.co2_start, time: '07:45:00' });
  await expect(co2.getByText(/changed elsewhere/)).toBeVisible();
  await expect(save).toBeDisabled();
  await back.click();
  const savedSecond = co2.getByRole('switch', { name: /Period \d+ · Enabled/ }).nth(1);
  await savedSecond.click();
  await expect(savedSecond).toHaveAttribute('aria-checked', 'false');
  await settings.click();
  await expect(co2.getByText(/changed elsewhere/)).toBeVisible();
  await expect(co2.getByLabel('Period 1 · Start')).toHaveValue('07:30');
  await expect(save).toBeDisabled();
  await co2.getByRole('button', { name: 'Discard changes' }).click();
  await expect(co2.getByLabel('Period 1 · Start')).toHaveValue('07:45');
  await co2.getByLabel('Period 1 · Start').fill('07:15');
  await save.click();
  await expect(co2.getByText('Schedule saved.')).toBeVisible();
  expect((await state(p.co2_start)).state).toBe('07:15:00');
  for (let i = 0; i < 3; i++) await add.click();
  await expect(add).toHaveCount(0);
  await expect(co2.getByText(/Maximum five periods/)).toBeVisible();
  await co2.getByRole('button', { name: 'Discard changes' }).click();
  await co2.getByRole('button', { name: /^Remove Period / }).last().click();
  await co2.getByRole('button', { name: 'Remove Period 1' }).click();
  await expect(co2.getByText(/remove all periods/)).toBeVisible();
  expect(await confirmCo2(co2, save)).toContain('Clear all scheduled CO₂ delivery');
  await expect(co2.getByText('Schedule saved.')).toBeVisible();
  await back.click();
  await expect(co2.getByText('No periods configured')).toBeVisible();
  await add.press('Enter');
  await expect(back).toBeFocused();
  await page.keyboard.press('Enter');
  const draft = co2.getByRole('button', { name: 'Schedule draft', exact: true });
  await expect(draft).toBeFocused();
  await draft.press('Enter');
  await co2.getByLabel('New period 1 · Start').fill('00:00');
  await co2.getByLabel('New period 1 · End').fill('00:15');
  await co2.getByRole('switch', { name: /New period 1/ }).click();
  await save.click();
  await expect(co2.getByText('Schedule saved.')).toBeVisible();
  await back.click();
  await expect(co2.getByText('Next start: tomorrow at 00:00')).toBeVisible();
  await expect(co2.getByText(/Scheduled daily: 15 min/)).toBeVisible();
});

test('standalone cooling fan opens Timed setup, saves weekdays, and confirms clearing', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 840 });
  const fan = await card(page, 'Test coolingFan');
  const p = devices.coolingFan.layout.parts;
  const calState = await state(p.fan_calibrate_temp);
  const refTemp = calState.attributes.unit_of_measurement === '°F' ? '79' : '26.2';
  await fan.getByRole('button', { name: 'Settings · Test coolingFan' }).click();
  await field(fan, p.fan_calibrate_temp).fill(refTemp);
  await field(fan, p.fan_calibrate_temp).blur();
  await expect(fan.getByRole('dialog')).toContainText('cooling fan sensor');
  await confirmDialog(fan, false);
  const back = fan.getByRole('button', { name: 'Back', exact: true });
  await back.click();
  const timed = fan.getByRole('button', { name: 'Timed', exact: true });
  await timed.press('Enter');
  await expect(back).toBeFocused();
  await back.press('Enter');
  await expect(timed).toBeFocused();
  await timed.press('Enter');
  for (const day of ['Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']) {
    await fan.getByRole('button', { name: day, exact: true }).click();
  }
  await fan.getByRole('button', { name: 'Save and enable Timed' }).click();
  await expect(fan.getByText('Fan schedule saved.')).toBeVisible();
  expect((await state(p.fan)).attributes.saved_fan_schedule?.[0]?.weekdays).toBe(64);
  await back.click();
  await expect(timed).toHaveAttribute('aria-pressed', 'true');
  const edit = fan.getByRole('button', { name: 'Edit schedule', exact: true });
  await expect(edit).toBeVisible();
  const auto = fan.getByRole('button', { name: 'Auto', exact: true });
  await auto.click();
  await expect(auto).toHaveAttribute('aria-pressed', 'true');
  await expect(edit).toHaveCount(0);
  await timed.click();
  await expect(timed).toHaveAttribute('aria-pressed', 'true');
  await edit.click();

  const clear = fan.getByRole('button', { name: 'Clear schedule', exact: true });
  await clear.click();
  await expect(fan.getByRole('dialog', { name: 'Clear schedule' })).toHaveAccessibleDescription(/switch to Manual/);
  await confirmDialog(fan, false);
  expect((await state(p.fan)).attributes.preset_mode).toBe('Timed');
  await clear.click();
  await confirmDialog(fan, true);
  await expect.poll(async () => (await state(p.fan)).attributes.saved_fan_schedule?.length).toBe(0);
  await expect(fan.getByRole('button', { name: 'Tuesday', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await back.click();
  await expect(fan.getByRole('button', { name: 'Manual', exact: true })).toHaveAttribute('aria-pressed', 'true');
});

test('standalone cooling fan displays water, ambient temperature, and humidity telemetry', async ({ page }) => {
  const fan = await card(page, 'Test coolingFan');
  const p = devices.coolingFan.layout.parts;
  const metrics = fan.locator('.big > div');
  await expect(metrics).toHaveCount(3);
  for (const [label, entityId, celsius] of [
    ['Water temperature', p.fan_temperature_celsius, 26.5],
    ['Ambient temperature', p.fan_ambient_temperature_celsius, 24.0],
    ['Humidity', p.fan_humidity_percent, 55.0],
  ]) {
    await expect.poll(async () => (await state(entityId)).state).not.toBe('unknown');
    const entity = await state(entityId);
    const unit = entity.attributes.unit_of_measurement;
    const expected = unit === '°F' ? (celsius * 9) / 5 + 32 : celsius;
    expect(Number(entity.state)).toBeCloseTo(expected, 1);
    const formatted = new Intl.NumberFormat('en', { maximumFractionDigits: 1 }).format(Number(entity.state));
    const block = metrics.filter({ hasText: label });
    await expect(block.locator('.value')).toHaveText(formatted);
    await expect(block.locator('.unit')).toHaveText(unit);
  }
});

test('standalone fan displays Recorder temperature statistics in dashboard units', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 840 });
  const fan = await card(page, 'Test coolingFan');
  const id = devices.coolingFan.layout.parts.fan_temperature_celsius;
  await expect(fan.getByText('No temperature history yet.')).toBeVisible();
  const hour = 3600000;
  const end = Math.floor(Date.now() / hour) * hour;
  await page.clock.setFixedTime(new Date(end + hour - 1000));
  const query = {
    type: 'recorder/statistics_during_period',
    start_time: new Date(end - 24 * hour).toISOString(),
    end_time: new Date(end).toISOString(),
    statistic_ids: [id], period: 'hour', types: ['mean', 'min', 'max'],
  };
  await ws({
    type: 'recorder/import_statistics',
    metadata: {
      statistic_id: id, source: 'recorder', name: null, has_sum: false, mean_type: 1,
      unit_class: 'temperature', unit_of_measurement: '°C',
    },
    stats: [
      { start: new Date(end - 2 * hour).toISOString(), mean: 25, min: 24, max: 26 },
      { start: new Date(end - hour).toISOString(), mean: 27, min: 26, max: 28 },
    ],
  });
  await expect.poll(async () => (await ws(query))[id]?.length).toBe(2);

  await page.reload();
  const history = fan.getByRole('region', { name: 'Water temperature · Last 24 hours' });
  const chart = history.getByRole('img');
  await chart.scrollIntoViewIfNeeded();
  await expect(chart).toBeInViewport();
  await expect(history.getByText('75.2 °F')).toBeVisible();
  await expect(history.getByText('82.4 °F')).toBeVisible();
  await expect(history.getByText('78.8 °F')).toBeVisible();

  const preferences = { key: 'language' };
  const original = await ws({ type: 'frontend/get_user_data', ...preferences });
  await page.clock.setFixedTime(new Date(end + hour + 60000));
  await ws({
    type: 'frontend/set_user_data', ...preferences, value: {
      ...original.value, language: 'en', number_format: 'decimal_comma', time_format: '24', time_zone: 'local',
    },
  });
  await expect(history.getByText('78,8 °F')).toBeVisible();
  const axis = history.locator('.axis span').last();
  const localHour = await page.evaluate((timestamp) => new Date(timestamp).getHours(), end);
  await expect(axis).toHaveText(new RegExp(`^0?${localHour}:00$`));

  // Reinsert the same element: no property changes should be needed to fetch a new window.
  await fan.locator('chihiros-fan-temperature-history').evaluate((element) => {
    const parent = element.parentNode;
    const next = element.nextSibling;
    element.remove();
    parent.insertBefore(element, next);
  });
  await expect(axis).toHaveText(new RegExp(`^0?${(localHour + 1) % 24}:00$`));
  await ws({ type: 'frontend/set_user_data', ...preferences, value: original.value });

  await ws({ type: 'config/entity_registry/update', entity_id: id, disabled_by: 'user' });
  await request(`/api/config/config_entries/entry/${devices.coolingFan.entry}/reload`, {});
  await expect.poll(async () => (await request('/api/states')).some((item) => item.entity_id === id)).toBe(false);

  let disconnected = false;
  await page.routeWebSocket('**/api/websocket', (client) => {
    const server = client.connectToServer();
    client.onMessage((data) => {
      const msg = JSON.parse(data.toString());
      if (!disconnected && msg.type === 'recorder/statistics_during_period' && msg.statistic_ids.includes(id)) {
        disconnected = true;
        void client.close({ code: 1011, reason: 'Connection lost' });
        return;
      }
      server.send(data);
    });
  });
  await page.reload();
  await expect.poll(() => disconnected).toBe(true);
  await expect(history.getByText('78.8 °F')).toBeVisible();
  await ws({ type: 'config/entity_registry/update', entity_id: id, disabled_by: null });
});

test('DYTDOSE card remembers the last color sent from the app palette', async ({ page }) => {
  const pump = await card(page, 'Test generic');
  const channel = devices.generic.layout.channels[1].entities;
  const settings = pump.getByRole('button', { name: 'Pump 2 settings' });
  await settings.click();
  const palette = pump.getByRole('group', { name: 'Channel color (DYTDOSE)' });
  await expect(palette.getByRole('button', { pressed: true })).toHaveCount(0);
  const lilac = palette.getByRole('button', { name: 'Lilac', exact: true });
  await lilac.click();
  await expect(lilac).toHaveAttribute('aria-pressed', 'true');
  expect((await state(channel.schedule)).attributes.last_sent_color).toBe(14);
  await page.reload();
  await settings.click();
  await expect(lilac).toHaveAttribute('aria-pressed', 'true');
});

test('APRO override countdown uses period attributes when the override sensor is disabled', async ({ page }) => {
  const apro = await card(page, 'Test apro');
  const id = devices.apro.layout.parts.co2_override;
  await ws({ type: 'config/entity_registry/update', entity_id: id, disabled_by: 'user' });
  try {
    await request(`/api/config/config_entries/entry/${devices.apro.entry}/reload`, {});
    await expect.poll(async () => (await request('/api/states')).some((item) => item.entity_id === id)).toBe(false);
    await apro.getByRole('region', { name: 'Temporary override (APRO)' }).getByRole('button', { name: 'Turn on' }).click();
    await expect(apro.getByText(/Override active \(ON\) · ~\d+ min left\./)).toBeVisible();
    await page.reload();
    await expect(apro.getByText(/Override active \(ON\) · ~\d+ min left\./)).toBeVisible();
    await apro.getByRole('button', { name: 'Cancel' }).click();
    await expect(apro.getByText(/Override active/)).toHaveCount(0);
  } finally {
    await ws({ type: 'config/entity_registry/update', entity_id: id, disabled_by: null });
    await request(`/api/config/config_entries/entry/${devices.apro.entry}/reload`, {});
  }
});

test('APRO CO₂ override works even with zero periods configured', async ({ page }) => {
  const apro = await card(page, 'Test apro');
  const override = apro.getByRole('region', { name: 'Temporary override (APRO)' });
  await override.getByRole('button', { name: 'Turn off' }).click();
  await expect(override.getByText(/Override active \(OFF\)/)).toBeVisible();
  await override.getByRole('button', { name: 'Cancel' }).click();
  await expect(apro.getByText('Temporary override cancelled.')).toBeVisible();

  await apro.getByRole('button', { name: 'Settings · Test apro' }).click();
  await apro.getByRole('button', { name: 'Remove Period 1' }).click();
  await expect(apro.getByText(/remove all periods/)).toBeVisible();
  await confirmCo2(apro, apro.getByRole('button', { name: 'Save schedule' }));
  await expect(apro.getByText('Schedule saved.')).toBeVisible();
  await apro.getByRole('button', { name: 'Back' }).click();
  await expect(apro.getByText('No periods configured')).toBeVisible();
  await override.getByRole('button', { name: 'Turn on' }).click();
  await expect(override.getByRole('status')).toHaveText(/Override active \(ON\) · ~\d+ min left\./);
  await page.reload();
  await expect(apro.getByText('No periods configured')).toBeVisible();
  await expect(apro.getByText(/Override active \(ON\) · ~\d+ min left\./)).toBeVisible();
  await apro.getByRole('button', { name: 'Cancel' }).click();
  await expect(apro.getByText('Temporary override cancelled.')).toBeVisible();
  await expect(apro.getByText(/Override active/)).toHaveCount(0);
});

test('DYNCO2 linked-light card manages linking, offset validation, live sync, and unlinking', async ({ page }) => {
  const co2 = await card(page, 'Test newCo2');
  const p = devices.newCo2.layout.parts;
  const masterEntity = p.co2_master_light;
  expect(masterEntity).toBeTruthy();

  await expect(co2.getByText('Not linked to a light yet. Open Settings to link a master light.')).toBeVisible();
  await expect(co2.getByText('Controller does not report valve position.')).toBeVisible();
  await expect(co2.getByRole('button', { name: 'Add period' })).toHaveCount(0);
  await expect(co2.getByRole('switch', { name: /Period \d+/ })).toHaveCount(0);
  await expect(co2.getByRole('button', { name: 'Save schedule' })).toHaveCount(0);
  await expect(co2.getByRole('region', { name: 'Temporary override (APRO)' })).toHaveCount(0);

  await service('chihiros', 'set_schedule', {
    device_id: devices.fan.id,
    periods: [{ start: '09:00', end: '18:00', brightness: 70 }],
  });
  const masterLight = (await state(masterEntity)).attributes.available_lights
    .find((light) => light.address === 'FA:CE:C0:00:00:05');
  expect(masterLight).toBeTruthy();

  const settings = co2.getByRole('button', { name: 'Settings · Test newCo2' });
  const back = co2.getByRole('button', { name: 'Back', exact: true });
  await settings.click();

  const select = co2.getByLabel('Master light', { exact: true });
  const delay = co2.getByLabel('Delay offset (min)', { exact: true });
  const save = co2.getByRole('button', { name: 'Save & sync', exact: true });
  const delayError = co2.getByText('Enter a whole number between −720 and 720 minutes.');
  await expect(select).toHaveValue('');
  await expect(delay).toBeDisabled();

  await select.selectOption(masterLight.address);
  await expect(delay).toBeEnabled();
  await delay.fill('999');
  await expect(delay).toHaveAttribute('aria-invalid', 'true');
  await expect(delayError).toBeVisible();
  await expect(save).toBeDisabled();

  await select.selectOption('');
  await expect(delayError).toHaveCount(0);
  await expect(delay).toBeDisabled();
  await expect(delay).toHaveAttribute('aria-invalid', 'false');
  await expect(save).toBeEnabled();

  await select.selectOption(masterLight.address);
  await delay.fill('-60');
  await expect(save).toBeEnabled();
  await save.click();
  await expect(co2.getByText('Master light saved and synced.')).toBeVisible();
  const syncNow = co2.getByRole('button', { name: 'Sync now', exact: true });
  const unlink = co2.getByRole('button', { name: 'Unlink', exact: true });
  await expect(syncNow).toBeVisible();
  await expect(unlink).toBeVisible();
  await expect.poll(async () => (await state(masterEntity)).attributes.linked_delay_minutes).toBe(-60);

  await back.click();
  await expect(co2.getByText(`Linked to ${masterLight.name} · -60 min`)).toBeVisible();
  await expect(co2.getByText(/08:00–17:00/)).toBeVisible();
  await expect(co2.getByRole('img', { name: /08:00–17:00/ })).toBeVisible();

  await settings.click();
  await syncNow.click();
  await expect(co2.getByText('Synced from master light.')).toBeVisible();
  await unlink.click();
  await expect(co2.getByText('Master light unlinked.')).toBeVisible();
  await expect(select).toHaveValue('');
  await expect(syncNow).toHaveCount(0);
  await expect(unlink).toHaveCount(0);
  await expect.poll(async () => (await state(masterEntity)).attributes.linked_master).toBeNull();

  await back.click();
  await expect(co2.getByText('Not linked to a light yet. Open Settings to link a master light.')).toBeVisible();
  await expect(co2.getByRole('img')).toHaveCount(0);
});

test('stirrer Channel 1 draft seeds from saved schedule and uses Monday-MSB bitmask', async ({ page }) => {
  const stirrer = await card(page, 'Test stirrer');
  const ch1 = devices.stirrer.layout.channels[0].entities.switch;
  await service('chihiros', 'set_stir_schedule', {
    device_id: devices.stirrer.id,
    channel: 1,
    active: true,
    frequency: 64,
    points: [{ start: '09:15', minutes: 12 }],
  });
  await expect(stirrer.getByText(/1 timer/)).toBeVisible();
  await stirrer.getByRole('button', { name: 'Settings · Test stirrer' }).click();
  await expect(stirrer.getByLabel('Start time')).toHaveValue('09:15');
  await expect(stirrer.getByLabel('Duration (min)')).toHaveValue('12');
  await expect(stirrer.getByRole('button', { name: 'Monday', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await expect(stirrer.getByRole('button', { name: 'Sunday', exact: true })).toHaveAttribute('aria-pressed', 'false');
  await stirrer.getByRole('button', { name: 'Save timer schedule' }).click();
  await expect.poll(async () => (await state(ch1)).attributes.saved_stir_schedule?.frequency).toBe(64);
});

test('stirrer pump picker follows entry disable, removal and addition while open', async ({ page }) => {
  const stirrer = await card(page, 'Test stirrer');
  await stirrer.getByRole('button', { name: 'Settings · Test stirrer' }).click();
  const option = stirrer.locator('select[name="master_address"] option[value="FA:CE:C0:00:00:14"]');
  await expect(option).toHaveCount(1);
  await ws({ type: 'config_entries/disable', entry_id: devices.generic.entry, disabled_by: 'user' });
  await expect(option).toHaveCount(0);
  await ws({ type: 'config_entries/disable', entry_id: devices.generic.entry, disabled_by: null });
  await expect(option).toHaveCount(1);
  const response = await fetch(`${origin}/api/config/config_entries/entry/${devices.generic.entry}`, {
    method: 'DELETE', headers: { Authorization: `Bearer ${token}` },
  });
  expect(response.ok).toBe(true);
  await expect(option).toHaveCount(0);
  devices.generic = await addDevice('14', { pump_count: 2 });
  await expect(option).toHaveCount(1);
  await ws({ type: 'lovelace/config/save', url_path: 'chihiros-cards', config: { title: 'Chihiros', views: [{ title: 'Overview', path: 'overview', type: 'masonry', cards: Object.entries(devices).map(([name, device]) => ({ type: 'custom:chihiros-card', device: device.id, title: `Test ${name}` })) }] } });
});

test('dosing pump renders SVG progress ring and exposes volume alert and interrupt compensation', async ({ page }) => {
  const pump = await card(page, 'Test pump');
  const ch1 = devices.pump.layout.channels[0].entities;
  await service('number', 'set_value', { entity_id: ch1.container_size, value: 100 });
  await service('number', 'set_value', { entity_id: ch1.container_remaining, value: 60 });
  const ringFill = pump.locator('svg circle.fill').first();
  await expect(ringFill).toBeVisible();
  const isSvgCircle = await ringFill.evaluate((el) => el.namespaceURI === 'http://www.w3.org/2000/svg');
  expect(isSvgCircle).toBe(true);
  await expect(pump.getByRole('button', { name: 'Pump 1 settings' })).toHaveAccessibleDescription(/^60% /);
  await pump.getByText('60%', { exact: true }).click();
  await expect(pump.getByRole('button', { name: 'Back', exact: true })).toBeFocused();
  const alertSwitch = pump.getByRole('switch', { name: /Low-container alert/ });
  await alertSwitch.click();
  await expect(alertSwitch).toHaveAttribute('aria-checked', 'false');
  const compSwitch = pump.getByRole('switch', { name: /Interrupt compensation/ });
  await compSwitch.click();
  await expect(compSwitch).toHaveAttribute('aria-checked', 'true');
  await compSwitch.click();
  await expect(compSwitch).toHaveAttribute('aria-checked', 'false');
});
