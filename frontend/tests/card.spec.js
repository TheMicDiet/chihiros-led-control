import { randomUUID } from 'node:crypto';
import { test, expect } from '@playwright/test';
import { addDevice, login, onboard, origin, request, service, state, ws } from './home-assistant.js';

let devices;
let adminState;
const overview = '/chihiros-cards/overview';

async function card(page, title) {
  // Locate by device ID so Masonry column reflows and pump settings heading changes never shift the target card.
  const name = title.replace(/^Test /, '');
  const device = devices[name];
  expect(device, `Unknown test device for card title ${title}`).toBeTruthy();
  const locator = page.locator(`chihiros-card[data-device="${device.id}"]`);
  await expect(locator.locator('h2')).toHaveText(title);
  return locator;
}
function field(cardElement, id) { return cardElement.locator(`input[data-entity="${id}"]`); }

function configureStirrer(channel) {
  return service('chihiros', 'set_stirrer_settings', { device_id: devices.stirrer.id, channel, speed: 12, pre_seconds: 0 });
}

test.describe.configure({ mode: 'serial' });
test.beforeAll(async ({ browser }) => {
  test.setTimeout(240_000);
  await onboard('Card Test');
  devices = {
    pump: await addDevice('04', { pump_count: 2 }),
    heater: await addDevice('10'),
    co2: await addDevice('11'),
    apro: await addDevice('12'),
    stirrer: await addDevice('0F', { stirrer_channel_count: 2 }),
    fan: await addDevice('05'),
    wrgb: await addDevice('02'),
    rgb: await addDevice('01'),
    x300: await addDevice('0D'),
    coolingFan: await addDevice('15'),
    generic: await addDevice('14', { pump_count: 2 }),
    newCo2: await addDevice('16'),
  };
  await service('chihiros', 'set_heater_auto_defaults', { device_id: devices.heater.id, temperature_c: 25, power_watts: 200 });
  await ws({ type: 'lovelace/dashboards/create', url_path: 'chihiros-cards', title: 'Chihiros', icon: 'mdi:fishbowl', show_in_sidebar: true, require_admin: false });
  await ws({ type: 'lovelace/config/save', url_path: 'chihiros-cards', config: { title: 'Chihiros', views: [{ title: 'Overview', path: 'overview', type: 'masonry', cards: Object.entries(devices).map(([name, device]) => ({ type: 'custom:chihiros-card', device: device.id, title: `Test ${name}` })) }] } });

  // Reuse only the login, not a page with another test's clock or WebSocket routes.
  const page = await browser.newPage();
  try {
    await login(page, overview, Object.keys(devices).length);
    adminState = await page.context().storageState();
  } finally {
    await page.close();
  }
});
test.use({ storageState: async ({}, use) => use(adminState) });
test.beforeEach(async ({ page }) => {
  await page.goto(`${origin}${overview}`);
  await expect(page.locator('chihiros-card h2')).toHaveCount(Object.keys(devices).length, { timeout: 15_000 });
});

// Hold selected responses without delaying state events or reordering HA request IDs.
async function holdResponses(page, matches) {
  const held = [];
  let release = false;
  await page.routeWebSocket('**/api/websocket', (client) => {
    const server = client.connectToServer();
    const ids = new Set();
    client.onMessage((data) => {
      for (const msg of [JSON.parse(data.toString())].flat()) {
        if (!release && matches(msg)) ids.add(msg.id);
      }
      server.send(data);
    });
    server.onMessage((data) => {
      if (release || !ids.size) return client.send(data);
      const parsed = JSON.parse(data.toString());
      const messages = [parsed].flat();
      const delayed = messages.filter((msg) => msg.type === 'result' && ids.delete(msg.id));
      if (!delayed.length) return client.send(data);
      const remaining = messages.filter((msg) => !delayed.includes(msg));
      const send = (items) => client.send(JSON.stringify(Array.isArray(parsed) ? items : items[0]));
      if (remaining.length) send(remaining);
      for (const msg of delayed) held.push(() => send([msg]));
    });
  });
  return {
    wait: (count = 1) => expect.poll(() => held.length).toBe(count),
    release() {
      release = true;
      held.forEach((send) => send());
    },
  };
}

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
  await page.clock.install();
  const requested = [];
  const discovery = await holdResponses(page, (msg) => {
    if (msg.type !== 'chihiros/device_entities') return false;
    requested.push(msg.device_id);
    return true;
  });
  const section = page.locator('hui-grid-section');
  try {
    await page.goto(`${origin}/chihiros-sections/sections`);
    await discovery.wait(2);
    const probeCard = section.locator('hui-entity-card');
    await expect(probeCard.getByText('before', { exact: true })).toBeVisible();
    await request(`/api/states/${probe}`, { state: 'after' });
    await expect(probeCard.getByText('after', { exact: true })).toBeVisible();
    await page.clock.fastForward(250);
  } finally {
    discovery.release();
  }
  await expect(section.locator('chihiros-card h2')).toHaveText(['Sections pump', 'Sections lamp']);
  await expect(section.locator('hui-error-card')).toHaveCount(0);
  expect(requested.sort()).toEqual([devices.pump.id, devices.wrgb.id].sort());
});

