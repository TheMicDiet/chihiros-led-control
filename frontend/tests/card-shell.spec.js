import { randomUUID } from 'node:crypto';
import { test, expect } from '@playwright/test';
import { holdResponses, overview, setupCardSuite } from './helpers.js';
import { login, origin, request, service, ws } from './home-assistant.js';

const { devices, card } = setupCardSuite(test, {
  pump: ['04', { pump_count: 2 }],
  stirrer: ['0F', { stirrer_channel_count: 2 }],
  wrgb: '02',
  heater: '10',
  co2: '11',
  coolingFan: '15',
  newCo2: '16',
});

function configureStirrer(channel) {
  return service('chihiros', 'set_stirrer_settings', { device_id: devices.stirrer.id, channel, speed: 12, pre_seconds: 0 });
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
