import { test, expect } from '@playwright/test';
import { confirmDialog, expectToast, field, parseMessages, setupCardSuite } from './helpers.js';
import { request, service, state, ws } from './home-assistant.js';

const { devices, card } = setupCardSuite(test, {
  heater: '10',
  co2: '11',
  apro: '12',
  coolingFan: '15',
  newCo2: '16',
  wrgb: '02',
  fan: '05',
}, {
  afterSetup: (devices) => service('chihiros', 'set_heater_auto_defaults', { device_id: devices.heater.id, temperature_c: 25, power_watts: 200 }),
});

async function confirmCo2(scope, button, accept = true) {
  await button.click();
  return confirmDialog(scope, accept);
}

test('CO₂ can pause a saved period without applying or dropping an invalid draft', async ({ page }) => {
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

test('rapid heater target edit is committed before switching to Auto', async ({ page }) => {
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

test('cancelling a heater schedule clear preserves Manual mode', async ({ page }) => {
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

test('heater Auto uses the last saved program, not the draft or automatic power switch', async ({ page }) => {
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

test('heater chart separates gaps and follows overnight targets on a narrow card', async ({ page }) => {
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

test('CO₂ confirms a complete draft, validates gaps and preserves concurrent edits', async ({ page }) => {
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

test('standalone cooling fan opens Timed setup, saves weekdays, and confirms clearing', async ({ page }) => {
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

test('standalone cooling fan protects a stale draft and a clear confirmed after another save', async ({ page }) => {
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

test('cooling fan shows live telemetry and only writes both Auto thresholds on Apply', async ({ page }) => {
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

test('standalone fan displays Recorder temperature statistics in dashboard units', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 840 });
  // Use a completed day before onboarding, even if Recorder rolls over an hour during this suite.
  const hour = 3600000;
  const end = (Math.floor(Date.now() / hour) - 48) * hour;
  await page.clock.install({ time: new Date(end + hour - 1000) });
  await page.clock.setFixedTime(new Date(end + hour - 1000));
  const requests = [];
  page.on('websocket', (socket) => socket.on('framesent', ({ payload }) => {
    for (const msg of parseMessages(payload)) {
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
  const historySummary = fan.getByText(summary, { exact: true });
  await historySummary.focus();
  await page.keyboard.press('Enter');
  await expect(historySummary).toBeFocused();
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
      for (const msg of parseMessages(data)) {
        if (!disconnected && msg.type === 'recorder/statistics_during_period' && msg.statistic_ids.includes(id)) {
          disconnected = true;
          void client.close({ code: 1011, reason: 'Connection lost' });
          return;
        }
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
    await apro.getByRole('button', { name: 'Cancel override', exact: true }).click();
    await expect(apro.getByText(/Override active/)).toHaveCount(0);
  } finally {
    await ws({ type: 'config/entity_registry/update', entity_id: id, disabled_by: null });
    await request(`/api/config/config_entries/entry/${devices.apro.entry}/reload`, {});
  }
});

test('APRO CO₂ override works even with zero periods configured', async ({ page }) => {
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

test('DYNCO2 linked-light card manages linking, offset validation, live sync, and unlinking', async ({ page }) => {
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
  const layout = await ws({ type: 'chihiros/device_entities', device_id: devices.newCo2.id });
  const masterLight = layout.available_lights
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
  await expect.poll(async () => (await state(masterEntity)).state).toBe('None');

  await back.click();
  await expect(co2.getByText('Not linked to a light yet. Open Settings to link a master light.')).toBeVisible();
  await expect(co2.getByRole('img')).toHaveCount(0);
});

test('linked CO₂ counts down across midnight and skips unscheduled days', async ({ page }) => {
  const co2 = await card(page, 'Test newCo2');
  await page.clock.setFixedTime(new Date('2026-12-22T00:15:00Z')); // Tuesday UTC
  const monday = { brightness: { red: 70, green: 40, blue: 60, white: 30 }, weekdays: ['monday'] };
  const link = { device_id: devices.newCo2.id, master_address: 'FA:CE:C0:00:00:02', delay_minutes: 60 };
  await service('chihiros', 'set_schedule', {
    device_id: devices.wrgb.id,
    periods: [{ ...monday, start: '21:00', end: '23:30' }],
  });
  // Offsets wrap across midnight without rotating weekdays, matching My Chihiros.
  await service('chihiros', 'set_co2_master', link);
  await expect(co2.getByText('Scheduled on until 00:30', { exact: true })).toBeVisible();
  await expect(co2.getByText('15 min left', { exact: true })).toBeVisible();

  await service('chihiros', 'set_schedule', {
    device_id: devices.wrgb.id,
    periods: [{ ...monday, start: '23:00', end: '23:30' }],
  });
  await expect.poll(async () => (await state(devices.newCo2.layout.parts.co2_master_light))
    .attributes.synced_scenes[0]?.start).toBe('23:00');
  await page.clock.setFixedTime(new Date('2026-12-26T21:30:00Z')); // Saturday UTC
  await page.reload();
  await expect(co2.getByText('Next start: Monday at 00:00 · in 26 h 30 min', { exact: true })).toBeVisible();
});

test('heater exposes manual power presets, auto defaults, and scheduled backlight', async ({ page }) => {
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