test('compact cards keep the next dose and expand without losing timer settings', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  await page.clock.setFixedTime(new Date('2026-12-20T23:59:00Z')); // Sunday UTC
  const { pump, stirrer } = devices;
  const path = 'compact-cards';
  await ws({ type: 'lovelace/dashboards/create', url_path: path, title: 'Compact', show_in_sidebar: false, require_admin: false });
  await ws({ type: 'lovelace/config/save', url_path: path, config: { views: [{ path: 'overview',
    cards: [pump, stirrer, devices.wrgb, devices.heater, devices.co2, devices.coolingFan]
      .map(({ id }) => ({ type: 'custom:chihiros-card', device: id, compact: true })) }] } });
  try {
    await service('chihiros', 'set_dosing_schedule', {
      device_id: pump.id, channel: 2, compensate: false, active: true, mode: 'single', daily_ml: 2, points: [{ start: '08:00', ml: 2 }], frequency: 64,
    });
    await configureStirrer(2);
    await service('chihiros', 'set_stir_schedule', {
      device_id: stirrer.id, channel: 2, active: true, points: [{ start: '08:00', seconds: 90 }],
    });
    await page.emulateMedia({ colorScheme: 'dark' });
    await page.goto(`${origin}/${path}/overview`);
    const cards = page.locator('chihiros-card ha-card[compact]');
    await expect(cards.locator('h2')).toHaveCount(6);
    await expect(cards.getByRole('region', { name: /Last 24 hours/ })).toHaveCount(0);
    await expect(cards.getByRole('button', { name: 'Expand card' })).toHaveCount(6);
    await expect.poll(() => cards.evaluateAll((elements) =>
      elements.filter((card) => card.scrollWidth > card.clientWidth + 1).map((card) => card.querySelector('h2').textContent)
    )).toEqual([]);
    const doser = page.locator(`chihiros-card[data-device="${pump.id}"]`);
    const mixer = page.locator(`chihiros-card[data-device="${stirrer.id}"]`);
    await expect(doser.getByText('Next: Mon 08:00 · 2 mL')).toBeVisible();
    await expect(doser.getByRole('button', { name: 'Pump 2 settings', exact: true })).toBeVisible();
    await expect(mixer.getByText('Next: Monday 08:00 · 1 min 30 s')).toBeVisible();
    const timeline = mixer.getByRole('img', { name: /08:00 · 1 min 30 s/ });
    await expect(timeline).toHaveCount(0);
    await mixer.getByRole('button', { name: 'Expand card' }).press('Enter');
    await expect(timeline).toBeVisible();
    await mixer.getByRole('button', { name: 'Collapse card' }).click();
    await expect(timeline).toHaveCount(0);
    await mixer.getByRole('button', { name: /Channel 2 · Edit channel timers/ }).click();
    await expect(mixer.getByLabel('Duration (s)')).toHaveValue('90');
  } finally {
    await service('chihiros', 'reset_stir_channel', { device_id: stirrer.id, channel: 2 });
    await service('chihiros', 'reset_dosing_channel', { device_id: pump.id, channel: 2 });
  }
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

async function openPumpSchedule(pump, channel) {
  await pump.getByRole('button', { name: `Edit schedule · Pump ${channel}`, exact: true }).click();
}

// Channel 2 is reserved for these journeys; reset its saved schedule so each
// case starts independently of the schedule left by the preceding case.
async function pumpScheduleEditor(page) {
  const pump = await card(page, 'Test pump');
  const e = devices.pump.layout.channels[1].entities;
  if ((await state(e.schedule)).state === 'on') await service('switch', 'turn_off', { entity_id: e.schedule });
  await service('chihiros', 'reset_dosing_channel', { device_id: devices.pump.id, channel: 2 });
  await expect.poll(async () => (await state(e.schedule)).attributes.saved_schedule).toBeNull();
  await openPumpSchedule(pump, 2);
  const activation = pump.getByRole('combobox', { name: 'Schedule activation' });
  if (await activation.count()) await activation.selectOption('false');
  await pump.getByRole('combobox', { name: 'Interrupt compensation' }).selectOption('false');
  await expect(pump.getByRole('button', { name: 'Monday' })).toHaveAttribute('aria-pressed', 'true');
  for (const name of ['Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']) {
    await pump.getByRole('button', { name }).click();
  }
  await expect(pump.getByRole('button', { name: 'Monday' })).toHaveAttribute('aria-pressed', 'true');
  await expect(pump.getByRole('button', { name: 'Tuesday' })).toHaveAttribute('aria-pressed', 'false');
  return { pump, e, save: pump.getByRole('button', { name: 'Save schedule' }) };
}

async function setScheduleField(pump, label, value) {
  const input = pump.getByLabel(label, { exact: true });
  await input.fill(String(value));
}

async function selectScheduleMode(pump, label) {
  await pump.getByRole('combobox', { name: 'Schedule type' }).selectOption({ label });
}

async function savePausedSchedule(pump, e, mode, expectedPoints) {
  const save = pump.getByRole('button', { name: 'Save schedule' });
  await expect(save).toBeEnabled();
  await save.click();
  return expectPausedSchedule(pump, e, mode, expectedPoints);
}

async function expectPausedSchedule(pump, e, mode, expectedPoints) {
  await expect(pump.page().getByRole('status').filter({ hasText: 'Schedule saved · still paused.' }).last()).toBeVisible();
  await expect.poll(async () => {
    const savedSchedule = (await state(e.schedule)).attributes.saved_schedule;
    return savedSchedule?.type === mode && (expectedPoints === undefined || savedSchedule.points?.length === expectedPoints);
  }).toBe(true);
  const saved = await state(e.schedule);
  expect(saved.state).toBe('off');
  return saved.attributes.saved_schedule;
}

test('pump 2 locks weekdays until the paused daily schedule is saved', async ({ page }) => {
  test.setTimeout(60_000);
  const response = await holdResponses(page, (msg) => msg.type === 'call_service' && msg.service === 'set_dosing_schedule');
  await page.reload();
  const { pump, e, save } = await pumpScheduleEditor(page);
  await selectScheduleMode(pump, 'Once daily');
  await setScheduleField(pump, 'Dose time', '07:35');
  await setScheduleField(pump, 'Daily dose (mL)', '2.5');
  const day = pump.getByRole('button', { name: 'Tuesday' });
  await day.click();
  await expect(day).toHaveAttribute('aria-pressed', 'true');
  await save.click();
  await response.wait();
  await expect(day).toBeDisabled();
  response.release();
  await expect(day).toBeEnabled();
  const saved = await expectPausedSchedule(pump, e, 'single');
  expect(saved.frequency).toBe(0x60);
  expect(saved.daily_ml).toBe(2.5);
  expect(saved.points).toHaveLength(1);
  expect(saved.points[0]).toMatchObject({ start_hour: 7, start_minute: 35, volume_ml: 2.5 });
  await pump.getByRole('button', { name: 'Back' }).click();
  await expect(pump.locator('.pump-schedule-summary')).toContainText('Once daily');
  await expect(pump.locator('.pump-schedule-summary')).toContainText('2.5 mL/day');
  await openPumpSchedule(pump, 2);
  await expect(pump.getByRole('button', { name: 'Monday' })).toHaveAttribute('aria-pressed', 'true');
  await expect(day).toHaveAttribute('aria-pressed', 'true');
  await day.click();
  await expect(day).toHaveAttribute('aria-pressed', 'false');
});

test('pump does not reactivate a channel paused during save confirmation', async ({ page }) => {
  const { id, layout } = devices.pump;
  const schedule = layout.channels[1].entities.schedule;
  await service('chihiros', 'set_dosing_schedule', {
    device_id: id, channel: 2, compensate: false, mode: 'single', daily_ml: 2, points: [{ start: '08:00', ml: 2 }], active: true,
  });
  const pump = await card(page, 'Test pump');
  await expect(pump.getByRole('switch', { name: /Pump 2 schedule/ })).toHaveAttribute('aria-checked', 'true');
  await openPumpSchedule(pump, 2);
  await setScheduleField(pump, 'Daily dose (mL)', '4');
  await pump.getByRole('button', { name: 'Save schedule' }).click();
  await expect(pump.getByRole('dialog')).toBeVisible();
  await service('switch', 'turn_off', { entity_id: schedule });
  await confirmDialog(pump, true);
  await expect(pump.getByRole('alert').first()).toContainText(/changed/i);
  await expect(pump.getByRole('button', { name: 'Save schedule' })).toBeDisabled();
  await pump.getByRole('button', { name: 'Discard draft' }).click();
  await expect(pump.getByLabel('Daily dose (mL)', { exact: true })).toHaveValue('2');
  expect((await state(schedule)).state).toBe('off');
});

test('pump 2 hourly validates and displays the quantized delivered volume', async ({ page }) => {
  test.setTimeout(60_000);
  const { pump, e, save } = await pumpScheduleEditor(page);
  await selectScheduleMode(pump, 'Hourly');
  await setScheduleField(pump, 'Minute of each hour', '17');
  await setScheduleField(pump, 'Daily dose (mL)', '4.7');
  await expect(save).toBeDisabled();
  await setScheduleField(pump, 'Daily dose (mL)', '5');
  await expect(pump.locator('.draft-actions')).toContainText('4.8 mL/day · 24 × 0.2 mL');
  await expect(pump.getByText(/5 mL requested/)).toBeVisible();
  await expect(pump.locator('.pump-timeline[data-dense] .pump-dose-tick')).toHaveCount(24);
  await pump.locator('summary').click();
  const times = pump.locator('.dose-times span');
  await expect(times).toHaveCount(24);
  await expect(times.first()).toHaveText('00:17');
  await expect(times.last()).toHaveText('23:17');
  await expect(save).toBeEnabled();
  await setScheduleField(pump, 'Daily dose (mL)', '4.8');
  await expect(pump.locator('.draft-actions')).toContainText('4.8 mL/day · 24 × 0.2 mL');
  await expect(pump.getByText(/5 mL requested/)).toHaveCount(0);
  await expect(pump.getByText(/4.8 mL requested/)).toHaveCount(0);
  const saved = await savePausedSchedule(pump, e, 'auto');
  expect(saved.frequency).toBe(0x40);
  expect(saved.daily_ml).toBe(4.8);
  expect(saved.points).toHaveLength(1);
  expect(saved.points[0]).toMatchObject({ start_hour: 0, start_minute: 17 });
});

test('pump 2 fixed times adds blank rows, rejects duplicates, and removes doses', async ({ page }) => {
  test.setTimeout(60_000);
  const { pump, e, save } = await pumpScheduleEditor(page);
  await selectScheduleMode(pump, 'Fixed times');
  await expect(pump.getByLabel('Dose 1 · Dose (mL)', { exact: true })).toHaveValue(/^0(?:\.0+)?$/);
  await expect(pump.getByLabel('Dose 2 · Dose (mL)', { exact: true })).toHaveCount(0);
  await expect(save).toBeDisabled();
  await pump.getByRole('button', { name: 'Add dose', exact: true }).click();
  await expect(pump.getByLabel('Dose 2 · Dose (mL)', { exact: true })).toHaveValue(/^0(?:\.0+)?$/);
  await expect(pump.getByLabel('Dose 3 · Dose (mL)', { exact: true })).toHaveCount(0);
  await setScheduleField(pump, 'Dose 1 · Time', '08:15');
  await setScheduleField(pump, 'Dose 1 · Dose (mL)', '0.1');
  await expect(save).toBeDisabled();
  await setScheduleField(pump, 'Dose 1 · Dose (mL)', '0.25');
  await expect(pump.getByLabel('Dose 1 · Dose (mL)', { exact: true })).toHaveAttribute('aria-invalid', 'true');
  await expect(save).toBeDisabled();
  await setScheduleField(pump, 'Dose 1 · Dose (mL)', '1.2');
  await setScheduleField(pump, 'Dose 2 · Time', '08:15');
  await setScheduleField(pump, 'Dose 2 · Dose (mL)', '0.8');
  await expect(save).toBeDisabled();
  await setScheduleField(pump, 'Dose 2 · Time', '18:45');
  await expect(pump.locator('.draft-actions strong')).toHaveText('2 mL/day');
  await expect(pump.locator('.dose-times span')).toHaveText(['08:15 · 1.2 mL', '18:45 · 0.8 mL']);
  const saved = await savePausedSchedule(pump, e, 'timer', 2);
  expect(saved.frequency).toBe(0x40);
  expect(saved.daily_ml).toBe(2);
  expect(saved.points).toHaveLength(2);
  expect(saved.points[0]).toMatchObject({ start_hour: 8, start_minute: 15, volume_ml: 1.2 });
  expect(saved.points[1]).toMatchObject({ start_hour: 18, start_minute: 45, volume_ml: 0.8 });
  await pump.getByRole('button', { name: 'Remove dose 2' }).click();
  await expect(pump.getByLabel('Dose 2 · Dose (mL)', { exact: true })).toHaveCount(0);
  const afterRemoval = await savePausedSchedule(pump, e, 'timer', 1);
  expect(afterRemoval.points).toHaveLength(1);
  expect(afterRemoval.points[0]).toMatchObject({ start_hour: 8, start_minute: 15, volume_ml: 1.2 });
});

test('pump 2 windows validate dose times and limits, and remove windows', async ({ page }) => {
  test.setTimeout(60_000);
  const { pump, e, save } = await pumpScheduleEditor(page);
  await selectScheduleMode(pump, 'Windows');
  await expect(pump.getByLabel('Window 1 · Doses', { exact: true })).toHaveValue(/^0(?:\.0+)?$/);
  await expect(pump.getByLabel('Window 2 · Doses', { exact: true })).toHaveCount(0);
  await expect(save).toBeDisabled();
  await setScheduleField(pump, 'Daily dose (mL)', '5');
  await setScheduleField(pump, 'Window 1 · Start', '08:00');
  await setScheduleField(pump, 'Window 1 · End', '08:20');
  await setScheduleField(pump, 'Window 1 · Doses', '3');
  await expect(save).toBeDisabled();
  await setScheduleField(pump, 'Window 1 · End', '20:00');
  await expect(pump.locator('.draft-actions')).toContainText('4.8 mL/day · 3 × 1.6 mL');
  const times = pump.locator('.dose-times');
  await expect(times).toContainText('08:00');
  await expect(times).toContainText('14:00');
  await expect(times).toContainText('20:00');
  await pump.getByRole('button', { name: 'Add window', exact: true }).click();
  await expect(pump.getByLabel('Window 2 · Doses', { exact: true })).toHaveValue(/^0(?:\.0+)?$/);
  await setScheduleField(pump, 'Window 2 · Start', '14:00');
  await setScheduleField(pump, 'Window 2 · End', '18:00');
  await setScheduleField(pump, 'Window 2 · Doses', '2');
  await expect(save).toBeDisabled();
  await setScheduleField(pump, 'Window 2 · Start', '21:00');
  await setScheduleField(pump, 'Window 2 · End', '22:00');
  await setScheduleField(pump, 'Daily dose (mL)', '0.9');
  await expect(save).toBeDisabled();
  await setScheduleField(pump, 'Daily dose (mL)', '10');
  await setScheduleField(pump, 'Window 1 · Doses', '24');
  await expect(save).toBeDisabled();
  await setScheduleField(pump, 'Window 1 · Doses', '3');
  await setScheduleField(pump, 'Daily dose (mL)', '5');
  const saved = await savePausedSchedule(pump, e, 'free', 2);
  expect(saved.frequency).toBe(0x40);
  expect(saved.daily_ml).toBe(5);
  expect(saved.points).toHaveLength(2);
  expect(saved.points[0]).toMatchObject({ start_hour: 8, start_minute: 0, duration_minutes: 720, number: 3 });
  expect(saved.points[1]).toMatchObject({ start_hour: 21, start_minute: 0, duration_minutes: 60, number: 2 });
  await pump.getByRole('button', { name: 'Remove window 2' }).click();
  await expect(pump.getByLabel('Window 2 · Doses', { exact: true })).toHaveCount(0);
  const afterRemoval = await savePausedSchedule(pump, e, 'free', 1);
  expect(afterRemoval.points).toHaveLength(1);
  expect(afterRemoval.points[0]).toMatchObject({ start_hour: 8, start_minute: 0, duration_minutes: 720, number: 3 });
});

test('generic hourly preview and saved dose use whole wire tenths', async ({ page }) => {
  const pump = await card(page, 'Test generic');
  const e = devices.generic.layout.channels[1].entities;
  await service('chihiros', 'reset_dosing_channel', { device_id: devices.generic.id, channel: 2 });
  await openPumpSchedule(pump, 2);
  await pump.getByRole('combobox', { name: 'Schedule activation' }).selectOption('false');
  await pump.getByRole('combobox', { name: 'Interrupt compensation' }).selectOption('false');
  await selectScheduleMode(pump, 'Hourly');
  await setScheduleField(pump, 'Daily dose (mL)', '7.05');
  await expect(pump.getByRole('button', { name: 'Save schedule' })).toBeDisabled();
  await setScheduleField(pump, 'Daily dose (mL)', '7');
  await expect(pump.locator('.draft-actions')).toContainText('≈ 4.8 mL/day · 24 × 0.2 mL');
  const saved = await savePausedSchedule(pump, e, 'auto', 1);
  expect(saved.daily_ml).toBe(7);
  expect(saved.points[0].volume_ml).toBe(0.2);
});

test('generic pump keeps estimated window timing without DYDOSE rounding', async ({ page }) => {
  const pump = await card(page, 'Test generic');
  await openPumpSchedule(pump, 1);
  await selectScheduleMode(pump, 'Windows');
  await setScheduleField(pump, 'Daily dose (mL)', '5');
  await setScheduleField(pump, 'Window 1 · Start', '08:00');
  await setScheduleField(pump, 'Window 1 · End', '20:00');
  await setScheduleField(pump, 'Window 1 · Doses', '3');
  await expect(pump.getByText('Estimated schedule')).toBeVisible();
  await expect(pump.locator('.draft-actions')).toContainText('≈ 5 mL/day · 3 × 1.667 mL');
  await expect(pump.locator('.dose-times span')).toHaveText(['08:00', '12:00', '16:00']);
  await expect(pump.getByText(/5 mL requested/)).toHaveCount(0);
});

test('invalid schedule draft cannot save or enable the previous values', async ({ page }) => {
  const pump = await card(page, 'Test pump');
  const channel = devices.pump.layout.channels[0].entities;
  await expect(pump.getByRole('switch', { name: /Pump 1 schedule/ })).toBeDisabled();
  await openPumpSchedule(pump, 1);
  const draft = pump.getByLabel('Daily dose (mL)', { exact: true });
  await expect(draft).toBeVisible();
  await draft.fill('4');
  const compensation = pump.getByRole('combobox', { name: 'Interrupt compensation' });
  await expect(compensation).toHaveValue('');
  await expect(pump.getByRole('button', { name: 'Save schedule' })).toBeDisabled();
  await compensation.selectOption('true');
  const activation = pump.getByRole('combobox', { name: 'Schedule activation' });
  await expect(activation).toHaveValue('');
  await expect(pump.getByRole('button', { name: 'Save schedule' })).toBeDisabled();
  await activation.selectOption('false');
  await expect(pump.getByRole('button', { name: 'Save schedule' })).toBeEnabled();
  await draft.fill('999999');
  await expect(pump.getByRole('button', { name: 'Save schedule' })).toBeDisabled();
  await pump.getByRole('button', { name: 'Back' }).click();
  await expect(pump.getByRole('switch', { name: /Pump 1 schedule/ })).toBeDisabled();
  expect((await state(channel.schedule)).state).toBe('off');
  await openPumpSchedule(pump, 1);
  await expect(draft).toHaveValue('999999');
  await expect(compensation).toHaveValue('true');
  await draft.fill('5');
  await pump.getByRole('button', { name: 'Save schedule' }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Schedule saved · still paused.' }).last()).toBeVisible();
  await expect.poll(async () => (await state(channel.schedule)).attributes.saved_schedule?.daily_ml).toBe(5);
  const saved = await state(channel.schedule);
  expect(saved.state).toBe('off');
  expect(saved.attributes.saved_schedule.daily_ml).toBe(5);
  expect(saved.attributes.compensate).toBe(true);
  await expect(compensation).toHaveCount(0);
  await draft.fill('6');
  await pump.getByRole('button', { name: 'Save schedule' }).click();
  await expect.poll(async () => (await state(channel.schedule)).attributes.saved_schedule?.daily_ml).toBe(6);
  expect((await state(channel.schedule)).attributes.compensate).toBe(true);
  await draft.fill('7');
  await service('chihiros', 'set_channel_active', { device_id: devices.pump.id, channel: 1, compensate: false });
  await expect(pump.getByRole('alert')).toBeVisible();
  await expect(pump.getByRole('button', { name: 'Save schedule' })).toBeDisabled();
  await pump.locator('.draft-actions button').first().click();
  await expect(draft).toHaveValue('6');
  await pump.getByRole('button', { name: 'Monday' }).click();
  await pump.getByRole('button', { name: 'Back' }).click();
  await expect(pump.getByText(/Draft changed/)).toBeVisible();
  await expect(pump.getByRole('switch', { name: /Pump 1 schedule/ })).toBeEnabled();
});

test('active legacy compensation requires confirmation while generic pumps do not', async ({ page }) => {
  const requests = [];
  await page.routeWebSocket('**/api/websocket', (client) => {
    const server = client.connectToServer();
    client.onMessage((data) => {
      for (const msg of [JSON.parse(data.toString())].flat()) {
        if (msg.type === 'call_service' && msg.domain === 'chihiros' && msg.service === 'set_channel_active') requests.push(msg);
      }
      server.send(data);
    });
    server.onMessage((data) => client.send(data));
  });
  for (const device of [devices.pump, devices.generic]) {
    await service('chihiros', 'set_dosing_schedule', {
      device_id: device.id, channel: 2, compensate: false, active: true,
      mode: 'single', daily_ml: 2, points: [{ start: '08:00', ml: 2 }],
    });
  }
  await page.reload();
  const legacy = await card(page, 'Test pump');
  await legacy.getByRole('button', { name: 'Pump 2 settings' }).click();
  const legacySwitch = legacy.getByRole('switch', { name: 'Pump 2 · Interrupt compensation' });
  await legacySwitch.click();
  expect(await confirmDialog(legacy, false)).toContain('may pause remaining scheduled doses');
  expect(requests).toHaveLength(0);
  expect((await state(devices.pump.layout.channels[1].entities.schedule)).attributes.compensate).toBe(false);
  await legacySwitch.click();
  await confirmDialog(legacy, true);
  await expect.poll(() => requests.length).toBe(1);
  expect(requests[0].service_data.confirm_legacy_reprogram).toBe(true);
  await expect(legacySwitch).toHaveAttribute('aria-checked', 'true');

  const generic = await card(page, 'Test generic');
  await generic.getByRole('button', { name: 'Pump 2 settings' }).click();
  const genericSwitch = generic.getByRole('switch', { name: 'Pump 2 · Interrupt compensation' });
  await genericSwitch.click();
  await expect.poll(() => requests.length).toBe(2);
  expect(requests[1].service_data.confirm_legacy_reprogram).toBeUndefined();
  await expect(genericSwitch).toHaveAttribute('aria-checked', 'true');
  await expect(generic.getByRole('dialog')).toHaveCount(0);
});

test('dose delay is editable only by a Home Assistant administrator', async ({ browser, page }) => {
  const pump = await card(page, 'Test pump');
  await pump.getByRole('button', { name: 'Pump 1 settings' }).click();
  await expect(pump.getByRole('switch', { name: 'Dose delay' })).toBeEnabled();

  await service('chihiros', 'set_stirrer_master', { device_id: devices.stirrer.id, master_device_id: devices.pump.id, mirror: false });
  await service('chihiros', 'set_co2_master', { device_id: devices.newCo2.id, master_address: 'FA:CE:C0:00:00:02', delay_minutes: 0, sync_now: false });
  const { user } = await ws({ type: 'config/auth/create', name: 'Aquarist', group_ids: ['system-users'] });
  const credentials = { username: 'aquarist', password: randomUUID() };
  await ws({ type: 'config/auth_provider/homeassistant/create', user_id: user.id, ...credentials });
  const regularPage = await browser.newPage({ storageState: { cookies: [], origins: [] } });
  try {
    await login(regularPage, overview, Object.keys(devices).length, credentials);
    const regularPump = await card(regularPage, 'Test pump');
    await regularPump.getByRole('button', { name: 'Pump 1 settings' }).click();
    await expect(regularPump.getByRole('switch', { name: 'Dose delay' })).toBeDisabled();
    await expect(regularPump.getByText('Only Home Assistant administrators can change dose delay.')).toBeVisible();
    await regularPump.getByRole('button', { name: 'Back', exact: true }).click();

    const regularStirrer = await card(regularPage, 'Test stirrer');
    await regularStirrer.getByRole('button', { name: 'Settings · Test stirrer' }).click();
    await expect(regularStirrer.getByText('Only Home Assistant administrators can change or resync the linked master pump.')).toBeVisible();
    await expect(regularStirrer.getByRole('button', { name: 'Sync now' })).toBeDisabled();
    await expect(regularStirrer.getByRole('button', { name: 'Unlink pump' })).toBeDisabled();
    await regularStirrer.getByRole('button', { name: 'Back', exact: true }).click();

    const regularCo2 = await card(regularPage, 'Test newCo2');
    await regularCo2.getByRole('button', { name: 'Settings · Test newCo2' }).click();
    await expect(regularCo2.getByText('Only Home Assistant administrators can change the linked master light.')).toBeVisible();
    await expect(regularCo2.getByRole('combobox', { name: 'Master light' })).toBeDisabled();
    await expect(regularCo2.getByLabel('Delay offset (min)')).toBeDisabled();
    await expect(regularCo2.getByRole('button', { name: 'Sync now' })).toBeEnabled();
    await expect(regularCo2.getByRole('button', { name: 'Unlink' })).toBeDisabled();
  } finally {
    await regularPage.close();
    await service('chihiros', 'set_stirrer_master', { device_id: devices.stirrer.id });
    await service('chihiros', 'set_co2_master', { device_id: devices.newCo2.id });
  }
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

async function expectToast(page, action, text) {
  const received = page.evaluate((expected) => new Promise((resolve) => {
    const onNotify = (event) => {
      if (event.detail?.message !== expected) return;
      window.removeEventListener('hass-notification', onNotify, true);
      resolve(true);
    };
    window.addEventListener('hass-notification', onNotify, true);
  }), text);
  await action();
  await expect(received).resolves.toBe(true);
  await expect(page.getByRole('status').filter({ hasText: text }).last()).toBeVisible();
}

async function confirmCo2(scope, button, accept = true) {
  await button.click();
  return confirmDialog(scope, accept);
}

test('CO₂ can pause a saved period without applying or dropping an invalid draft', { tag: '@climate' }, async ({ page }) => {
  const co2 = await card(page, 'Test co2');
  const parts = devices.co2.layout.parts;
  await page.clock.setFixedTime(new Date('2026-12-21T16:30:00Z'));
  await service('switch', 'turn_on', { entity_id: parts.co2_schedule });
  await expect(co2.getByRole('switch', { name: /09:00–17:00/, checked: true })).toBeVisible();
  await expect(co2.getByText('Scheduled on until 17:00')).toBeVisible();
  await expect(co2.getByText('30 min left')).toBeVisible();
  const edit = co2.getByRole('button', { name: 'Edit schedule', exact: true });
  await edit.click();
  await expect(co2.getByText('Draft only — save to update the device.')).toBeVisible();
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
  await expect(edit).toBeFocused();
  await expect(co2.getByText('09:00–17:00', { exact: true })).toBeVisible();
  const period = co2.getByRole('switch', { name: /Period 1/ });
  await period.click();
  await expect(period).toHaveAttribute('aria-checked', 'false');
  await expect(period).toBeDisabled();
  expect((await state(parts.co2_schedule)).attributes.periods[0].end).toBe('17:00');

  await edit.click();
  await expect(end).toHaveValue('');
  await expect(period).toHaveAttribute('aria-checked', 'false');
  await end.fill('17:15');
  await expect(save).toBeEnabled();
  await save.click();
  await expect(page.getByRole('status').filter({ hasText: 'Schedule saved.' }).last()).toBeVisible();
  expect((await state(parts.co2_schedule)).attributes.periods[0].end).toBe('17:15');
  expect((await state(parts.co2_schedule)).state).toBe('off');
});

test('rapid heater target edit is committed before switching to Auto', { tag: '@climate' }, async ({ page }) => {
  const heater = await card(page, 'Test heater');
  const parts = devices.heater.layout.parts;
  await expect(heater.getByRole('button', { name: /^Water temperature/ })).toBeVisible();
  await heater.getByRole('button', { name: 'Manual', exact: true }).click();
  const initial = Number((await state(parts.heater_temperature)).state);
  await heater.getByRole('button', { name: 'Raise target temperature' }).click();
  await heater.getByRole('button', { name: 'Auto', exact: true }).click();
  await expect(heater.getByRole('button', { name: 'Raise target temperature' })).toHaveCount(0);
  await expect(heater.getByText(/no saved schedule on record/)).toBeVisible();
  await expect.poll(async () => Number((await state(parts.heater_temperature)).state)).toBeGreaterThan(initial);
  await expect.poll(async () => (await state(parts.heater_mode)).state.toLowerCase()).toBe('auto');
});

test('cancelling a heater schedule clear preserves Manual mode', { tag: '@climate' }, async ({ page }) => {
  const heater = await card(page, 'Test heater');
  const parts = devices.heater.layout.parts;
  await service('select', 'select_option', { entity_id: parts.heater_mode, option: 'manual' });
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
  await expect(clear).toBeVisible();
  await clear.press('Enter');
  expect(await confirmDialog(heater, false)).toContain('Clear the entire stored heater schedule');
  expect((await state(parts.heater_mode)).state).toBe('manual');
});

test('heater Auto uses the last saved program, not the draft or automatic power switch', { tag: '@climate' }, async ({ page }) => {
  const heater = await card(page, 'Test heater');
  const p = devices.heater.layout.parts;
  const settings = heater.getByRole('button', { name: 'Settings · Test heater' });
  const edit = heater.getByRole('button', { name: 'Edit schedule', exact: true });
  const back = heater.getByRole('button', { name: 'Back', exact: true });
  const auto = heater.getByRole('button', { name: 'Auto', exact: true });
  const manual = heater.getByRole('button', { name: 'Manual', exact: true });
  const unit = (await state(p.heater_temperature)).attributes.unit_of_measurement;
  const high = unit === '°F' ? '86' : '30';
  const low = unit === '°F' ? '68' : '20';
  const saved = heater.getByText(`22:00–08:00 · ${high} ${unit}`, { exact: true });
  const chart = heater.getByRole('img', { name: new RegExp(`22:00–08:00 · ${high} ${unit}`) });
  const dirty = heater.getByText(/Selecting Auto does not apply the draft/);

  await manual.click();
  await edit.click();
  // Cover a full day so the simulated heating state is independent of test time.
  for (const [n, start, end] of [[1, '22:00', '08:00'], [2, '08:00', '22:00']]) {
    await heater.getByRole('button', { name: 'Add period' }).click();
    await heater.getByLabel(`Period ${n} · Start`).fill(start);
    await heater.getByLabel(`Period ${n} · End`).fill(end);
    await heater.getByLabel(`Period ${n} · Temp`).fill(high);
  }
  await expect(dirty).toBeVisible();
  const save = heater.getByRole('button', { name: 'Save and enable Auto' });
  await heater.getByLabel('Period 2 · End').fill('23:00');
  await expect(save).toBeDisabled();
  await expect(heater.getByRole('alert')).toHaveText(['Overlapping periods', 'Overlapping periods']);
  expect((await state(p.heater_mode)).state).toBe('manual');
  await heater.getByLabel('Period 2 · End').fill('22:00');
  await save.click();
  await expect(saved).toBeVisible();
  await expect(dirty).toHaveCount(0);
  await heater.getByLabel('Period 1 · Temp').fill(low);
  await heater.getByLabel('Period 2 · Temp').fill(low);
  await expect(dirty).toBeVisible();
  await heater.getByRole('button', { name: 'Discard draft' }).click();
  await expect(dirty).toHaveCount(0);
  await expect(heater.getByLabel('Period 1 · Temp')).toHaveValue(high);
  await heater.getByLabel('Period 1 · Temp').fill(low);
  await heater.getByLabel('Period 2 · Temp').fill(low);
  await expect(dirty).toBeVisible();
  await back.click();
  await expect(edit).toBeFocused();
  await settings.click();
  await expect(edit).toHaveCount(0);
  const power = heater.getByRole('switch', { name: /Automatic power increase/ });
  await power.click();
  await expect(power).toHaveAttribute('aria-checked', 'true');
  await back.click();
  await expect(auto).toHaveAttribute('aria-pressed', 'true');
  await expect(chart).toBeVisible();
  await expect(dirty).toBeVisible();
  await expect(edit).toBeVisible();
  await expect(heater.getByText('Heating · Power: 30 W', { exact: true })).toBeVisible();
  await expect(chart.getByText(`${high} ${unit}`, { exact: true })).toBeVisible();
  await expect(heater.getByText(/^Next:/)).toHaveCount(0);

  await manual.click();
  await expect(heater.getByRole('button', { name: 'Raise target temperature' })).toBeVisible();
  await expect(chart).toHaveCount(0);
  await expect(edit).toBeVisible();
  await auto.click();
  await expect(chart).toBeVisible();
  await expect(dirty).toBeVisible();
  await expect.poll(async () => (await state(p.heater_measured_power_watts)).state).toBe('30');

  await edit.click();
  await heater.getByRole('button', { name: 'Remove period 1' }).click();
  await heater.getByRole('button', { name: 'Remove period 1' }).click();
  await heater.getByRole('button', { name: 'Clear schedule and select Auto' }).click();
  await confirmDialog(heater, true);
  await expect(heater.getByText(/last cleared the schedule/)).toBeVisible();
  await back.click();
  await expect(auto).toHaveAttribute('aria-pressed', 'true');
  await expect(heater.getByText('Not heating')).toBeVisible();
  await expect(dirty).toHaveCount(0);
});

test('heater chart separates gaps and follows overnight targets on a narrow card', { tag: '@climate' }, async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 900 });
  const heater = await card(page, 'Test heater');
  const program = (periods) => service('chihiros', 'set_heater_schedule', { device_id: devices.heater.id, periods });
  await page.clock.setFixedTime(new Date('2026-12-21T11:00:00Z'));
  try {
    await program([
      { start: '22:00', end: '08:00', temperature_c: 24 },
      { start: '12:00', end: '12:30', temperature_c: 25 },
    ]);
    const chart = heater.getByRole('img', { name: /22:00–08:00.*Now: 11:00/ });
    await expect(chart).toBeVisible();
    await expect(heater.getByText('Next: 12:00')).toBeVisible();
    await expect(heater.getByText(/12:00–12:30 ·/)).toBeVisible();
    await expect(chart.locator('.schedule-now i')).toHaveCount(0);
    await expect(chart.locator('.setpoint')).toHaveCount(3);
    const surface = heater.locator('ha-card');
    expect(await surface.evaluate((el) => el.scrollWidth - el.clientWidth)).toBe(0);
    await page.clock.setFixedTime(new Date('2026-12-21T23:30:00Z'));
    await page.reload();
    await expect(heater.getByText('Next: 08:00')).toBeVisible();
    await expect(heater.getByRole('img', { name: /Now: 23:30/ }).locator('.schedule-now i')).toBeVisible();
  } finally {
    await program([]);
  }
});

test('confirmation fits a narrow screen and doses the displayed amount even if another client changes it', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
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
  const box = await dialog.boundingBox();
  expect(box.x).toBeGreaterThanOrEqual(16);
  expect(box.x + box.width).toBeLessThanOrEqual(304);
  const cancel = await dialog.getByRole('button', { name: 'Cancel' }).boundingBox();
  const send = await dialog.getByRole('button', { name: /^Dose now/ }).boundingBox();
  expect(send.y).toBeGreaterThanOrEqual(cancel.y + cancel.height);
  await service('number', 'set_value', { entity_id: channel.dose_volume, value: 8 });
  await dialog.locator('.actions button').nth(1).click();
  await expect(dialog).toBeHidden();
  const mlPerFluidOunce = 29.5735295625;
  await expect.poll(async () => (Number((await state(channel.dosed_today)).state) - Number(before.state)) * mlPerFluidOunce)
    .toBeCloseTo(2.5, 1);
  await expect(pump.getByText('Today: 0.0845 fl. oz.')).toBeVisible();
});

