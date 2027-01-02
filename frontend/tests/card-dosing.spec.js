import { test, expect } from '@playwright/test';
import { confirmDialog, field, holdResponses, parseMessages, setupCardSuite } from './helpers.js';
import { addDevice, request, service, state, ws } from './home-assistant.js';

const { devices, card } = setupCardSuite(test, {
  pump: ['04', { pump_count: 2 }],
  stirrer: ['0F', { stirrer_channel_count: 2 }],
  generic: ['14', { pump_count: 2 }],
});

function configureStirrer(channel) {
  return service('chihiros', 'set_stirrer_settings', { device_id: devices.stirrer.id, channel, speed: 12, pre_seconds: 0 });
}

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
      for (const msg of parseMessages(data)) {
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

test('confirmation fits a narrow screen and doses the displayed amount even if another client changes it', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 640 });
  const pump = await card(page, 'Test pump');
  const channel = devices.pump.layout.channels[0].entities;
  await service('number', 'set_value', { entity_id: channel.dose_volume, value: 2.5 });
  await expect(pump.getByRole('button', { name: /Dose now · 2.5 mL/ })).toBeVisible();
  const before = await state(channel.dosed_today);
  const beforeTotal = await state(channel.total_dosed);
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
  // Manual doses send subtype 0x00 (matching My Chihiros), which increments lifetime only on DYDOSE-8.
  await expect.poll(async () => (Number((await state(channel.total_dosed)).state) - Number(beforeTotal.state)) * mlPerFluidOunce)
    .toBeCloseTo(2.5, 1);
  expect(Number((await state(channel.dosed_today)).state)).toBe(Number(before.state));
  await expect(pump.locator('article').first().getByText('Today: 0 fl. oz.')).toBeVisible();
});

test('a lost dose acknowledgement tells the operator to check the pump without resending', async ({ page }) => {
  // Forward real HA traffic, but lose the first dose acknowledgment after HA executes it.
  let dropped = false;
  let doseRequests = 0;
  await page.routeWebSocket('**/api/websocket', (client) => {
    const server = client.connectToServer();
    let doseId;
    client.onMessage((data) => {
      for (const msg of parseMessages(data)) {
        if (msg.type === 'call_service' && msg.domain === 'chihiros' && msg.service === 'dose_ml') {
          doseId = msg.id;
          doseRequests++;
        }
      }
      server.send(data);
    });
    server.onMessage((data) => {
      // HA can batch result and state messages in one WebSocket frame.
      const messages = parseMessages(data);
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
  await pair.getByRole('button', { name: 'Save' }).click();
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

test('stirrer keeps the focused name draft when the final channel is configured', async ({ page }) => {
  await configureStirrer(1);
  const stirrer = await card(page, 'Test stirrer');
  await stirrer.getByRole('button', { name: 'Settings · Test stirrer' }).click();
  const { name, pre_run } = devices.stirrer.layout.channels[1].entities;
  const input = field(stirrer, name);
  await expect(field(stirrer, pre_run)).toHaveCount(0);
  await input.fill('Trace');
  await configureStirrer(2);
  await expect(field(stirrer, pre_run)).toBeVisible();
  await expect(input).toBeFocused();
  await expect(input).toHaveValue('Trace');
  await input.fill('');
});

test('stirrer controls follow an entity registry rename without reloading the page', async ({ page }) => {
  const stirrer = await card(page, 'Test stirrer');
  const id = devices.stirrer.layout.channels[0].entities.switch;
  const renamed = `${id}_card_rename`;
  let lookups = 0;
  page.on('websocket', (socket) => socket.on('framesent', ({ payload }) => {
    for (const msg of parseMessages(payload)) {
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
