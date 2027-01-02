import { test, expect } from '@playwright/test';
import { confirmDialog, setupCardSuite } from './helpers.js';
import { request, service, state, ws } from './home-assistant.js';

const { devices, card } = setupCardSuite(test, {
  fan: '05',
  wrgb: '02',
  rgb: '01',
  x300: '0D',
});

async function lightField(lamp, name, value, period = 1) {
  const input = lamp.getByLabel(`Period ${period} · ${name}`, { exact: true });
  await input.fill(String(value));
  await input.blur();
}

test('lamp master dimmer preserves the RGBW mix and only RGB offers color temperature', async ({ page }) => {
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

test('lamp color presets preserve brightness and only appear on profiled lamps', async ({ page }) => {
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

test('VIVID III requires both fan temperatures before applying them', async ({ page }) => {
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

test('VIVID III manual fan panel preserves lamp controls and displays Fahrenheit telemetry', async ({ page }) => {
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
  await lamp.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  await expect(lamp.getByRole('button', { name: 'Save and enable schedule' })).toBeVisible();
  await lamp.getByRole('button', { name: 'Back', exact: true }).click();
  await expect(lamp.getByText(/unsaved draft changes/)).toHaveCount(0);
  await lamp.getByRole('button', { name: 'End temporary light' }).click();
  await expect.poll(async () => (await state(parts.light_temporary_light)).state).toBe('off');
  expect((await state(parts.rgbw)).state).toBe('off');
});

test('light schedule separates weekday RGBW levels, active schedule and later draft changes', async ({ page }) => {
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

test('lamp schedule tabs separate modes and edit the curve locally', async ({ page }) => {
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

test('manual sliders wait for a confirmed blend after leaving Schedule', async ({ page }) => {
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

test('manual lamp edits restore integer channels after a config entry reload', async ({ page }) => {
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

test('lamp master previews quantized writes and dims through 100% without brightening', async ({ page }) => {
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

test('lamp meter normalizes HA power units without changing the watt budget', async ({ page }) => {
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

test('saved curve uses transmitted half-hour slots but keeps requested times', async ({ page }) => {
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

test('manual lamp overdrive uses raw levels and shows the remaining power budget', async ({ page }) => {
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

test('dual-mode lamp flags the dirty tab and offers Discard draft when no saved scene exists', async ({ page }) => {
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

test('manual and scene editors accept a vendor-reachable over-budget blend', async ({ page }) => {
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

test('curve drag follows the resized graph during pointer capture', async ({ page }) => {
  await page.setViewportSize({ width: 460, height: 900 });
  const lamp = await card(page, 'Test fan');
  await service('chihiros', 'set_auto_curve', { device_id: devices.fan.id, curve: { 0: [[540, 50]] } });
  await lamp.getByRole('button', { name: 'Edit schedule', exact: true }).click();
  const plot = lamp.getByRole('slider', { name: 'Draft curve: time and brightness' });
  await plot.scrollIntoViewIfNeeded();
  const before = await plot.boundingBox();
  await page.mouse.move(before.x + before.width / 2, before.y + before.height / 2);
  await page.mouse.down();
  try {
    await page.setViewportSize({ width: 340, height: 900 });
    await expect.poll(async () => (await plot.boundingBox()).width).toBeLessThan(before.width - 40);
    const after = await plot.boundingBox();
    await page.mouse.move(after.x + after.width - 1, after.y + after.height / 2);
    await expect(plot).toHaveAttribute('aria-valuenow', '1440');
  } finally {
    await page.mouse.up();
  }
});

test('lamp curve slider preserves sibling schedules and Add point fills missing channels', async ({ page }) => {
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

test('daily curve plots repeat beyond midnight and preserve original points', async ({ page }) => {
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

test('legacy duplicate daily curve points can be edited and removed individually', async ({ page }) => {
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

test('daily lamp curve edits and removes the same point across midnight aliases', async ({ page }) => {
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

test('lamp power limits and VIVID III previews work without the power sensor', async ({ page }) => {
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

test('lamp schedule drafts preview peak and interpolated power without writing', async ({ page }) => {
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