test('a lost dose acknowledgement tells the operator to check the pump without resending', async ({ page }) => {
  // Forward real HA traffic, but lose the first dose acknowledgment after HA executes it.
  let dropped = false;
  let doseRequests = 0;
  await page.routeWebSocket('**/api/websocket', (client) => {
    const server = client.connectToServer();
    let doseId;
    client.onMessage((data) => {
      for (const msg of [JSON.parse(data.toString())].flat()) {
        if (msg.type === 'call_service' && msg.domain === 'chihiros' && msg.service === 'dose_ml') {
          doseId = msg.id;
          doseRequests++;
        }
      }
      server.send(data);
    });
    server.onMessage((data) => {
      // HA can batch result and state messages in one WebSocket frame.
      const messages = [JSON.parse(data.toString())].flat();
      if (!dropped && doseId !== undefined &&
          messages.some((msg) => msg.id === doseId && msg.type === 'result' && msg.success)) {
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
  await pump.getByRole('button', { name: 'Dose now · 2.5 mL · Test generic · Pump 1', exact: true }).click();
  await confirmDialog(pump, true);
  await expect(pump.getByRole('alert')).toHaveText('Dose not confirmed. Check the pump before dosing again.');
  await expect(pump.getByRole('button', { name: /retry/i })).toHaveCount(0);
  await expect.poll(async () => (Number((await state(channel.dosed_today)).state) - before) * 29.5735295625).toBeCloseTo(2.5, 1);
  expect(doseRequests).toBe(1);
});

test('stirrer reports both channel commands rather than motor motion', async ({ page }) => {
  const stirrer = await card(page, 'Test stirrer');
  await stirrer.getByRole('button', { name: 'Settings · Test stirrer' }).click();
  const pair = stirrer.getByRole('group', { name: 'Channel 1', exact: true });
  const { speed, pre_run } = devices.stirrer.layout.channels[0].entities;
  await pair.getByLabel('Speed').fill('12');
  await pair.getByLabel('Pre-run').fill('0');
  expect((await state(speed)).state).toBe('unknown');
  await pair.getByRole('button', { name: 'Apply both' }).click();
  await expect.poll(async () => Number((await state(speed)).state)).toBe(12);
  await expect(field(stirrer, pre_run)).toBeVisible();
  await stirrer.getByRole('button', { name: 'Back', exact: true }).click();
  const first = stirrer.getByRole('switch', { name: /Channel 1/ });
  await expect(stirrer.getByText('Last command: Off', { exact: true })).toHaveCount(2);
  await expect(stirrer.getByRole('slider', { name: 'Channel 1 Set speed' })).toBeVisible();
  await first.click();
  await expect(stirrer.getByText('Last command: On', { exact: true })).toBeVisible();
  await expect(stirrer.getByRole('slider', { name: 'Channel 1 Speed' })).toBeVisible();
  await expect(stirrer.getByText('Last command: Off', { exact: true })).toBeVisible();
  await first.click();
  await expect(first).toHaveAttribute('aria-checked', 'false');
});

test('stirrer controls follow an entity registry rename without reloading the page', async ({ page }) => {
  const stirrer = await card(page, 'Test stirrer');
  const id = devices.stirrer.layout.channels[0].entities.switch;
  const renamed = `${id}_card_rename`;
  let lookups = 0;
  page.on('websocket', (socket) => socket.on('framesent', ({ payload }) => {
    for (const msg of [JSON.parse(payload.toString())].flat()) {
      if (msg.type === 'config/entity_registry/get' && msg.entity_id === renamed) lookups++;
    }
  }));
  await page.reload();
  await expect(page.locator('chihiros-card h2')).toHaveCount(Object.keys(devices).length);
  const control = stirrer.getByRole('switch', { name: /Channel 1/ });
  await expect(control).toBeVisible();
  await ws({ type: 'config/entity_registry/update', entity_id: id, new_entity_id: renamed });
  try {
    await expect.poll(async () => (await ws({
      type: 'chihiros/device_entities', device_id: devices.stirrer.id,
    })).channels[0].entities.switch).toBe(renamed);
    await expect.poll(async () => (await request('/api/states')).some((item) => item.entity_id === renamed)).toBe(true);
    await service('switch', 'turn_on', { entity_id: renamed });
    await expect(control).toHaveAttribute('aria-checked', 'true');
    await control.click();
    await expect.poll(async () => (await state(renamed)).state).toBe('off');
    expect(lookups).toBe(1);
  } finally {
    await ws({ type: 'config/entity_registry/update', entity_id: renamed, new_entity_id: id });
  }
});

test('linked stirrer follows liquid names without overwriting local channel names', async ({ page }) => {
  const stirrer = await card(page, 'Test stirrer');
  const device_id = devices.stirrer.id;
  const pump = devices.generic;
  const [first, second] = pump.layout.channels.map((ch) => ch.entities.liquid);
  const [local, other] = devices.stirrer.layout.channels.map((ch) => ch.entities.name);
  const set = (entity_id, value) => service('text', 'set_value', { entity_id, value });
  const titles = stirrer.locator('article .switchrow strong');
  const reload = () => request(`/api/config/config_entries/entry/${pump.entry}/reload`, {});
  const disable = (disabled_by) => ws({ type: 'config/entity_registry/update', entity_id: first, disabled_by });
  try {
    await set(first, 'Macros');
    await set(second, 'Micros');
    await set(other, 'Mix B');
    await service('chihiros', 'set_stirrer_master', { device_id, master_device_id: pump.id, mirror: false });
    await expect(titles).toHaveText(['Macros', 'Mix B']);
    await set(first, 'Iron');
    await expect(titles).toHaveText(['Iron', 'Mix B']);
    await stirrer.getByRole('button', { name: 'Settings · Test stirrer' }).click();
    await expect(field(stirrer, local)).toHaveValue('');
    await expect(field(stirrer, local)).toHaveAttribute('placeholder', 'Iron');
    await field(stirrer, other).fill('');
    await field(stirrer, other).blur();
    await expect(field(stirrer, other)).toHaveAttribute('placeholder', 'Micros');
    await stirrer.getByRole('button', { name: 'Back', exact: true }).click();
    await expect(titles).toHaveText(['Iron', 'Micros']);
    await set(second, '');
    await expect(titles).toHaveText(['Iron', 'Channel 2']);
    try {
      await disable('user');
      await reload();
      await expect(titles).toHaveText(['Channel 1', 'Channel 2']);
    } finally {
      await disable(null);
      await reload();
    }
    await set(first, 'Trace');
    await set(other, 'Mix B');
    await expect(titles).toHaveText(['Trace', 'Mix B']);
    await service('chihiros', 'set_stirrer_master', { device_id });
    await expect(titles).toHaveText(['Channel 1', 'Mix B']);
  } finally {
    await service('chihiros', 'set_stirrer_master', { device_id });
    for (const id of [first, second, other]) await set(id, '');
  }
});

test('linking a pump replaces standalone stirrer controls without a page reload', async ({ page }) => {
  // HA coalesces registry updates for 30 seconds before reloading the entry.
  test.setTimeout(60_000);
  const stirrer = await card(page, 'Test stirrer');
  const device_id = devices.stirrer.id;
  expect((await ws({ type: 'chihiros/device_entities', device_id })).linked).toBe(false);
  const settings = stirrer.getByRole('button', { name: 'Settings · Test stirrer' });
  const back = stirrer.getByRole('button', { name: 'Back', exact: true });
  const timeline = stirrer.getByRole('img', { name: /08:15 · 1 min/ });
  await configureStirrer(1);
  await service('chihiros', 'set_stir_schedule', {
    device_id, channel: 1, active: true, points: [{ start: '08:15', seconds: 60 }],
  });
  await expect(timeline).toBeVisible();
  await settings.click();
  const start = stirrer.getByLabel('Start time');
  const editTimers = stirrer.getByRole('button', { name: /Edit channel timers/ });
  const preRun = devices.stirrer.layout.channels[0].entities.pre_run;
  await expect(field(stirrer, preRun)).toBeVisible();
  await expect(editTimers).toHaveCount(0);
  const masterPump = stirrer.getByRole('combobox', { name: 'Master pump' });
  await expect(masterPump).toBeHidden();
  await stirrer.getByText('Pump linking', { exact: true }).click();
  await masterPump.selectOption('FA:CE:C0:00:00:04');
  await stirrer.getByRole('button', { name: 'Link pump', exact: true }).click();
  try {
    await expect(stirrer.getByText(/Edit the schedule on the linked pump\./)).toBeVisible();
    await expect.poll(async () => (await ws({ type: 'chihiros/device_entities', device_id })).linked).toBe(true);
    await expect(editTimers).toHaveCount(0);
    await service('chihiros', 'set_dosing_schedule', {
      device_id: devices.pump.id, channel: 2, compensate: false, mode: 'timer', daily_ml: 1, active: false,
      points: [{ start: '10:15', ml: 1 }],
    });
    await stirrer.getByRole('button', { name: 'Sync now', exact: true }).click();
    await expect(page.getByRole('status').filter({ hasText: 'Stirrer channels synced from linked pump.' }).last()).toBeVisible();
    await expect(field(stirrer, preRun)).toBeEnabled({ timeout: 45_000 });
    await field(stirrer, preRun).fill('45');
    await field(stirrer, preRun).blur();
    await expect.poll(async () => Number((await state(preRun)).state)).toBe(45);
    await back.click();
    await expect(stirrer.getByText(/Linked pump:/)).toBeVisible();
    await expect(timeline).toHaveCount(0);
    await expect(editTimers).toHaveCount(0);
    await settings.click();
    await stirrer.getByRole('button', { name: 'Unlink pump', exact: true }).click();
    await confirmDialog(stirrer, true);
    await back.click();
    await editTimers.first().click();
    await expect(start).toHaveValue('08:15');
    await back.click();
    await expect(editTimers.first()).toBeFocused();
    await expect(timeline).toBeVisible();
  } finally {
    await service('chihiros', 'set_stirrer_master', { device_id });
  }
});

test('lamp master dimmer preserves the RGBW mix and only RGB offers color temperature', { tag: '@lighting' }, async ({ page }) => {
  const wrgb = await card(page, 'Test wrgb');
  const rgb = await card(page, 'Test rgb');
  const [wrgbLight] = devices.wrgb.layout.lights;
  const [rgbLight] = devices.rgb.layout.lights;
  await service('light', 'turn_on', { entity_id: wrgbLight, brightness: 128, rgbw_color: [255, 128, 64, 32] });

  const master = wrgb.getByRole('slider', { name: 'Master brightness' });
  await expect(master).toHaveValue('50');
  await master.press('End');
  await expect.poll(async () => (await state(wrgbLight)).attributes.brightness).toBe(255);
  expect((await state(wrgbLight)).attributes.rgbw_color).toEqual([255, 128, 64, 32]);
  await expect(wrgb.getByRole('slider', { name: 'Color temperature' })).toHaveCount(0);
  await service('light', 'turn_on', { entity_id: wrgbLight, brightness: 255, rgbw_color: [255, 255, 255, 255] });
  await expect(wrgb.getByText('74 W', { exact: true })).toBeVisible();
  await expect(wrgb.locator('.power-meter .track i')).toHaveAttribute('style', 'width:100%');
  await expect(master).toBeEnabled();
  await master.press('Home');
  await expect.poll(async () => (await state(wrgbLight)).state).toBe('off');
  await expect(wrgb.getByText('0 W', { exact: true })).toBeVisible();

  await service('light', 'turn_on', { entity_id: rgbLight, brightness: 128, rgb_color: [10, 255, 40] });
  const cct = rgb.getByRole('slider', { name: 'Color temperature' });
  await expect(cct).toHaveAttribute('aria-valuetext', 'Custom mix');
  await cct.press('Home');
  await expect(cct).toHaveAttribute('aria-valuetext', '3000 K');
  await expect.poll(async () => (await state(rgbLight)).attributes.rgb_color[0]).toBe(255);
  expect((await state(rgbLight)).attributes.brightness).toBe(128);
  await expect(cct).toBeEnabled();
  await cct.press('End');
  await expect(cct).toHaveAttribute('aria-valuetext', '13000 K');
  await expect.poll(async () => (await state(rgbLight)).attributes.rgb_color[2]).toBe(255);
  expect((await state(rgbLight)).attributes.brightness).toBe(128);
});

test('lamp color presets preserve brightness and only appear on profiled lamps', { tag: '@lighting' }, async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const wrgb = await card(page, 'Test wrgb');
  const rgb = await card(page, 'Test rgb');
  const x300 = await card(page, 'Test x300');
  const [entity_id] = devices.wrgb.layout.lights;
  await service('switch', 'turn_off', { entity_id: devices.wrgb.layout.parts.auto_mode });
  await service('switch', 'turn_off', { entity_id: devices.rgb.layout.parts.auto_mode });
  await service('switch', 'turn_off', { entity_id: devices.x300.layout.parts.auto_mode });

  for (const lamp of [rgb, x300]) {
    await expect(lamp.getByRole('slider', { name: 'Master brightness' })).toBeVisible();
    await expect(lamp.getByText('Color presets', { exact: true })).toHaveCount(0);
  }
  const shrimp = wrgb.getByRole('button', { name: 'Shrimp', exact: true });
  const master = wrgb.getByRole('slider', { name: 'Master brightness' });
  const presets = wrgb.getByText('Color presets', { exact: true });
  await expect(master).toBeVisible();
  await expect(shrimp).toBeHidden();
  await presets.press('Enter');
  await service('light', 'turn_off', { entity_id });
  await expect(shrimp).toBeDisabled();
  await expect(wrgb.getByRole('button', { name: 'All channels', exact: true })).toHaveCount(0);

  for (const [brightness, rgbw_color, expected, percent] of [
    [127, [255, 128, 64, 32], 127, '50'],
    [1, [255, 128, 64, 32], 1, '0'],
    [200, [128, 64, 32, 16], 100, '39'],
  ]) {
    await service('light', 'turn_on', { entity_id, brightness, rgbw_color });
    await expect(master).toHaveValue(percent);
    await shrimp.click();
    await expect.poll(async () => (await state(entity_id)).attributes).toMatchObject({
      brightness: expected, rgbw_color: [222, 163, 255, 125],
    });
    await expect(master).toHaveValue(percent);
  }
  await presets.press('Enter');
  await expect(shrimp).toBeHidden();
  await presets.press('Enter');
  await expect(shrimp).toBeVisible();
});

async function lightField(lamp, name, value, period = 1) {
  const input = lamp.getByLabel(`Period ${period} · ${name}`, { exact: true });
  await input.fill(String(value));
  await input.blur();
}

test('pump draft stays separate from channel settings and keyboard focus returns to each entry point', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  const pump = await card(page, 'Test pump');
  const settings = pump.getByRole('button', { name: 'Pump 2 settings' });
  const back = pump.getByRole('button', { name: 'Back', exact: true });
  const discard = pump.getByRole('button', { name: 'Discard draft', exact: true });
  const monday = pump.getByRole('button', { name: 'Monday', exact: true });
  const tuesday = pump.getByRole('button', { name: 'Tuesday', exact: true });
  const draft = pump.getByRole('status').filter({ hasText: /Unsaved schedule changes/ });
  const maintenance = pump.getByRole('region', { name: 'Maintenance' });
  const before = (await state(devices.pump.layout.channels[1].entities.schedule)).attributes.saved_schedule;
  const direct = pump.getByRole('button', { name: 'Edit schedule · Pump 2', exact: true });
  await direct.press('Enter');
  await expect(back).toBeFocused();
  await expect(pump.getByRole('button', { name: 'Resend schedule' })).toBeVisible();
  await back.press('Enter');
  await expect(direct).toBeFocused();
  await settings.press('Enter');
  await expect(back).toBeFocused();
  await expect(pump.getByRole('button', { name: 'Save schedule', exact: true })).toHaveCount(0);
  await maintenance.getByRole('button', { name: 'Reset channel', exact: true }).click();
  await confirmDialog(pump, false);
  await maintenance.getByRole('button', { name: 'Reset lifetime total', exact: true }).click();
  await confirmDialog(pump, false);
  await expect(pump.getByRole('button', { name: /Edit schedule/ })).toHaveCount(0);
  await back.press('Enter');
  await expect(settings).toBeFocused();
  await direct.press('Enter');
  await expect(back).toBeFocused();
  await expect(maintenance).toHaveCount(0);
  expect((await monday.boundingBox()).width).toBeGreaterThanOrEqual(44);
  await monday.press('ArrowRight');
  await expect(tuesday).toBeFocused();
  await tuesday.press('Home');
  await expect(monday).toBeFocused();
  await expect(discard).toBeDisabled();
  const day = await monday.getAttribute('aria-pressed') === 'false' ? monday : tuesday;
  const wasSelected = await day.getAttribute('aria-pressed');
  await day.click();
  await expect(day).not.toHaveAttribute('aria-pressed', wasSelected);
  await expect(draft).toBeInViewport();
  await back.press('Enter');
  await expect(direct).toBeFocused();
  await direct.press('Enter');
  await expect(day).not.toHaveAttribute('aria-pressed', wasSelected);
  await discard.click();
  await expect(day).toHaveAttribute('aria-pressed', wasSelected);
  expect((await state(devices.pump.layout.channels[1].entities.schedule)).attributes.saved_schedule).toEqual(before);
  await back.press('Enter');
  await expect(direct).toBeFocused();
});

test('light editor rejects overnight drafts and keeps keyboard focus in the card', { tag: '@lighting' }, async ({ page }) => {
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
  await settings.click();
  await expect(edit).toHaveCount(0);
  await back.press('Enter');
  await expect(settings).toBeFocused();
  await edit.press('Enter');
  await expect(back).toBeFocused();
  const replace = fan.getByRole('button', { name: 'Save and enable schedule' });
  await lightField(fan, 'Start', '10:00');
  await lightField(fan, 'End', '08:00');
  await expect(replace).toBeDisabled();
  await expect(fan.getByRole('button', { name: 'Discard draft' })).toBeVisible();
  await lightField(fan, 'End', '10:00');
  await expect(replace).toBeDisabled();
  await lightField(fan, 'End', '00:00');
  await expect(replace).toBeEnabled();
  await back.press('Enter');
  await expect(edit).toBeVisible();
  await expect(edit).toBeFocused();
  expect((await state(parts.auto_mode)).state).toBe('off');
});

test('VIVID III requires both fan temperatures before applying them', { tag: '@lighting' }, async ({ page }) => {
  const lamp = await card(page, 'Test fan');
  await lamp.getByRole('button', { name: 'Settings · Test fan' }).click();
  const stop = lamp.getByRole('spinbutton', { name: /Fan stop temperature/ });
  const start = lamp.getByRole('spinbutton', { name: /Fan start temperature/ });
  const apply = lamp.getByRole('button', { name: 'Apply temperatures' });
  await expect(stop).toHaveValue('');
  await expect(start).toHaveValue('');
  await stop.fill('95');
  await expect(apply).toBeDisabled();
  await start.fill('96.8');
  await expect(apply).toBeDisabled();
  await start.fill('104');
  await apply.click();
  await expect(page.getByRole('status').filter({ hasText: 'Fan temperatures saved.' }).last()).toBeVisible();
  await expect(start).toHaveValue('104');
  await expect(stop).toHaveValue('95');
});

test('VIVID III manual fan panel preserves lamp controls and displays Fahrenheit telemetry', { tag: '@lighting' }, async ({ page }) => {
  const fan = await card(page, 'Test fan');
  await service('switch', 'turn_off', { entity_id: devices.fan.layout.parts.auto_mode });
  await service('light', 'turn_on', { entity_id: devices.fan.layout.lights[0], brightness: 127 });
  await service('fan', 'set_percentage', { entity_id: devices.fan.layout.parts.fan, percentage: 50 });
  const disclosure = fan.locator('summary').filter({ hasText: /^Fan/ });
  await expect(fan.getByRole('slider', { name: 'Master brightness' })).toBeVisible();
  const presets = fan.getByText('Color presets', { exact: true });
  const nature = fan.getByRole('button', { name: 'Nature', exact: true });
  await expect(nature).toBeHidden();
  await presets.press('Enter');
  await expect(nature).toBeVisible();
  await presets.press('Enter');
  const fanPower = await state(devices.fan.layout.parts.estimated_power);
  await expect(fan.getByText(/^\d+ W$/)).toBeVisible();
  await expect(fan.locator('.power-meter .track i')).toHaveCount(1);
  const temporary = fan.getByRole('button', { name: /^Temporary light ·/ });
  await expect(temporary).toBeVisible();
  await expect(disclosure).toContainText('50%');
  await disclosure.press('Enter');
  await expect(fan.getByRole('slider', { name: 'Master brightness' })).toBeVisible();
  await expect(temporary).toBeVisible();
  await expect.poll(async () => (await state(devices.fan.layout.parts.fan_temperature_celsius)).state).not.toBe('unknown');
  const temperature = await state(devices.fan.layout.parts.fan_temperature_celsius);
  expect(temperature.attributes.unit_of_measurement).toBe('°F');
  const displayed = new Intl.NumberFormat('en', { maximumFractionDigits: 1 }).format(Number(temperature.state));
  await expect(fan.getByText(`${displayed} °F`, { exact: false })).toBeVisible();
  await fan.getByRole('button', { name: 'Fan Auto', exact: true }).click();
  await expect.poll(async () => (await state(devices.fan.layout.parts.fan)).attributes.preset_mode).toBe('Auto');
  await fan.getByRole('button', { name: 'Fan Manual', exact: true }).click();
  await expect.poll(async () => (await state(devices.fan.layout.parts.fan)).attributes.preset_mode).toBe('Manual');
  const speed = fan.getByRole('slider', { name: 'Manual fan speed' });
  await speed.press('Home');
  await expect.poll(async () => (await state(devices.fan.layout.parts.fan)).attributes.percentage).toBe(0);
  await speed.press('End');
  await expect.poll(async () => (await state(devices.fan.layout.parts.fan)).attributes.percentage).toBe(100);
  await disclosure.click();
  await expect(speed).toBeHidden();
  await expect(disclosure).toContainText('100%');
  const master = fan.getByRole('slider', { name: 'Master brightness' });
  await expect(master).toBeVisible();
  await expect(temporary).toBeVisible();
  await page.setViewportSize({ width: 320, height: 720 });
  const label = await fan.getByText('Master', { exact: true }).boundingBox();
  const slider = await master.boundingBox();
  expect(label.x + label.width).toBeLessThanOrEqual(slider.x);
  expect(label.y + label.height / 2).toBeCloseTo(slider.y + slider.height / 2, 0);
});

test('temporary light distinguishes manual settings from current output', { tag: '@lighting' }, async ({ page }) => {
  const lamp = await card(page, 'Test fan');
  const parts = devices.fan.layout.parts;
  await service('light', 'turn_off', { entity_id: parts.rgbw });
  await lamp.getByRole('button', { name: /Temporary light · 15 min/ }).click();
  await expect(lamp.getByText(/min remaining/)).toBeVisible();
  await expect(lamp.getByText(/Restores the previous manual levels/)).toBeVisible();
  await expect(lamp.getByText(/min remaining · 50%/)).toBeVisible();
  await expect(lamp.getByRole('slider')).toHaveCount(0);
  await expect(lamp.getByRole('switch', { name: 'Test fan · Lamp', exact: true })).toHaveCount(0);
  await lamp.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  await expect(lamp.getByRole('button', { name: 'Save and enable schedule' })).toBeVisible();
  await lamp.getByRole('button', { name: 'Back', exact: true }).click();
  await expect(lamp.getByText(/unsaved draft changes/)).toHaveCount(0);
  await lamp.getByRole('button', { name: 'End temporary light' }).click();
  await expect.poll(async () => (await state(parts.light_temporary_light)).state).toBe('off');
  expect((await state(parts.rgbw)).state).toBe('off');
});

test('light schedule separates weekday RGBW levels, active schedule and later draft changes', { tag: '@lighting' }, async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.clock.install({ time: new Date('2026-12-21T09:00:00Z') }); // Monday; weekend levels start collapsed.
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
  const sunrise = lamp.getByRole('slider', { name: 'Period 1 · Sunrise ends' });
  const sunset = lamp.getByRole('slider', { name: 'Period 1 · Sunset starts' });
  await sunrise.press('ArrowRight');
  await expect(sunset).toHaveValue('31');
  await expect(lamp.getByText('Sunrise 08:00–08:31 · Sunset 09:29–10:00')).toBeVisible();
  await sunset.press('Home');
  await expect(sunrise).toHaveValue('0');
  await lightField(lamp, 'Ramp (min)', 30);
  await lightField(lamp, 'Red (%)', 130);
  await expect(save).toBeEnabled();
  await lightField(lamp, 'Red (%)', 131);
  await expect(save).toBeDisabled();
  for (const [name, level] of Object.entries({ Red: 75, Blue: 62, White: 30 })) {
    await lightField(lamp, `${name} (%)`, level);
  }
  await expect(save).toBeEnabled();
  const green = lamp.getByLabel('Period 1 · Green (%)', { exact: true });
  const lines = lamp.locator('.ramp-graph polyline');
  await green.fill('75');
  const redLine = lamp.locator('.ramp-graph [data-channel="red"] polyline');
  const greenLine = lamp.locator('.ramp-graph [data-channel="green"] polyline');
  await expect(greenLine).toHaveAttribute('stroke-dasharray', /.+/);
  expect(await greenLine.getAttribute('stroke-dashoffset')).not.toBe(await redLine.getAttribute('stroke-dashoffset'));
  await green.fill('40');
  await expect(greenLine).not.toHaveAttribute('stroke-dasharray');
  const maximum = parseInt(await lamp.locator('.ramp-tick').first().textContent(), 10);
  const heights = await lines.evaluateAll((items, max) => items.map((line) => [
    line.parentElement.dataset.channel, Math.round((100 - line.points[1].y) * max / 100),
  ]), maximum);
  expect(Object.fromEntries(heights)).toEqual({ red: 75, green: 40, blue: 62, white: 30 });
  await page.clock.fastForward(60_000);
  await expect(green).toHaveValue('40');
  await green.blur();
  await lamp.getByRole('button', { name: 'Add period' }).click();
  await expect(save).toBeDisabled();
  const saturday = lamp.getByRole('button', { name: 'Period 2 · Saturday' });
  await expect(saturday).toHaveAccessibleDescription('Assigned to Period 1');
  await page.setViewportSize({ width: 320, height: 844 });
  expect((await saturday.boundingBox()).width).toBeGreaterThanOrEqual(44);
  await saturday.click();
  await expect(lamp.getByRole('button', { name: 'Period 1 · Saturday' })).toHaveAccessibleDescription('Assigned to Period 2');
  await expect(lamp.getByRole('status').filter({ hasText: 'Saturday moved from Period 1 to Period 2.' })).toBeVisible();
  await lamp.getByRole('button', { name: 'Period 2 · Sunday' }).click();
  await expect(lamp.getByRole('button', { name: 'Period 1 · Sunday' })).toHaveAttribute('aria-pressed', 'false');
  await lightField(lamp, 'End', '19:30', 2);
  await lightField(lamp, 'Blue (%)', 90, 2);
  await expect(save).toBeEnabled();
  await save.click();
  await expect(page.getByRole('status').filter({ hasText: 'Schedule saved.' }).last()).toBeVisible();
  const savedLevels = lamp.getByText('Red 75% · Green 40% · Blue 90% · White 30%', { exact: true });
  await expect(lamp.getByText('Mon–Fri · 08:00–10:00', { exact: true })).toBeVisible();
  await expect(savedLevels).toBeHidden();
  const weekend = lamp.locator('.light-plan summary').filter({ hasText: 'Sat, Sun' });
  await weekend.click();
  await expect(savedLevels).toBeVisible();
  const saved = (await state(p.auto_mode)).attributes.saved_periods;
  expect(saved[0].brightness).toEqual({ red: 75, green: 40, blue: 62, white: 30 });
  expect(saved[1].weekdays).toEqual(['saturday', 'sunday']);
  expect(saved[1].brightness.blue).toBe(90);
  await lamp.locator('summary').filter({ hasText: 'Period 2' }).click();
  await lightField(lamp, 'Blue (%)', 10, 2);
  await expect(lamp.getByRole('button', { name: 'Discard draft', exact: true })).toBeVisible();
  await expect(savedLevels).toBeVisible();
  await back.click();
  await expect(lamp.getByText(/unsaved draft changes/)).toBeVisible();
  await settings.click();
  await expect(acclim).toBeEnabled();
  await acclim.click();
  await expect(lamp.getByText(/50% of scheduled levels/)).toBeVisible();
  await acclim.click();
  await expect(acclim).toHaveAttribute('aria-checked', 'false');
  await expect(lamp.getByText('Fan mode and speed changes apply immediately.')).toBeVisible();
  await expect(lamp.getByText('Stop and start temperatures are sent together when you apply them.')).toBeVisible();
  const protection = lamp.getByRole('switch', { name: /Temperature protection/i });
  const protectionBefore = (await state(p.temp_protect)).state;
  await protection.click();
  await expect.poll(async () => (await state(p.temp_protect)).state).toBe(protectionBefore === 'on' ? 'off' : 'on');
  expect((await state(p.auto_mode)).attributes.saved_periods).toEqual(saved);
  await back.click();
  await expect(savedLevels).toBeHidden();
  await weekend.click();
  await expect(savedLevels).toBeVisible();
  await expect(lamp.getByRole('slider')).toHaveCount(0);
  await manual.click();
  await expect(lamp.getByRole('slider', { name: 'Master brightness' })).toBeVisible();
  await expect(lamp.getByRole('slider', { name: 'Test fan · Red brightness', exact: true })).toBeVisible();
  await schedule.click();
  await weekend.click();
  await expect(savedLevels).toBeVisible();
  await lamp.getByRole('button', { name: /Temporary light · 15 min · 50%/ }).click();
  await expect(lamp.getByText(/Resumes the schedule/)).toBeVisible();
  await lamp.getByRole('button', { name: 'End temporary light' }).click();
  await expect(schedule).toHaveAttribute('aria-pressed', 'true');
  await edit.click();
  await lamp.locator('summary').filter({ hasText: 'Period 2' }).click();
  await expect(lamp.getByLabel('Period 2 · Blue (%)')).toHaveValue('10');
  await lamp.getByRole('button', { name: 'Remove period 2' }).click();
  await expect(lamp.getByLabel('Period 2 · Blue (%)')).toHaveCount(0);
  expect((await state(p.auto_mode)).attributes.saved_periods).toEqual(saved);
  await lamp.getByRole('button', { name: 'Discard draft' }).click();
  await expect(lamp.getByLabel('Period 2 · Blue (%)')).toHaveValue('90');
  await expect(lamp.getByRole('button', { name: 'Discard draft' })).toHaveCount(0);
});

test('lamp schedule tabs separate modes and edit the curve locally', { tag: '@lighting' }, async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-12-21T08:00:00Z'));
  await page.reload();
  await page.setViewportSize({ width: 320, height: 840 });
  const lamp = await card(page, 'Test fan');
  const p = devices.fan.layout.parts;
  const scene = { device_id: devices.fan.id, periods: [{ start: '08:00', end: '17:00', brightness: 70 }] };
  await service('chihiros', 'set_schedule', scene);
  const sceneSeries = lamp.locator('.daylight-series').first();
  await expect(sceneSeries.locator('.daylight-now-dot')).toBeVisible();
  const scenePoints = (await sceneSeries.locator('polyline').getAttribute('points')).trim().split(/\s+/);
  await expect(sceneSeries.locator('.daylight-now-dot')).toHaveAttribute('cy', scenePoints[2].split(',')[1]);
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
  const chart = lamp.getByRole('slider', { name: 'Draft curve: time and brightness' });
  const time = lamp.getByRole('textbox', { name: 'Time', exact: true });
  const red = lamp.getByRole('slider', { name: 'Red', exact: true });
  const save = lamp.getByRole('button', { name: 'Save and enable curve' });
  const add = lamp.getByRole('button', { name: 'Add point', exact: true });
  const remove = lamp.getByRole('button', { name: 'Remove point', exact: true });
  await expect(chart).toBeVisible();
  const curve = lamp.getByRole('tabpanel', { name: 'Custom curve' });
  await expect(curve.getByRole('slider')).toHaveCount(5);
  await expect(chart).toHaveAttribute('aria-valuetext', /^\d\d:\d\d$/);
  await expect(lamp.getByText(/Use arrow keys to move through time/)).toBeVisible();
  await expect(save).toBeDisabled();

  await chart.scrollIntoViewIfNeeded();
  const plot = await chart.boundingBox();
  await page.mouse.move(plot.x + plot.width * 0.4, plot.y + plot.height / 2);
  await page.mouse.down();
  await page.mouse.move(plot.x + plot.width * (185 / 350), plot.y + plot.height / 2, { steps: 6 });
  await page.mouse.up();
  await expect(time).toHaveValue(/^1[12]:/);
  const cdp = await page.context().newCDPSession(page);
  const touch = (type, x, y) => cdp.send('Input.dispatchTouchEvent', {
    type, touchPoints: type === 'touchEnd' ? [] : [{ x: plot.x + plot.width * x, y: plot.y + plot.height * y }],
  });
  await touch('touchStart', 0.3, 0.6);
  await touch('touchEnd');
  await expect(time).toHaveValue(/^0[45]:/);
  await touch('touchStart', 0.3, 0.6);
  await touch('touchMove', 0.65, 0.6);
  await touch('touchEnd');
  await expect(time).toHaveValue(/^1[56]:/);
  const selected = await time.inputValue();
  await touch('touchStart', 0.5, 0.8);
  await touch('touchMove', 0.5, 0.5);
  await touch('touchMove', 0.5, 0.1);
  await touch('touchEnd');
  await expect.poll(async () => (await chart.boundingBox()).y).toBeLessThan(plot.y);
  await expect(time).toHaveValue(selected);
  await cdp.detach();
  await time.fill('09:00');
  await time.blur();
  await expect(time).toHaveValue('09:00');
  await expect(chart).toHaveAttribute('aria-valuetext', '09:00');
  await chart.press('ArrowRight');
  await expect(time).not.toHaveValue('09:00');
  await time.fill('09:00');
  await red.press('End');
  await expect(red).toHaveValue('130');

  for (const invalid of ['09:', '49:00']) {
    await time.fill(invalid);
    await time.blur();
    await expect(time).toHaveAttribute('aria-invalid', 'true');
    for (const control of [red, add, remove, save]) await expect(control).toBeDisabled();
    await time.fill('09:00');
    await expect(red).toBeEnabled();
    await expect(red).toHaveValue('130');
    await expect(save).toBeEnabled();
  }
  await time.fill('25:30');
  await time.blur();
  await red.evaluate((el) => {
    el.value = '80';
    el.dispatchEvent(new Event('input', { bubbles: true, composed: true }));
  });
  const redSeries = chart.locator('.curve-series[data-channel="red"]');
  const redLive = redSeries.locator('.curve-live');
  await expect(redLive).toBeVisible();
  await expect(redLive).toHaveAttribute('r', '4.5');
  await expect.poll(async () => (await redSeries.locator('polyline').getAttribute('points'))?.trim().split(/\s+/).length).toBeGreaterThan(1);
  expect((await state(p.last_schedule_sent)).state).toBe(last.state);
  await add.click();
  await expect(chart.getByText('48:00', { exact: true })).toBeVisible();
  await lamp.getByRole('button', { name: 'Previous point' }).click();
  await expect(time).toHaveValue('09:00');
  await lamp.getByRole('button', { name: 'Next point' }).click();
  await expect(time).toHaveValue('25:30');
  await remove.click();
  await lamp.getByRole('button', { name: 'Preview curve', exact: true }).click();
  await expect(chart).toHaveAttribute('data-previewing', '');
  await expect(lamp.locator('.curve-chart')).toHaveCount(1);
  const stopPreview = lamp.getByRole('button', { name: 'Stop preview', exact: true });
  await expect(stopPreview).toHaveAttribute('aria-pressed', 'true');
  await expect.poll(async () => await time.inputValue()).not.toBe('00:00');
  expect((await state(p.last_schedule_sent)).state).toBe(last.state);
  await stopPreview.click();
  await expect(chart).not.toHaveAttribute('data-previewing', '');
  await expect(time).toHaveValue('25:30');

  await save.click();
  await confirmDialog(lamp, false);
  expect((await state(p.last_schedule_sent)).state).toBe(last.state);
  await save.click();
  await confirmDialog(lamp, true);
  await expect(page.getByRole('status').filter({ hasText: 'Schedule saved.' }).last()).toBeVisible();
  await expect(lamp.getByText('Home Assistant last sent a custom curve. 1 point.')).toBeVisible();
  expect((await state(p.last_schedule_sent)).attributes.curve).toEqual({
    0: [[540, 130]],
  });
  await time.fill('09:00');
  await time.blur();
  await remove.click();
  await expect(save).toBeDisabled();
  const restore = lamp.getByRole('button', { name: 'Discard draft' });
  await restore.click();
  await expect(red).toHaveValue('130');
  await expect(restore).toHaveCount(0);
  await back.click();
  await expect(lamp.getByText(/unsaved draft changes/)).toHaveCount(0);
  await edit.click();
  await expect(curveTab).toHaveAttribute('aria-selected', 'true');
  await red.press('Home');
  const reset = lamp.getByRole('button', { name: 'Reset Auto', exact: true });
  await reset.click();
  await confirmDialog(lamp, false);
  expect((await state(p.auto_mode)).attributes.saved_kind).toBe('curve');
  await expect(lamp.getByRole('button', { name: 'Discard draft', exact: true })).toBeVisible();
  await reset.click();
  await confirmDialog(lamp, true);
  await expect.poll(async () => (await state(p.auto_mode)).attributes.saved_kind).toBe('cleared');
  await expect(lamp.getByText('Home Assistant cleared the custom curve.', { exact: true })).toBeVisible();
  await expect(lamp.getByRole('button', { name: 'Discard draft', exact: true })).toHaveCount(0);
  await expect(reset).toHaveCount(0);
  await curveTab.press('Home');
  await expect(periods).toBeFocused();
  await lightField(lamp, 'Start', '08:00');
  await lightField(lamp, 'End', '17:00');
  await lamp.getByRole('button', { name: 'Save and enable schedule' }).click();
  await expect.poll(async () => (await state(p.auto_mode)).attributes.saved_kind).toBe('scene');
  await expect(lamp.locator('.light-plan')).toContainText('08:00–17:00');
});

test('manual sliders wait for a confirmed blend after leaving Schedule', { tag: '@lighting' }, async ({ page }) => {
  const { id, layout } = devices.wrgb;
  const p = layout.parts;
  await service('chihiros', 'set_led_levels', { device_id: id, levels: [140, 26, 0, 0] });
  const lamp = await card(page, 'Test wrgb');
  const green = lamp.getByRole('slider', { name: /Green brightness/ });
  await expect(green).toBeEnabled();
  await service('chihiros', 'set_auto_curve', { device_id: id, curve: { 0: [[480, 70]] } });
  await expect(green).toBeHidden();
  await lamp.getByRole('button', { name: 'Manual', exact: true }).click();
  await expect(green).toBeDisabled();
  await expect(lamp.getByRole('slider', { name: 'Master brightness' })).toBeDisabled();
  await expect(lamp.getByText(/Channel levels are unknown/)).toBeVisible();
  expect((await state(p.rgbw)).attributes.raw_levels).toBeUndefined();
  await service('chihiros', 'set_led_levels', { device_id: id, levels: [140, 26, 0, 0] });
  await expect(green).toBeEnabled();
  await green.press('ArrowLeft');
  await expect.poll(async () => (await state(p.rgbw)).attributes.raw_levels)
    .toEqual({ red: 140, green: 25, blue: 0, white: 0 });
});

test('manual lamp edits restore integer channels after a config entry reload', { tag: '@lighting' }, async ({ page }) => {
  const { entry, layout } = devices.wrgb;
  const id = layout.parts.rgbw;
  await service('light', 'turn_on', { entity_id: id, brightness: 128, rgbw_color: [255, 128, 0, 0] });
  await request(`/api/config/config_entries/entry/${entry}/reload`, {});
  const lamp = await card(page, 'Test wrgb');
  const green = lamp.getByRole('slider', { name: /Green brightness/ });
  // The driver rounds 128 * 128 * 100 / 255² up to 26, not the nearest percent.
  await expect(green).toHaveValue('26');
  const red = lamp.getByRole('slider', { name: /Red brightness/ });
  await red.press('End');
  const blend = { red: 140, green: 26, blue: 0, white: 0 };
  await expect.poll(async () => (await state(id)).attributes.raw_levels).toEqual(blend);
  await request(`/api/config/config_entries/entry/${entry}/reload`, {});
  await expect(red).toHaveValue('140');
  await green.press('ArrowLeft');
  await expect.poll(async () => (await state(id)).attributes.raw_levels).toEqual({ ...blend, green: 25 });
});

test('lamp master previews quantized writes and dims through 100% without brightening', { tag: '@lighting' }, async ({ page }) => {
  const { id, layout } = devices.wrgb;
  await service('chihiros', 'set_led_levels', { device_id: id, levels: [50, 0, 0, 0] });
  const lamp = await card(page, 'Test wrgb');
  const master = lamp.getByRole('slider', { name: 'Master brightness' });
  await expect(master).toHaveValue('50');
  await master.evaluate((el) => {
    el.value = '52';
    el.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await expect(lamp.getByRole('slider', { name: /Red brightness/ })).toHaveValue('53');
  await expect(lamp.getByText('14 W', { exact: true })).toBeVisible();
  expect((await state(layout.parts.rgbw)).attributes.raw_levels.red).toBe(50);
  await master.dispatchEvent('change');
  await expect.poll(async () => (await state(layout.parts.rgbw)).attributes.raw_levels.red).toBe(53);
  await expect.poll(async () => Number((await state(layout.parts.estimated_power)).state)).toBe(14);

  await test.step('Dim across the native brightness boundary', async () => {
    await service('chihiros', 'set_led_levels', { device_id: id, levels: [101, 1, 0, 0] });
    await expect(master).toHaveValue('101');
    for (const red of [100, 99]) {
      await expect(master).toBeEnabled();
      await master.press('ArrowLeft');
      await expect.poll(async () => (await state(layout.parts.rgbw)).attributes.raw_levels)
        .toEqual({ red, green: 1, blue: 0, white: 0 });
    }
  });
});

test('lamp meter normalizes HA power units without changing the watt budget', { tag: '@lighting' }, async ({ page }) => {
  const lamp = await card(page, 'Test wrgb');
  const id = devices.wrgb.layout.parts.estimated_power;
  const before = await state(id);
  const meter = lamp.locator('.power-meter');
  try {
    for (const [unit, value] of [['kW', '0.06'], ['mW', '60000'], ['W', '60']]) {
      await request(`/api/states/${id}`, {
        state: value, attributes: { ...before.attributes, unit_of_measurement: unit, max_show_power: 120 },
      });
      await expect(meter.locator('strong')).toHaveText('60 W');
      await expect(meter.locator('.track i')).toHaveAttribute('style', /width:\s*50%/);
    }
  } finally {
    await request(`/api/states/${id}`, { state: before.state, attributes: before.attributes });
  }
});

test('saved curve uses transmitted half-hour slots but keeps requested times', { tag: '@lighting' }, async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-12-21T08:00:00Z'));
  await page.reload();
  const lamp = await card(page, 'Test x300');
  const { id, layout } = devices.x300;
  const curve = { 0: [[494, 80], [495, 20]] };
  await service('chihiros', 'set_auto_curve', { device_id: id, curve });
  await expect(lamp.locator('.daylight-key [data-channel="white"]')).toContainText('80%');
  const series = lamp.locator('.daylight-series[data-channel="white"]');
  const first = (await series.locator('polyline').getAttribute('points')).split(' ')[0];
  await expect(series.locator('.daylight-now-dot')).toHaveAttribute('cx', first.split(',')[0]);
  expect((await state(layout.parts.auto_mode)).attributes.saved_curve).toEqual(curve);
  await page.clock.setFixedTime(new Date('2026-12-21T08:15:00Z'));
  await page.reload();
  await expect(lamp.locator('.daylight-key [data-channel="white"]')).toContainText('50%');
});

test('manual lamp overdrive uses raw levels and shows the remaining power budget', { tag: '@lighting' }, async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 });
  const lamp = await card(page, 'Test wrgb');
  const p = devices.wrgb.layout.parts;
  await service('light', 'turn_on', { entity_id: p.rgbw, rgbw_color: [255, 0, 0, 0], brightness: 255 });
  const red = lamp.getByRole('slider', { name: /Red brightness/ });
  const green = lamp.getByRole('slider', { name: /Green brightness/ });
  const blue = lamp.getByRole('slider', { name: /Blue brightness/ });
  await expect(red).toHaveValue('100');
  await expect(red).toHaveAttribute('max', '140');
  await expect(red).toHaveAttribute('data-available', '140');
  await red.press('End');
  await expect.poll(async () => (await state(p.rgbw)).attributes.raw_levels.red).toBe(140);
  await expect(lamp.getByRole('slider', { name: 'Master brightness' })).toHaveValue('140');
  await expect(lamp.getByText('33 W', { exact: true })).toBeVisible();
  // Live drag previews wattage and sibling headroom before committing.
  await green.evaluate((el) => {
    el.value = '140';
    el.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await expect(lamp.getByText('69 W', { exact: true })).toBeVisible();
  await expect(blue).toHaveAttribute('max', '140');
  const liveAvailable = Number(await blue.getAttribute('data-available'));
  expect(liveAvailable).toBeLessThan(100);
  // Dragging past the live ceiling clamps without exceeding it.
  await blue.evaluate((el, cap) => {
    el.value = '140';
    el.dispatchEvent(new Event('input', { bubbles: true }));
    if (Number(el.value) !== cap) throw new Error(`Expected clamped value ${cap}, got ${el.value}`);
  }, liveAvailable);
  await expect(blue).toHaveValue(String(liveAvailable));
  await blue.evaluate((el) => {
    el.value = '0';
    el.dispatchEvent(new Event('input', { bubbles: true }));
  });
  await green.dispatchEvent('change');
  await expect.poll(async () => (await state(p.rgbw)).attributes.raw_levels.green).toBe(140);
  await expect(red).toHaveValue('140');
  await expect(blue).toHaveAttribute('max', '140');
  await expect.poll(async () => Number(await blue.getAttribute('data-available'))).toBeLessThan(100);
  await expect(blue).toBeEnabled();
  // Even with zero remaining headroom, the slider stays enabled and clamped at 0.
  await service('chihiros', 'set_led_levels', { device_id: devices.wrgb.id, levels: [140, 140, 39, 0] });
  const white = lamp.getByRole('slider', { name: /White brightness/ });
  await expect(white).toHaveAttribute('data-available', '0');
  await expect(white).toBeEnabled();
  await white.evaluate((el) => {
    el.value = '50';
    el.dispatchEvent(new Event('input', { bubbles: true }));
    if (el.value !== '0') throw new Error(`Expected clamped value 0, got ${el.value}`);
  });
  await expect(white).toHaveValue('0');
  await expect(lamp.getByText('Estimated power', { exact: true })).toBeVisible();
  await lamp.scrollIntoViewIfNeeded();
});

test('dual-mode lamp flags the dirty tab and offers Discard draft when no saved scene exists', { tag: '@lighting' }, async ({ page }) => {
  const device_id = devices.wrgb.id;
  const p = devices.wrgb.layout.parts;
  await service('chihiros', 'set_auto_curve', { device_id, curve: { 0: [[540, 50]] } });
  const lamp = await card(page, 'Test wrgb');
  await lamp.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  const periodsTab = lamp.getByRole('tab', { name: 'Lighting periods', exact: true });
  const curveTab = lamp.getByRole('tab', { name: 'Custom curve', exact: true });
  await expect(curveTab).toHaveAttribute('aria-selected', 'true');
  await periodsTab.click();
  await lightField(lamp, 'End', '22:00');
  await expect(periodsTab).toHaveAttribute('data-dirty', 'true');
  await expect(curveTab).not.toHaveAttribute('data-dirty');
  await lightField(lamp, 'End', '17:00');
  await expect(periodsTab).not.toHaveAttribute('data-dirty');
  await lightField(lamp, 'End', '22:00');
  await expect(periodsTab).toHaveAttribute('data-dirty', 'true');
  await lamp.getByRole('button', { name: 'Back', exact: true }).click();
  await expect(lamp.getByText('Lighting periods has unsaved draft changes.', { exact: false })).toBeVisible();
  await lamp.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  await expect(periodsTab).toHaveAttribute('aria-selected', 'true');
  await lamp.getByRole('button', { name: 'Discard draft' }).click();
  await expect(periodsTab).not.toHaveAttribute('data-dirty');
  await lamp.getByRole('button', { name: 'Back', exact: true }).click();
  await expect(lamp.locator('.daylight-now-dot').first()).toBeVisible();
  await expect(lamp.locator('.daylight-key')).toContainText('%');
  await expect(lamp.getByText(/unsaved draft changes/)).toHaveCount(0);
  expect((await state(p.auto_mode)).attributes.saved_curve).toEqual({ 0: [[540, 50]] });
});

test('manual and scene editors accept a vendor-reachable over-budget blend', { tag: '@lighting' }, async ({ page }) => {
  const { layout } = devices.wrgb;
  // WRGB II Pro 60 at all 100s is just above 68 W before display scaling.
  await service('light', 'turn_on', { entity_id: layout.parts.rgbw, brightness: 255, rgbw_color: [255, 255, 255, 0] });
  const lamp = await card(page, 'Test wrgb');
  const white = lamp.getByRole('slider', { name: /White brightness/ });
  await expect(white).toHaveAttribute('max', '140');
  await expect(white).toHaveAttribute('data-available', '100');
  await white.press('End');
  await expect.poll(async () => (await state(layout.parts.rgbw)).attributes.raw_levels)
    .toEqual({ red: 100, green: 100, blue: 100, white: 100 });
  await expect(lamp.getByText('74 W', { exact: true })).toBeVisible();
  await expect(lamp.locator('.power-meter .track i')).toHaveAttribute('style', 'width:100%');
  await lamp.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  await lamp.getByRole('tab', { name: 'Lighting periods', exact: true }).click();
  await lightField(lamp, 'Start', '09:00');
  await lightField(lamp, 'End', '18:00');
  for (const label of ['Red', 'Green', 'Blue', 'White']) await lightField(lamp, `${label} (%)`, 100);
  await expect(lamp.getByText(/Power limit exceeded/)).toHaveCount(0);
  await expect(lamp.getByRole('button', { name: 'Save and enable schedule' })).toBeEnabled();
});

test('lamp curve slider preserves sibling schedules and Add point fills missing channels', { tag: '@lighting' }, async ({ page }) => {
  const { id, layout } = devices.fan;
  const curve = {
    0: [[480, 10], [600, 30]],
    1: [[480, 20], [600, 80]],
    2: [[540, 40]],
  };
  await service('chihiros', 'set_auto_curve', { device_id: id, curve });
  const lamp = await card(page, 'Test fan');
  await lamp.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  const time = lamp.getByRole('textbox', { name: 'Time', exact: true });
  await time.fill('09:00');
  await time.blur();
  const red = lamp.getByRole('slider', { name: 'Red', exact: true });
  await expect(red).toHaveValue('20');
  await red.press('ArrowRight');
  const save = lamp.getByRole('button', { name: 'Save and enable curve' });
  await save.click();
  const edited = { ...curve, 0: [[480, 10], [540, 21], [600, 30]] };
  await expect.poll(async () => (await state(layout.parts.last_schedule_sent)).attributes.curve).toEqual(edited);

  await lamp.getByRole('button', { name: 'Add point', exact: true }).click();
  await save.click();
  await expect.poll(async () => (await state(layout.parts.last_schedule_sent)).attributes.curve).toEqual({
    ...edited,
    1: [[480, 20], [540, 50], [600, 80]],
    3: [[540, 0]],
  });
});

test('daily curve plots repeat beyond midnight and preserve original points', { tag: '@lighting' }, async ({ page }) => {
  const { id, layout } = devices.wrgb;
  const curve = { 0: [[720, 20], [1530, 80]] };
  await service('chihiros', 'set_auto_curve', { device_id: id, curve });
  const lamp = await card(page, 'Test wrgb');
  const saved = lamp.locator('.daylight-series[data-channel="red"] polyline');
  const assertDailyPath = async (path) => {
    const points = (await path.getAttribute('points')).trim().split(/\s+/).map((point) => point.split(',').map(Number));
    const times = [0, 90, 720, 1440, 1530, 2160, 2880];
    expect(points).toHaveLength(times.length);
    points.forEach(([x], i) => expect(x).toBeCloseTo(40 + 290 * times[i] / 2880));
    expect(points[1][1]).toBe(points[4][1]);
    expect(points[2][1]).toBe(points[5][1]);
    expect(points[0][1]).toBe(points[3][1]);
    expect(points[3][1]).toBe(points[6][1]);
  };
  await expect(saved).toBeVisible();
  await assertDailyPath(saved);
  await lamp.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  const chart = lamp.getByRole('slider', { name: 'Draft curve: time and brightness' });
  await assertDailyPath(chart.locator('.curve-series[data-channel="red"] polyline'));
  await lamp.getByRole('button', { name: 'Preview curve', exact: true }).click();
  await expect(chart).toHaveAttribute('data-previewing', '');
  await assertDailyPath(chart.locator('.curve-series[data-channel="red"] polyline'));
  await lamp.getByRole('button', { name: 'Stop preview', exact: true }).click();
  const time = lamp.getByRole('textbox', { name: 'Time', exact: true });
  await time.fill('25:30');
  const red = lamp.getByRole('slider', { name: 'Red', exact: true });
  await expect(red).toHaveValue('80');
  await red.press('ArrowLeft');
  await lamp.getByRole('button', { name: 'Save and enable curve' }).click();
  await expect.poll(async () => (await state(layout.parts.last_schedule_sent)).attributes.curve)
    .toEqual({ 0: [[720, 20], [1530, 79]] });
});

test('legacy duplicate daily curve points can be edited and removed individually', { tag: '@lighting' }, async ({ page }) => {
  const { id, layout } = devices.wrgb;
  await service('chihiros', 'set_auto_curve', { device_id: id, curve: { 0: [[90, 30]] } });
  const current = await state(layout.parts.auto_mode);
  await request(`/api/states/${layout.parts.auto_mode}`, {
    state: current.state,
    attributes: { ...current.attributes, saved_curve: { 0: [[90, 30], [1530, 60]] } },
  });
  const lamp = await card(page, 'Test wrgb');
  await lamp.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  const time = lamp.getByRole('textbox', { name: 'Time', exact: true });
  const red = lamp.getByRole('slider', { name: 'Red', exact: true });
  await time.fill('25:30');
  await expect(red).toHaveValue('60');
  await red.press('ArrowLeft');
  await time.fill('01:30');
  await expect(red).toHaveValue('30');
  await lamp.getByRole('button', { name: 'Remove point', exact: true }).click();
  await time.fill('25:30');
  await expect(red).toHaveValue('59');
  await lamp.getByRole('button', { name: 'Save and enable curve' }).click();
  await expect.poll(async () => (await state(layout.parts.last_schedule_sent)).attributes.curve)
    .toEqual({ 0: [[1530, 59]] });
});

test('daily lamp curve edits and removes the same point across midnight aliases', { tag: '@lighting' }, async ({ page }) => {
  const { id, layout } = devices.wrgb;
  const curve = { 0: [[0, 80], [90, 50]], 1: [[90, 10]], 2: [[90, 10]], 3: [[90, 10]] };
  await service('chihiros', 'set_auto_curve', { device_id: id, curve });
  const lamp = await card(page, 'Test wrgb');
  await lamp.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  const time = lamp.getByRole('textbox', { name: 'Time', exact: true });
  const red = lamp.getByRole('slider', { name: 'Red', exact: true });
  await time.fill('25:30');
  await time.blur();
  await expect(lamp.getByRole('button', { name: 'Add point', exact: true })).toBeDisabled();
  await expect(red).toHaveValue('50');
  await red.press('ArrowRight');
  await time.fill('01:30');
  await expect(red).toHaveValue('51');
  await time.fill('48:00');
  await time.blur();
  await lamp.getByRole('button', { name: 'Remove point', exact: true }).click();
  await lamp.getByRole('button', { name: 'Save and enable curve' }).click();
  await expect.poll(async () => (await state(layout.parts.last_schedule_sent)).attributes.curve)
    .toEqual({ ...curve, 0: [[90, 51]] });
});

test('lamp power limits and VIVID III previews work without the power sensor', { tag: '@lighting' }, async ({ page }) => {
  const { wrgb, fan } = devices;
  const setPowerSensors = async (disabled_by) => {
    for (const { entry, layout } of [wrgb, fan]) {
      await ws({ type: 'config/entity_registry/update', entity_id: layout.parts.estimated_power, disabled_by });
      await request(`/api/config/config_entries/entry/${entry}/reload`, {});
    }
  };
  try {
    await setPowerSensors('user');
    await service('chihiros', 'set_led_levels', { device_id: wrgb.id, levels: [140, 140, 0, 0] });
    await service('chihiros', 'set_auto_curve', { device_id: fan.id, curve: { 0: [[480, 100]] } });
    await page.reload();
    const lamp = await card(page, 'Test wrgb');
    await expect(lamp.getByText('Estimated power', { exact: true })).toHaveCount(0);
    const blue = lamp.getByRole('slider', { name: /Blue brightness/ });
    await expect(blue).toBeEnabled();
    await expect(blue).toHaveAttribute('max', '140');
    const maximum = Number(await blue.getAttribute('data-available'));
    expect(maximum).toBeLessThan(100);
    await blue.press('End');
    await expect.poll(async () => (await state(wrgb.layout.parts.rgbw)).attributes.raw_levels.blue).toBe(maximum);
    const vivid = await card(page, 'Test fan');
    await vivid.getByRole('button', { name: 'Edit schedule', exact: true }).click();
    await expect(vivid.getByText('32 W', { exact: true })).toBeVisible();
  } finally {
    await setPowerSensors(null);
  }
});

test('lamp schedule drafts preview peak and interpolated power without writing', { tag: '@lighting' }, async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 900 });
  const lamp = await card(page, 'Test wrgb');
  const { id, layout } = devices.wrgb;
  const p = layout.parts;
  const curve = { 0: [[480, 0], [600, 140]] };
  await service('chihiros', 'set_auto_curve', { device_id: id, curve });
  await lamp.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  const time = lamp.getByRole('textbox', { name: 'Time', exact: true });
  const red = lamp.getByRole('slider', { name: 'Red', exact: true });
  // Three minutes into a 0–140 ramp over 120 minutes is 3.5, rounded up.
  await time.fill('08:03');
  await time.blur();
  await expect(red).toHaveValue('4');
  await time.fill('09:00');
  await time.blur();
  await expect(lamp.getByText('Estimated power · 09:00')).toBeVisible();
  await expect(lamp.getByText('16 W', { exact: true })).toBeVisible();
  await red.press('End');
  await expect(lamp.getByText('33 W', { exact: true })).toBeVisible();
  await lamp.getByRole('slider', { name: 'Green', exact: true }).press('End');
  await expect(lamp.getByText('69 W', { exact: true })).toBeVisible();
  const blue = lamp.getByRole('slider', { name: 'Blue', exact: true });
  await expect(blue).toHaveAttribute('max', '140');
  await expect(blue).toHaveAttribute('data-available', '36');
  await blue.press('End');
  await expect(blue).toHaveValue('36');
  await expect(lamp.getByText('72 W', { exact: true })).toBeVisible();
  await expect(lamp.getByText(/Power limit exceeded/)).toHaveCount(0);
  await expect(lamp.getByRole('button', { name: 'Save and enable curve' })).toBeEnabled();
  await lamp.getByRole('tab', { name: 'Lighting periods', exact: true }).click();
  await lightField(lamp, 'Start', '09:00');
  await lightField(lamp, 'End', '18:00');
  for (const [name, level] of Object.entries({ Red: 120, Green: 80, Blue: 65, White: 40 })) {
    await lightField(lamp, `${name} (%)`, level);
  }
  await expect(lamp.getByText('Estimated peak power')).toBeVisible();
  await expect(lamp.getByText('60 W', { exact: true })).toBeVisible();
  const save = lamp.getByRole('button', { name: 'Save and enable schedule' });
  await expect(save).toBeEnabled();
  const periodWhite = lamp.getByRole('slider', { name: 'Period 1 · White brightness', exact: true });
  await expect(periodWhite).toHaveAttribute('max', '140');
  const whiteAvailable = Number(await periodWhite.getAttribute('data-available'));
  expect(whiteAvailable).toBeGreaterThan(40);
  expect(whiteAvailable).toBeLessThan(140);
  await periodWhite.evaluate((el, cap) => {
    el.value = '140';
    el.dispatchEvent(new Event('input', { bubbles: true }));
    if (Number(el.value) !== cap) throw new Error(`Expected clamped value ${cap}, got ${el.value}`);
  }, whiteAvailable);
  await expect(periodWhite).toHaveValue(String(whiteAvailable));
  await expect(lamp.getByText(/Power limit exceeded/)).toHaveCount(0);
  await expect(save).toBeEnabled();
  await lightField(lamp, 'White (%)', 140);
  await expect(lamp.getByText(/Power limit exceeded/)).toBeVisible();
  await expect(save).toBeDisabled();
  expect((await state(p.auto_mode)).attributes.saved_curve).toEqual(curve);
});

test('CO₂ confirms a complete draft, validates gaps and preserves concurrent edits', { tag: '@climate' }, async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-12-21T11:00:00Z'));
  const co2 = await card(page, 'Test co2');
  await test.step('Track period additions and removals without reloading', async () => {
    const device_id = devices.co2.id;
    await expect(co2.getByRole('switch', { name: 'Period 1' })).toBeVisible();
    const first = { row_id: 1, start: '09:00', end: '17:15', enabled: false };
    await service('chihiros', 'set_co2_schedule', {
      device_id, expected: [first], periods: [first, { start: '15:00', end: '20:00', enabled: false }],
    });
    await expect(co2.getByRole('switch', { name: 'Period 2' })).toBeVisible();
    const second = { row_id: 2, start: '15:00', end: '20:00', enabled: false };
    await service('chihiros', 'set_co2_schedule', { device_id, expected: [first, second], periods: [first] });
    await expect(co2.getByRole('switch', { name: 'Period 2' })).toHaveCount(0);
    await expect(co2.getByRole('switch', { name: 'Period 1' })).toBeVisible();
  });
  const p = devices.co2.layout.parts;
  await service('switch', 'turn_on', { entity_id: p.co2_schedule });
  await expect(co2.getByRole('button', { name: 'Settings · Test co2' })).toHaveCount(0);
  const edit = co2.getByRole('button', { name: 'Edit schedule', exact: true });
  const save = co2.getByRole('button', { name: 'Save schedule' });
  const add = co2.getByRole('button', { name: 'Add period' });
  const back = co2.getByRole('button', { name: 'Back' });
  const first = co2.getByRole('switch', { name: /Period 1/ });
  await edit.click();
  await co2.getByLabel('Period 1 · Start').fill('08:00');
  await co2.getByLabel('Period 1 · End').fill('12:00');
  await co2.getByRole('button', { name: 'Duplicate period · Period 1' }).click();
  await expect(co2.getByLabel('New period 2 · Start')).toHaveValue('08:00');
  await expect(co2.getByRole('switch', { name: /New period 2/ })).toHaveAttribute('aria-checked', 'false');
  await co2.getByRole('button', { name: 'Remove New period 2' }).click();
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
  await expectToast(page, () => save.click(), 'Schedule saved.');
  await back.click();
  await expect(co2.getByText('Scheduled on until 12:00', { exact: true })).toBeVisible();
  await expect(co2.getByText('1 h left', { exact: true })).toBeVisible();
  const timeline = co2.getByRole('img');
  await expect(timeline).toHaveAccessibleName('08:00–12:00, 15:00–20:00, Now: 11:00');
  await expect(co2.getByText('Valve position unknown')).toBeVisible();
  await expect(co2.getByText('08:00–12:00', { exact: true })).toBeVisible();
  await expect(co2.getByText('15:00–20:00', { exact: true })).toBeVisible();
  await first.click();
  await expect(co2.getByText('5 h daily', { exact: true })).toBeVisible();
  await expect(timeline).toHaveAccessibleName('15:00–20:00, Now: 11:00');
  await edit.click();
  await co2.getByLabel('Period 1 · Start').fill('07:30');
  await service('chihiros', 'set_co2_schedule', {
    device_id: devices.co2.id,
    expected: [{ row_id: 1, start: '08:00', end: '12:00', enabled: false }, { row_id: 3, start: '15:00', end: '20:00', enabled: true }],
    periods: [{ row_id: 1, start: '07:45', end: '12:00', enabled: false }, { row_id: 3, start: '15:00', end: '20:00', enabled: true }],
  });
  await expect(co2.getByText(/changed elsewhere/)).toBeVisible();
  await expect(save).toBeDisabled();
  await back.click();
  const savedSecond = co2.getByRole('switch', { name: /Period \d+ · Enabled/ }).nth(1);
  await savedSecond.click();
  await expect(savedSecond).toHaveAttribute('aria-checked', 'false');
  await edit.click();
  await expect(co2.getByText(/changed elsewhere/)).toBeVisible();
  await expect(co2.getByLabel('Period 1 · Start')).toHaveValue('07:30');
  await expect(save).toBeDisabled();
  await co2.getByRole('button', { name: 'Discard draft' }).click();
  await expect(co2.getByLabel('Period 1 · Start')).toHaveValue('07:45');
  await co2.getByLabel('Period 1 · Start').fill('07:15');
  await expectToast(page, () => save.click(), 'Schedule saved.');
  expect((await state(p.co2_schedule)).attributes.periods[0].start).toBe('07:15');
  for (let i = 0; i < 3; i++) await add.click();
  await expect(add).toHaveCount(0);
  await expect(co2.getByText(/Maximum five periods/)).toBeVisible();
  await co2.getByRole('button', { name: 'Discard draft' }).click();
  await co2.getByRole('button', { name: /^Remove Period / }).last().click();
  await co2.getByRole('button', { name: 'Remove Period 1' }).click();
  await expect(co2.getByText(/remove all periods/)).toBeVisible();
  await expectToast(page, async () => {
    expect(await confirmCo2(co2, save)).toContain('Clear all scheduled CO₂ delivery');
  }, 'Schedule saved.');
  await back.click();
  await expect(co2.getByText('No periods configured')).toBeVisible();
  await expect(co2.getByText('No periods enabled')).toHaveCount(0);
  await add.press('Enter');
  await expect(back).toBeFocused();
  await page.keyboard.press('Enter');
  const draft = co2.getByRole('button', { name: 'Schedule draft', exact: true });
  await expect(draft).toBeFocused();
  await draft.press('Enter');
  await co2.getByLabel('New period 1 · Start').fill('00:00');
  await co2.getByLabel('New period 1 · End').fill('00:15');
  await co2.getByRole('switch', { name: /New period 1/ }).click();
  await expectToast(page, () => save.click(), 'Schedule saved.');
  await back.click();
  await expect(co2.getByText('Scheduled off', { exact: true })).toBeVisible();
  await expect(co2.getByText('Next start: tomorrow at 00:00 · in 13 h', { exact: true })).toBeVisible();
  await expect(co2.getByText('15 min daily', { exact: true })).toBeVisible();
});

test('standalone cooling fan opens Timed setup, saves weekdays, and confirms clearing', { tag: '@climate' }, async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 840 });
  const fan = await card(page, 'Test coolingFan');
  const p = devices.coolingFan.layout.parts;
  await page.clock.setFixedTime(new Date('2026-12-21T11:00:00Z')); // Monday in the test server's UTC zone.
  const calState = await state(p.fan_calibrate_temp);
  const refTemp = calState.attributes.unit_of_measurement === '°F' ? '79' : '26.2';
  await fan.getByRole('button', { name: 'Settings · Test coolingFan' }).click();
  await field(fan, p.fan_calibrate_temp).fill(refTemp);
  await field(fan, p.fan_calibrate_temp).blur();
  await expect(fan.getByRole('dialog')).toContainText('cooling fan sensor');
  await confirmDialog(fan, false);
  const back = fan.getByRole('button', { name: 'Back', exact: true });
  await back.click();
  const setup = fan.getByRole('button', { name: 'Set up Timed', exact: true });
  await expect(fan.getByRole('group').filter({ hasText: 'Set up Timed' })).toHaveAccessibleDescription('Apply both temperatures to switch to Auto.');
  await setup.press('Enter');
  await expect(back).toBeFocused();
  const speed = fan.getByLabel('Period 1 · Speed');
  await speed.fill('37');
  await back.press('Enter');
  await expect(setup).toBeFocused();
  expect((await state(p.fan)).attributes.preset_mode).toBe('Manual');
  await setup.press('Enter');
  await expect(speed).toHaveValue('37');
  await fan.getByRole('button', { name: 'Discard draft', exact: true }).click();
  await expect(speed).toHaveValue('60');
  expect((await state(p.fan)).attributes.saved_fan_schedule).toEqual([]);
  for (const day of ['Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']) {
    await fan.getByRole('button', { name: day, exact: true }).click();
  }
  const periodTemp = fan.getByLabel('Period 1 · Temperature');
  await expect(periodTemp).toBeVisible();
  const targetTemp = (await state(p.fan_temperature_celsius)).attributes.unit_of_measurement === '°F' ? '81' : '27';
  await periodTemp.fill(targetTemp);
  await fan.getByRole('button', { name: 'Duplicate period · Period 1' }).click();
  await expect(fan.getByText('Overlapping periods')).toHaveCount(2);
  await fan.getByLabel('Period 2 · Start').fill('22:00');
  await fan.getByLabel('Period 2 · End').fill('10:00');
  await expect(fan.getByText('Overlapping periods')).toHaveCount(0);
  const copy = fan.locator('article').filter({ has: page.getByLabel('Period 2 · Start') });
  await copy.getByRole('button', { name: 'Sunday', exact: true }).click();
  await expect(fan.getByText('Overlapping periods')).toHaveCount(2);
  await fan.getByRole('button', { name: 'Remove period 2' }).click();
  await fan.getByRole('button', { name: 'Save and enable Timed' }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Fan schedule saved.' }).last()).toBeVisible();
  const savedPeriod = (await state(p.fan)).attributes.saved_fan_schedule?.[0];
  expect(savedPeriod?.weekdays).toBe(64);
  expect(savedPeriod?.temperature_c).toBe(27);
  await expect(fan.getByRole('switch', { name: /Eco mode/ })).toHaveCount(0);
  await back.click();
  const timed = fan.getByRole('button', { name: 'Timed', exact: true });
  await expect(timed).toHaveAttribute('aria-pressed', 'true');
  const edit = fan.getByRole('button', { name: 'Edit schedule', exact: true });
  await expect(edit).toBeVisible();
  const auto = fan.getByRole('button', { name: 'Auto', exact: true });
  await expect(auto).toBeDisabled();
  await fan.getByRole('spinbutton', { name: /Fan stop temperature/ }).fill('77');
  await fan.getByRole('spinbutton', { name: /Fan start temperature/ }).fill('82.4');
  await fan.getByRole('button', { name: 'Apply temperatures' }).click();
  await expect(auto).toHaveAttribute('aria-pressed', 'true');
  expect((await state(p.fan_eco_mode)).state).toBe('unknown');
  const eco = fan.getByRole('switch', { name: /Eco mode/ });
  await expect(eco).toBeVisible();
  await expect(eco).toBeEnabled();
  await expect(eco).toHaveAttribute('aria-checked', 'false');
  await eco.click();
  await expect.poll(async () => (await state(p.fan_eco_mode)).state).toBe('on');
  await expect(eco).toHaveAttribute('aria-checked', 'true');
  await eco.click();
  await expect.poll(async () => (await state(p.fan_eco_mode)).state).toBe('off');
  await expect(eco).toHaveAttribute('aria-checked', 'false');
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
  await service('chihiros', 'set_fan_schedule', {
    device_id: devices.coolingFan.id, periods: [{ start: '22:00', end: '06:00', speed: 30, weekdays: 127 }],
  });
  const timeline = fan.getByRole('img', { name: /22:00–06:00/ });
  await expect(timeline).toHaveAccessibleName(/^Scheduled speed: 22:00–06:00 · 30%[^,]*, Now: 11:00/);
  await expect(timeline.locator('.setpoint')).toHaveCount(2);
  await expect(timeline.locator('.schedule-now i')).toHaveCount(0);
  await expect(fan.getByText('Next: 22:00')).toBeVisible();
  await service('chihiros', 'set_fan_schedule', {
    device_id: devices.coolingFan.id, periods: [{ start: '09:00', end: '12:00', speed: 0, weekdays: 127 }],
  });
  const stopped = fan.getByRole('img', { name: /09:00–12:00 · 0%/ });
  await expect(stopped).toBeVisible();
  const offsets = await stopped.evaluate((chart) => {
    const baseline = chart.querySelector('svg').getBoundingClientRect().bottom;
    const zero = [...chart.querySelectorAll('.schedule-level')].find((label) => label.textContent === '0%');
    return [zero, chart.querySelector('.setpoint'), chart.querySelector('.schedule-now i')].map((node) => {
      const rect = node.getBoundingClientRect();
      return Math.abs(rect.top + rect.height / 2 - baseline);
    });
  });
  expect(offsets).toEqual([expect.closeTo(0, 0), expect.closeTo(0, 0), expect.closeTo(0, 0)]);
  await service('chihiros', 'set_fan_schedule', {
    device_id: devices.coolingFan.id, periods: [
      { start: '22:00', end: '12:00', speed: 30, temperature_c: 25, weekdays: 1 },
      { start: '12:00', end: '14:00', speed: 30, temperature_c: 26, weekdays: 64 },
    ],
  });
  await expect(fan.getByText('Next: 12:00')).toBeVisible();
  await expect(fan.getByRole('img', { name: /22:00–12:00/ }).locator('.schedule-now i')).toBeVisible();
  await page.clock.setFixedTime(new Date('2026-12-21T15:00:00Z'));
  await page.reload();
  await expect(fan.getByText(/Next: Sun.*22:00/)).toBeVisible();
  await page.clock.setFixedTime(new Date('2026-12-22T11:00:00Z')); // Tuesday: neither period runs.
  await page.reload();
  await expect(fan.getByText('No periods today')).toBeVisible();
  await expect(fan.getByText(/Next: Sun.*22:00/)).toBeVisible();
  await expect(fan.getByRole('img', { name: /Scheduled speed/ })).toHaveCount(0);
  const overnight = fan.getByText(/Sun · 22:00–12:00 · 30%/);
  await expect(overnight).toBeHidden();
  await fan.getByText('Weekly schedule', { exact: true }).click();
  await expect(overnight).toBeVisible();
  await expect(fan.getByText(/Mon · 12:00–14:00 · 30%/)).toBeVisible();
  await edit.click();
  await clear.click();
  await confirmDialog(fan, true);
  await expect.poll(async () => (await state(p.fan)).attributes.saved_fan_schedule?.length).toBe(0);
});

test('standalone cooling fan protects a stale draft and a clear confirmed after another save', { tag: '@climate' }, async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  const fan = await card(page, 'Test coolingFan');
  const { id: device_id, layout: { parts: p } } = devices.coolingFan;
  const setPeriods = (start, speed) => service('chihiros', 'set_fan_schedule', {
    device_id, periods: [{ start, end: '21:00', speed }],
  });
  const saved = async () => (await state(p.fan)).attributes.saved_fan_schedule[0];
  const edit = fan.getByRole('button', { name: 'Edit schedule', exact: true });
  const speed = fan.getByLabel('Period 1 · Speed');
  const save = fan.getByRole('button', { name: 'Save and enable Timed', exact: true });
  const clear = fan.getByRole('button', { name: 'Clear schedule', exact: true });
  const discard = fan.getByRole('button', { name: 'Discard draft', exact: true });
  const stale = fan.getByRole('alert').filter({ hasText: /saved fan schedule changed/i });
  await setPeriods('09:00', 60);
  await edit.click();
  await speed.fill('37');
  await setPeriods('10:00', 75);
  await expect(stale).toBeVisible();
  await expect(speed).toHaveValue('37');
  await expect(save).toBeDisabled();
  await expect(clear).toBeDisabled();
  await discard.click();
  await expect(stale).toHaveCount(0);
  await expect(fan.getByLabel('Period 1 · Start')).toHaveValue('10:00');
  await expect(speed).toHaveValue('75');
  expect(await saved()).toMatchObject({ start: '10:00', speed: 75 });

  await speed.fill('50');
  await save.click();
  await expect(page.getByRole('status').filter({ hasText: 'Fan schedule saved.' }).last()).toBeVisible();
  expect(await saved()).toMatchObject({ start: '10:00', speed: 50 });

  await clear.click();
  await setPeriods('11:00', 80);
  await confirmDialog(fan, true);
  await expect(stale).toBeVisible();
  expect(await saved()).toMatchObject({ start: '11:00', speed: 80 });
  await service('chihiros', 'set_fan_schedule', { device_id, periods: [] });
});

test('cooling fan shows live telemetry and only writes both Auto thresholds on Apply', { tag: '@climate' }, async ({ page }) => {
  const fan = await card(page, 'Test coolingFan');
  const { id: device_id, layout: { parts: p } } = devices.coolingFan;
  await test.step('Check water, ambient temperature and humidity in dashboard units', async () => {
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
      const metric = fan.getByRole('button', { name: new RegExp(`^${label}`) });
      await expect(metric.locator('.value')).toHaveText(formatted);
      await expect(metric.locator('.unit')).toHaveText(unit);
    }
    await fan.getByRole('button', { name: /^Water temperature/ }).click();
    const dialog = page.getByRole('dialog', { name: 'Temperature' });
    await expect(dialog).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(dialog).toBeHidden();
  });

  await page.setViewportSize({ width: 320, height: 800 });
  await service('chihiros', 'set_fan_thresholds', { device_id, stop_c: 25, start_c: 28 });
  const stop = fan.getByRole('spinbutton', { name: /Fan stop temperature/ });
  const start = fan.getByRole('spinbutton', { name: /Fan start temperature/ });
  const apply = fan.getByRole('button', { name: 'Apply temperatures', exact: true });
  const fahrenheit = (await state(p.fan_temperature_celsius)).attributes.unit_of_measurement === '°F';
  const display = (c) => String(fahrenheit ? Math.round((c * 1.8 + 32) * 10) / 10 : c);
  const saved = async () => (await state(p.fan)).attributes.fan_thresholds;

  await expect(stop).toHaveValue(display(25));
  await stop.fill(display(29));
  await stop.press('Tab');
  await expect(start).toBeFocused();
  await expect(start).toHaveValue(display(28));
  await expect(stop).toHaveAccessibleDescription(/Stop temperature must be at least/);
  await expect(apply).toBeDisabled();
  expect(await saved()).toEqual({ low: 25, high: 28 });

  await start.fill(fahrenheit ? '87' : '31');
  if (fahrenheit) await expect(fan.getByText(/Stop \/ start after rounding: 84.2 °F \/ 87.8 °F/)).toBeVisible();
  await expect(apply).toBeEnabled();
  expect(await saved()).toEqual({ low: 25, high: 28 });
  await apply.press('Enter');
  await expect(page.getByRole('status').filter({ hasText: 'Fan temperatures saved.' }).last()).toBeVisible();
  await expect(start).toHaveValue(display(31));
  expect(await saved()).toEqual({ low: 29, high: 31 });
});

test('standalone fan displays Recorder temperature statistics in dashboard units', { tag: '@climate' }, async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 840 });
  // Use a completed day before onboarding, even if Recorder rolls over an hour during this suite.
  const hour = 3600000;
  const end = (Math.floor(Date.now() / hour) - 48) * hour;
  await page.clock.install({ time: new Date(end + hour - 1000) });
  await page.clock.setFixedTime(new Date(end + hour - 1000));
  const requests = [];
  page.on('websocket', (socket) => socket.on('framesent', ({ payload }) => {
    for (const msg of [JSON.parse(payload.toString())].flat()) {
      if (msg.type === 'recorder/statistics_during_period') requests.push(...msg.statistic_ids);
    }
  }));
  await page.reload();
  const fan = await card(page, 'Test coolingFan');
  const heater = await card(page, 'Test heater');
  const id = devices.coolingFan.layout.parts.fan_temperature_celsius;
  const heaterId = devices.heater.layout.parts.heater_current_temperature_celsius
    || devices.heater.layout.parts.heater_current_temperature_fahrenheit;
  const summary = 'Water temperature · Last 24 hours';
  await expect(fan.getByText(summary, { exact: true })).toBeVisible();
  await expect(heater.getByText(summary, { exact: true })).toBeVisible();
  expect(requests).not.toContain(id);
  expect(requests).not.toContain(heaterId);
  await heater.getByText(summary, { exact: true }).click();
  await expect.poll(() => requests.includes(heaterId)).toBe(true);
  await fan.getByText(summary, { exact: true }).click();
  await expect(fan.getByText('No temperature history yet.')).toBeVisible();
  await fan.getByRole('button', { name: 'Open temperature sensor' }).click();
  await expect(page.getByRole('dialog', { name: 'Temperature' })).toBeVisible();
  await page.keyboard.press('Escape');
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
  await fan.getByText(summary, { exact: true }).click();
  const history = fan.getByRole('region', { name: 'Water temperature · Last 24 hours' });
  const chart = history.getByRole('img');
  await chart.scrollIntoViewIfNeeded();
  await expect(chart).toBeInViewport();
  await expect(chart).toHaveAccessibleName(/77(?:\.0)? °F.*80\.6 °F/);
  await expect(history.getByText('75.2 °F')).toBeVisible();
  await expect(history.getByText('82.4 °F')).toBeVisible();
  await expect(history.getByText('78.8 °F')).toBeVisible();

  const preferences = { key: 'language' };
  const original = await ws({ type: 'frontend/get_user_data', ...preferences });
  await page.clock.setFixedTime(new Date(end + hour + 60000));
  await ws({
    type: 'frontend/set_user_data', ...preferences, value: {
      ...original.value, language: 'en', number_format: 'decimal_comma', time_format: '12', time_zone: 'local',
    },
  });
  await expect(history.getByText('78,8 °F')).toBeVisible();
  const axis = history.locator('.axis span').last();
  const localTime = (timestamp) => page.evaluate((value) => {
    const date = new Date(value);
    return [date.getHours(), date.getMinutes()].map((part) => String(part).padStart(2, '0')).join(':');
  }, timestamp);
  await expect(axis).toHaveText(await localTime(end));

  // Reinsert the same element: no property changes should be needed to fetch a new window.
  await fan.locator('chihiros-temperature-history').evaluate((element) => {
    const parent = element.parentNode;
    const next = element.nextSibling;
    element.remove();
    parent.insertBefore(element, next);
  });
  await expect(axis).toHaveText(await localTime(end + hour));

  // The first query for this window ran before Recorder published its newest hour.
  await ws({
    type: 'recorder/import_statistics',
    metadata: {
      statistic_id: id, source: 'recorder', name: null, has_sum: false, mean_type: 1,
      unit_class: 'temperature', unit_of_measurement: '°C',
    },
    stats: [{ start: new Date(end).toISOString(), mean: 30, min: 29, max: 31 }],
  });
  await expect.poll(async () => (await ws({ ...query, end_time: new Date(end + hour).toISOString() }))[id]?.length)
    .toBe(3);
  await page.clock.fastForward(hour / 12);
  await expect(history.getByText('87,8 °F')).toBeVisible();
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
  const originalHistory = await fan.locator('chihiros-temperature-history').elementHandle();
  await fan.getByText(summary, { exact: true }).click();
  await expect.poll(() => disconnected).toBe(true);
  // HA can remount the whole dashboard on reconnect. A new card starts collapsed.
  const high = history.getByText('87.8 °F');
  await expect.poll(async () => await high.isVisible() || !await originalHistory.evaluate((el) => el.isConnected)).toBe(true);
  if (!await originalHistory.evaluate((el) => el.isConnected)) await fan.getByText(summary, { exact: true }).click();
  await expect(high).toBeVisible();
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

test('APRO override countdown uses period attributes when the override sensor is disabled', { tag: '@climate' }, async ({ page }) => {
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
    await apro.getByRole('button', { name: 'Cancel override', exact: true }).click();
    await expect(apro.getByText(/Override active/)).toHaveCount(0);
  } finally {
    await ws({ type: 'config/entity_registry/update', entity_id: id, disabled_by: null });
    await request(`/api/config/config_entries/entry/${devices.apro.entry}/reload`, {});
  }
});

test('APRO CO₂ override works even with zero periods configured', { tag: '@climate' }, async ({ page }) => {
  const apro = await card(page, 'Test apro');
  const override = apro.getByRole('region', { name: 'Temporary override (APRO)' });
  const cancel = override.getByRole('button', { name: 'Cancel override', exact: true });
  await expect(cancel).toHaveCount(0);
  await page.setViewportSize({ width: 320, height: 800 });
  const duration = override.getByRole('spinbutton', { name: 'Duration (1–180 min)' });
  const on = override.getByRole('button', { name: 'Turn on', exact: true });
  const off = override.getByRole('button', { name: 'Turn off', exact: true });
  for (const invalid of ['', '0', '181', '1.5']) {
    await duration.fill(invalid);
    await expect(duration).toHaveAccessibleDescription('Enter a whole number from 1 to 180 minutes.');
    await expect(on).toBeDisabled();
    await expect(off).toBeDisabled();
  }
  for (const valid of ['1', '180']) {
    await duration.fill(valid);
    await expect(override.getByRole('alert')).toHaveCount(0);
    await expect(on).toBeEnabled();
    await expect(off).toBeEnabled();
  }
  await override.getByRole('button', { name: '60 min', exact: true }).click();
  await expect(duration).toHaveValue('60');
  await override.getByRole('button', { name: 'Turn off' }).click();
  await expect(override.getByText(/Override active \(OFF\)/)).toBeVisible();
  await expect(apro.getByText('Valve position unknown')).toBeVisible();
  await expect(cancel).toBeVisible();
  await expectToast(page, () => cancel.click(), 'Temporary override cancelled.');
  await expect(cancel).toHaveCount(0);

  await expect(apro.getByRole('button', { name: 'Settings · Test apro' })).toHaveCount(0);
  await apro.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  await apro.getByRole('button', { name: 'Remove Period 1' }).click();
  await expect(apro.getByText(/remove all periods/)).toBeVisible();
  await expectToast(page, () => confirmCo2(apro, apro.getByRole('button', { name: 'Save schedule' })), 'Schedule saved.');
  await apro.getByRole('button', { name: 'Back' }).click();
  await expect(apro.getByText('No periods configured')).toBeVisible();
  await override.getByRole('button', { name: 'Turn on' }).click();
  await expect(override.getByRole('status')).toHaveText(/Override active \(ON\) · ~\d+ min left\./);
  await page.reload();
  await expect(apro.getByText('No periods configured')).toBeVisible();
  await expect(apro.getByText(/Override active \(ON\) · ~\d+ min left\./)).toBeVisible();
  await expectToast(page, () => cancel.click(), 'Temporary override cancelled.');
  await expect(cancel).toHaveCount(0);
  await expect(apro.getByText(/Override active/)).toHaveCount(0);
});

test('DYNCO2 linked-light card manages linking, offset validation, live sync, and unlinking', { tag: '@climate' }, async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-12-21T11:30:00Z'));
  const co2 = await card(page, 'Test newCo2');
  const p = devices.newCo2.layout.parts;
  const masterEntity = p.co2_master_light;
  expect(masterEntity).toBeTruthy();

  await expect(co2.getByText('Not linked to a light yet. Open Settings to link a master light.')).toBeVisible();
  await expect(co2.getByText('Valve position unknown')).toBeVisible();
  await expect(co2.getByRole('button', { name: 'Add period' })).toHaveCount(0);
  await expect(co2.getByRole('switch', { name: /Period \d+/ })).toHaveCount(0);
  await expect(co2.getByRole('button', { name: 'Save schedule' })).toHaveCount(0);
  await expect(co2.getByRole('region', { name: 'Temporary override (APRO)' })).toHaveCount(0);
  const manualToggle = co2.getByRole('switch', { name: /CO2 manual/ });
  await expect(manualToggle).toBeVisible();
  await manualToggle.click();
  await expect.poll(async () => (await state(p.co2_manual)).state).toBe('on');
  await manualToggle.click();
  await expect.poll(async () => (await state(p.co2_manual)).state).toBe('off');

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
  await expect(delay).toHaveAccessibleDescription(/\+15 min starts and ends 15 minutes after the light/);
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
  await expect(save).toBeDisabled();

  await select.selectOption(masterLight.address);
  await delay.fill('-60');
  await expect(save).toBeEnabled();
  await save.click();
  await expect(page.getByRole('status').filter({ hasText: 'Master light saved and synced.' }).last()).toBeVisible();
  const syncNow = co2.getByRole('button', { name: 'Sync now', exact: true });
  const unlink = co2.getByRole('button', { name: 'Unlink', exact: true });
  await expect(syncNow).toBeVisible();
  await expect(unlink).toBeVisible();
  await delay.fill('15');
  await expect(syncNow).toHaveCount(0);
  await expect(save).toBeEnabled();
  await co2.getByRole('button', { name: 'Discard draft' }).click();
  await expect(delay).toHaveValue('-60');
  await expect.poll(async () => (await state(masterEntity)).attributes.linked_delay_minutes).toBe(-60);

  await back.click();
  await expect(co2.getByText(`Linked to ${masterLight.name} · -60 min`)).toBeVisible();
  await expect(co2.getByText(/08:00–17:00/)).toBeVisible();
  await expect(co2.getByRole('img', { name: /08:00–17:00/ })).toBeVisible();
  await expect(co2.getByText('Scheduled on until 17:00', { exact: true })).toBeVisible();
  await expect(co2.getByText('5 h 30 min left', { exact: true })).toBeVisible();

  await settings.click();
  await syncNow.click();
  await expect(page.getByRole('status').filter({ hasText: 'Synced from master light.' }).last()).toBeVisible();
  await unlink.click();
  await expect(page.getByRole('status').filter({ hasText: 'Master light unlinked.' }).last()).toBeVisible();
  await expect(select).toHaveValue('');
  await expect(syncNow).toHaveCount(0);
  await expect(unlink).toHaveCount(0);
  await expect.poll(async () => (await state(masterEntity)).attributes.linked_master).toBeNull();

  await back.click();
  await expect(co2.getByText('Not linked to a light yet. Open Settings to link a master light.')).toBeVisible();
  await expect(co2.getByRole('img')).toHaveCount(0);
});

test('linked CO₂ counts down across midnight and skips unscheduled days', { tag: '@climate' }, async ({ page }) => {
  const co2 = await card(page, 'Test newCo2');
  await page.clock.setFixedTime(new Date('2026-12-22T00:15:00Z')); // Tuesday UTC
  const monday = { brightness: { red: 70, green: 40, blue: 60, white: 30 }, weekdays: ['monday'] };
  const link = { device_id: devices.newCo2.id, master_address: 'FA:CE:C0:00:00:02', delay_minutes: 60 };
  await service('chihiros', 'set_schedule', {
    device_id: devices.wrgb.id,
    periods: [{ ...monday, start: '21:00', end: '23:30' }],
  });
  await expect(service('chihiros', 'set_co2_master', link)).rejects.toThrow(/overnight CO2 scene/);

  // Shift the whole Monday period to Tuesday rather than straddling midnight.
  await service('chihiros', 'set_schedule', {
    device_id: devices.wrgb.id,
    periods: [{ ...monday, start: '23:00', end: '23:30' }],
  });
  await service('chihiros', 'set_co2_master', link);
  await expect(co2.getByText('Scheduled on until 00:30', { exact: true })).toBeVisible();
  await expect(co2.getByText('15 min left', { exact: true })).toBeVisible();
  await page.clock.setFixedTime(new Date('2026-12-26T21:30:00Z')); // Saturday UTC
  await page.reload();
  await expect(co2.getByText('Next start: Tuesday at 00:00 · in 50 h 30 min', { exact: true })).toBeVisible();
});

test('stirrer Channel 1 draft seeds from saved schedule and uses Monday-MSB bitmask', async ({ page }) => {
  const stirrer = await card(page, 'Test stirrer');
  const ch1 = devices.stirrer.layout.channels[0].entities.switch;
  const ch1Name = devices.stirrer.layout.channels[0].entities.name;
  await configureStirrer(1);
  await service('chihiros', 'set_stir_schedule', {
    device_id: devices.stirrer.id,
    channel: 1,
    active: true,
    frequency: 64,
    points: [{ start: '09:15', seconds: 60 }],
  });
  await expect(stirrer.getByText('Next: Monday 09:15 · 1 min')).toBeVisible();
  await stirrer.getByRole('button', { name: 'Settings · Test stirrer' }).click();
  await field(stirrer, ch1Name).fill('Macro Mix');
  await field(stirrer, ch1Name).blur();
  await expect.poll(async () => (await state(ch1Name)).state).toBe('Macro Mix');
  await stirrer.getByRole('button', { name: 'Back', exact: true }).click();
  await stirrer.getByRole('button', { name: 'Macro Mix · Edit channel timers', exact: true }).click();
  await expect(stirrer.getByText('Next: Monday 09:15 · 1 min')).toBeVisible();
  await expect(stirrer.getByText('Draft only — save to update the device.')).toBeVisible();
  await expect(stirrer.getByLabel('Start time')).toHaveValue('09:15');
  await expect(stirrer.getByLabel('Duration (s)')).toHaveValue('60');
  await stirrer.getByRole('button', { name: 'Duplicate timer · 1' }).click();
  await expect(stirrer.getByRole('button', { name: 'Save schedule' })).toBeDisabled();
  await expect(stirrer.getByRole('alert')).toContainText('Timer intervals overlap');
  await stirrer.getByRole('button', { name: 'Remove time 2' }).click();
  await expect(stirrer.getByRole('button', { name: 'Monday', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await expect(stirrer.getByRole('button', { name: 'Sunday', exact: true })).toHaveAttribute('aria-pressed', 'false');
  await stirrer.getByRole('button', { name: 'Save schedule' }).click();
  await expect.poll(async () => (await state(ch1)).attributes.saved_stir_schedule?.frequency).toBe(64);
  await stirrer.getByRole('button', { name: 'Reset channel', exact: true }).click();
  await confirmDialog(stirrer, true);
  await expect.poll(async () => (await state(ch1)).attributes.saved_stir_schedule).toBeNull();
  await stirrer.getByRole('button', { name: 'Back', exact: true }).click();
  await expect(stirrer.getByText('Macro Mix')).toBeVisible();
});

test('stirrer preserves pending edits and channel selection across timer saves', async ({ page }) => {
  await configureStirrer(2);
  const response = await holdResponses(page, (msg) => msg.type === 'call_service' && msg.service === 'set_stir_schedule');
  await page.reload();
  const stirrer = await card(page, 'Test stirrer');
  const ch2 = devices.stirrer.layout.channels[1].entities.switch;
  const edit = stirrer.getByRole('button', { name: 'Channel 2 · Edit channel timers', exact: true });
  await edit.press('Enter');
  const channel = stirrer.getByRole('combobox', { name: 'Channel', exact: true });
  await expect(channel).toHaveValue('2');
  const start = stirrer.getByLabel('Start time').first();
  await test.step('Keep edits made before acknowledgement', async () => {
    await start.fill('09:15');
    await stirrer.getByRole('button', { name: 'Save schedule' }).click();
    await response.wait();
    await expect(stirrer.getByRole('button', { name: 'Saving…' })).toBeDisabled();
    await start.fill('11:30');
    response.release();
    await expect(page.getByRole('status').filter({ hasText: 'Timer schedule saved.' }).last()).toBeVisible();
    await expect(stirrer.getByRole('button', { name: 'Save schedule' })).toBeEnabled();
    await expect(start).toHaveValue('11:30');
    await stirrer.getByRole('button', { name: 'Discard draft', exact: true }).click();
    await expect(start).toHaveValue('09:15');
  });

  await start.fill('10:15');
  await stirrer.getByRole('button', { name: 'Save schedule' }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Timer schedule saved.' }).last()).toBeVisible();
  await expect.poll(async () => (await state(ch2)).attributes.saved_stir_schedule?.points?.[0]?.start).toBe('10:15');
  await expect(channel).toHaveValue('2');
  await expect(start).toHaveValue('10:15');
  await start.fill('11:30');
  await expect(stirrer.getByRole('button', { name: 'Discard draft', exact: true })).toBeEnabled();
  await stirrer.getByRole('button', { name: 'Back', exact: true }).press('Enter');
  await expect(edit).toBeFocused();
  const channel1 = stirrer.getByRole('button', { name: /(?:Macro Mix|Channel 1) · Edit channel timers/ });
  await channel1.click();
  await stirrer.getByRole('dialog').getByRole('button', { name: 'Cancel', exact: true }).click();
  await edit.press('Enter');
  await expect(start).toHaveValue('11:30');
  await stirrer.getByRole('button', { name: 'Discard draft', exact: true }).click();
  await expect(start).toHaveValue('10:15');
  expect((await state(ch2)).attributes.saved_stir_schedule?.points?.[0]?.start).toBe('10:15');
});

test('stirrer pump picker survives reload and tracks disabled, removed and added pumps', async ({ page }) => {
  const stirrer = await card(page, 'Test stirrer');
  await stirrer.getByRole('button', { name: 'Settings · Test stirrer' }).click();
  await stirrer.getByText('Pump linking', { exact: true }).click();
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
  const option = stirrer.locator('select[name="master_address"] option[value="FA:CE:C0:00:00:14"]');
  await expect(option).toHaveCount(1);
  await ws({ type: 'config_entries/disable', entry_id: devices.generic.entry, disabled_by: 'user' });
  await expect(option).toHaveCount(0);
  await ws({ type: 'config_entries/disable', entry_id: devices.generic.entry, disabled_by: null });
  await expect(option).toHaveCount(1);
  await request(`/api/config/config_entries/entry/${devices.generic.entry}`, undefined, true, 'DELETE');
  await expect(option).toHaveCount(0);
  devices.generic = await addDevice('14', { pump_count: 2 });
  await expect(option).toHaveCount(1);
  await ws({ type: 'lovelace/config/save', url_path: 'chihiros-cards', config: { title: 'Chihiros', views: [{ title: 'Overview', path: 'overview', type: 'masonry', cards: Object.entries(devices).map(([name, device]) => ({ type: 'custom:chihiros-card', device: device.id, title: `Test ${name}` })) }] } });
});

test('dosing pump shows the reservoir level and exposes volume alert and interrupt compensation', async ({ page }) => {
  await service('chihiros', 'reset_dosing_channel', { device_id: devices.pump.id, channel: 1 });
  const pump = await card(page, 'Test pump');
  const ch1 = devices.pump.layout.channels[0].entities;
  await service('number', 'set_value', { entity_id: ch1.container_size, value: 100 });
  await service('number', 'set_value', { entity_id: ch1.container_remaining, value: 10 });
  const low = pump.locator('article').first().getByText(/Low volume/);
  await expect(low).toBeVisible();
  await service('number', 'set_value', { entity_id: ch1.container_remaining, value: 60 });
  await expect(low).toHaveCount(0);
  const reservoir = pump.locator('article').first().locator('.reservoir');
  await expect.poll(() => reservoir.evaluate((tank) =>
    Math.round(100 * tank.querySelector('.reservoir-fill').getBoundingClientRect().height / tank.clientHeight)
  )).toBe(60);
  await expect(pump.getByRole('button', { name: 'Pump 1 settings' })).toHaveAccessibleDescription(/60 \/ 100 mL/);
  await expect(pump.locator('article').first()).toContainText(/(?:Today|Est\. today):/);
  await reservoir.click();
  await expect(pump.getByRole('button', { name: 'Back', exact: true })).toBeFocused();
  await expect(pump.getByText('Not calibrated yet.')).toBeVisible();
  const alertSwitch = pump.getByRole('switch', { name: /Low-container alert/ });
  await alertSwitch.click();
  await expect(alertSwitch).toHaveAttribute('aria-checked', 'false');
  const compSwitch = pump.getByRole('switch', { name: /Interrupt compensation/ });
  await expect(compSwitch).toBeDisabled();
  await expect(pump.getByText(/If power fails during a scheduled dose.*CR2032 backup battery/)).toBeVisible();
  await expect(pump.getByText(/Not set yet — choose it when saving a schedule or set the channel state explicitly first\./)).toBeVisible();
  await service('chihiros', 'set_channel_active', { device_id: devices.pump.id, channel: 1, enable: false, compensate: false });
  await expect(compSwitch).toBeEnabled();
  await compSwitch.click();
  await expect(compSwitch).toHaveAttribute('aria-checked', 'true');
  await compSwitch.click();
  await expect(compSwitch).toHaveAttribute('aria-checked', 'false');
});

for (const name of ['pump', 'generic']) {
  test(`Doser calibration for ${name} opens a wizard from Maintenance`, async ({ page }) => {
    if (name === 'pump') await page.setViewportSize({ width: 320, height: 640 });
    const pump = await card(page, `Test ${name}`);
    const [first, second] = devices[name].layout.channels.map(({ entities }) => entities.last_calibration);
    const firstBefore = (await state(first)).state;
    const secondBefore = (await state(second)).state;
    await pump.getByRole('button', { name: 'Pump 2 settings', exact: true }).click();
    const maintenance = pump.getByRole('region', { name: 'Maintenance' });
    const start = maintenance.getByRole('button', { name: 'Calibrate pump', exact: true });
    const wizard = pump.getByRole('dialog', { name: 'Calibrate pump · Pump 2' });
    const run = wizard.getByRole('button', { name: 'Run pump for 5 seconds', exact: true });
    await start.press('Enter');
    await expect(wizard).toBeVisible();
    await expect(wizard.getByRole('heading', { name: 'Calibrate pump · Pump 2' })).toBeFocused();
    await expect(wizard.getByText('Step 1 of 4')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(wizard).toBeHidden();
    await expect(start).toBeFocused();
    expect((await state(second)).state).toBe(secondBefore);
    await start.click();
    await run.click();
    await expect(wizard.getByText('Step 2 of 4')).toBeVisible();
    const measure = wizard.getByRole('spinbutton', { name: 'Measured volume (mL)' });
    const save = wizard.getByRole('button', { name: 'Save measured volume' });
    const testDose = wizard.getByRole('button', { name: 'Dose 4 mL', exact: true });
    await measure.fill('0.04');
    await save.click();
    await expect(measure).toBeVisible();
    await expect(testDose).toHaveCount(0);
    await measure.fill('4.00');
    await save.click();
    await expect(testDose).toBeVisible();
    await testDose.click();
    await wizard.getByRole('button', { name: 'Yes, finish calibration' }).click();
    await expect(wizard.getByRole('status')).toHaveText('Calibration complete. The test dose was confirmed accurate.');
    await wizard.getByRole('button', { name: 'Done', exact: true }).click();
    await expect(wizard).toBeHidden();
    await expect(start).toBeFocused();
    await expect(maintenance.getByText(/^Last calibrated:/)).toBeVisible();
    expect((await state(second)).state).not.toBe(secondBefore);
    expect((await state(first)).state).toBe(firstBefore);
  });
}

test('heater exposes manual power presets, auto defaults, and scheduled backlight', { tag: '@climate' }, async ({ page }) => {
  const heater = await card(page, 'Test heater');
  const p = devices.heater.layout.parts;
  await heater.getByRole('button', { name: 'Manual', exact: true }).click();
  const preset400 = heater.getByRole('button', { name: '400 W', exact: true });
  const adjustPower = heater.locator('summary').filter({ hasText: 'Adjust power' });
  await expect(adjustPower).toContainText(`${Number((await state(p.heater_power)).state)} W`);
  await expect(heater.getByRole('button', { name: 'Raise target temperature' })).toBeVisible();
  await expect(preset400).toBeHidden();
  await adjustPower.press('Enter');
  await expect(preset400).toBeVisible();
  await preset400.click();
  await expect.poll(async () => Number((await state(p.heater_power)).state)).toBe(400);
  await adjustPower.press('Enter');
  await expect(adjustPower).toContainText('400 W');
  await expect(preset400).toBeHidden();

  await heater.getByRole('button', { name: 'Auto', exact: true }).click();
  await expect(adjustPower).toHaveCount(0);
  const autoPowerInput = heater.getByLabel('Default settings · Configured power');
  const defaults = heater.getByText('Default settings', { exact: true });
  await expect(defaults).toBeVisible();
  await expect(autoPowerInput).toBeHidden();
  await defaults.press('Enter');
  await autoPowerInput.fill('800');
  await defaults.press('Enter');
  await expect(autoPowerInput).toBeHidden();
  await defaults.press('Enter');
  await expect(autoPowerInput).toHaveValue('800');
  // A concurrent automation changes the untouched target while the power draft is open.
  await service('chihiros', 'set_heater_auto_defaults', { device_id: devices.heater.id, temperature_c: 26 });
  const autoTarget = heater.getByLabel('Default settings · Target');
  const fahrenheit = (await state(p.heater_temperature)).attributes.unit_of_measurement === '°F';
  await expect(autoTarget).toHaveValue(fahrenheit ? '78.8' : '26');
  await heater.getByRole('button', { name: 'Apply defaults', exact: true }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Auto defaults saved.' }).last()).toBeVisible();
  expect((await state(p.heater_mode)).state).toBe('auto');
  await expect.poll(async () => Number((await state(p.heater_power)).state)).toBe(800);
  expect(Number((await state(p.heater_temperature)).state)).toBeCloseTo(fahrenheit ? 78.8 : 26);

  await request(`/api/states/${p.heater_power}`, { state: 'unavailable' });
  await expect(autoPowerInput).toHaveValue('');
  await autoTarget.fill(fahrenheit ? '77' : '25');
  await heater.getByRole('button', { name: 'Apply defaults', exact: true }).click();
  await expect.poll(async () => Number((await state(p.heater_temperature)).state)).toBe(fahrenheit ? 77 : 25);
  await expect.poll(async () => Number((await state(p.heater_power)).state)).toBe(800);

  await heater.getByRole('button', { name: 'Settings · Test heater' }).click();
  const backlight = heater.getByRole('group', { name: 'Backlight' });
  await backlight.getByRole('button', { name: 'Schedule', exact: true }).click();
  await heater.getByLabel('Backlight · Start').fill('07:30');
  await heater.getByLabel('Backlight · End').fill('21:30');
  await heater.getByRole('button', { name: 'Save backlight schedule', exact: true }).click();
  await expect(page.getByRole('status').filter({ hasText: 'Backlight schedule saved.' }).last()).toBeVisible();
  await expect.poll(async () => (await state(p.heater_backlight)).state).toBe('unknown');
  expect((await state(p.heater_backlight)).attributes.backlight_schedule).toEqual({
    start: '07:30', end: '21:30', weekdays: 127,
  });
  await backlight.getByRole('button', { name: 'Off', exact: true }).click();
  await expect.poll(async () => (await state(p.heater_backlight)).state).toBe('off');
  expect((await state(p.heater_backlight)).attributes.backlight_schedule).toBeNull();
});

test('first and repeated pump interruptions invalidate choices even with an empty snapshot', async ({ page }) => {
  const pump = await card(page, 'Test pump');
  const schedule = devices.pump.layout.channels[0].entities.schedule;
  const before = await state(schedule);
  const publish = (count) => request(`/api/states/${schedule}`, {
    state: count ? 'unknown' : 'off',
    attributes: {
      ...before.attributes, saved_schedule: null, schedule_type: null, schedule_editable: true,
      active: null, compensate: null, programming_uncertain: count > 0, interruption_count: count,
    },
  });
  try {
    await publish(0);
    await openPumpSchedule(pump, 1);
    const daily = pump.getByLabel('Daily dose (mL)', { exact: true });
    const save = pump.getByRole('button', { name: 'Save schedule', exact: true });
    const active = pump.getByRole('combobox', { name: 'Schedule activation' });
    const compensate = pump.getByRole('combobox', { name: 'Interrupt compensation' });
    await expect(active).toBeVisible();
    await daily.fill('3');
    for (const count of [1, 2]) {
      await active.selectOption('false');
      await expect(save).toBeDisabled();
      await compensate.selectOption('true');
      await expect(save).toBeEnabled();
      await publish(count);
      await expect(save).toBeDisabled();
      await pump.getByRole('button', { name: 'Review draft for unknown state' }).click();
      await expect(active).toHaveValue('');
      await expect(compensate).toHaveValue('');
      await expect(daily).toHaveValue('3');
      await expect(save).toBeDisabled();
    }
  } finally {
    await request(`/api/states/${schedule}`, { state: before.state, attributes: before.attributes });
  }
});

test('interrupted snapshot preserves draft and requires explicit recovery choices', async ({ page }) => {
  const pump = await card(page, 'Test pump');
  const schedule = devices.pump.layout.channels[0].entities.schedule;
  const program = (daily_ml) => service('chihiros', 'set_dosing_schedule', {
    device_id: devices.pump.id, channel: 1, mode: 'single', daily_ml, points: [{ start: '08:00', ml: daily_ml }],
    frequency: 127, active: false, compensate: false,
  });
  await program(2);
  await openPumpSchedule(pump, 1);
  const daily = pump.getByLabel('Daily dose (mL)', { exact: true });
  await expect(daily).toHaveValue('2');
  await daily.fill('3');
  const before = await state(schedule);
  const save = pump.getByRole('button', { name: 'Save schedule', exact: true });
  // Deliver an old snapshot to provoke a real rejected save, followed by an interrupted-write update.
  await program(4);
  await expect(save).toBeDisabled();
  await request(`/api/states/${schedule}`, { state: before.state, attributes: before.attributes });
  await save.click();
  await expect(pump.getByRole('alert').last()).toBeVisible();
  await request(`/api/states/${schedule}`, { state: 'unknown', attributes: {
    ...before.attributes, saved_schedule: null, schedule_type: null, active: null, compensate: null, programming_uncertain: true,
  } });
  await expect(daily).toHaveValue('3');
  await expect(pump.getByRole('alert')).toHaveCount(2);
  await expect(save).toBeDisabled();
  await pump.getByRole('button', { name: 'Review draft for unknown state' }).click();
  await expect(save).toBeDisabled();
  await pump.getByRole('combobox', { name: 'Schedule activation' }).selectOption('false');
  await expect(save).toBeDisabled();
  await pump.getByRole('combobox', { name: 'Interrupt compensation' }).selectOption('false');
  await expect(save).toBeEnabled();
  await program(5);
  await expect(save).toBeDisabled();
  await expect(daily).toHaveValue('3');
});

test('pump overview distinguishes uncertain schedule state from unavailable', async ({ page }) => {
  const pump = await card(page, 'Test pump');
  const schedule = devices.pump.layout.channels[0].entities.schedule;
  const before = await state(schedule);
  try {
    await request(`/api/states/${schedule}`, {
      state: 'unknown',
      attributes: { ...before.attributes, schedule_type: null, active: null, compensate: null, programming_uncertain: true },
    });
    const channel = pump.locator('article').first();
    await expect(channel.getByText('Status unknown', { exact: true })).toBeVisible();
    await expect(channel.getByText('Unavailable', { exact: true })).toHaveCount(0);
    await expect(channel.getByText('Schedule write was interrupted. Save a complete schedule before switching it on.')).toBeVisible();
    await expect(channel.getByRole('switch')).toBeDisabled();
  } finally {
    await request(`/api/states/${schedule}`, { state: before.state, attributes: before.attributes });
  }
});
