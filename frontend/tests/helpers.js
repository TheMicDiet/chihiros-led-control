import { expect } from '@playwright/test';
import { addDevice, login, onboard, origin, ws } from './home-assistant.js';

export const overview = '/chihiros-cards/overview';

export function parseMessages(data) {
  return [JSON.parse(data.toString())].flat();
}

export function field(cardElement, id) {
  return cardElement.locator(`input[data-entity="${id}"]`);
}

export async function confirmDialog(scope, accept = true) {
  const dialog = scope.getByRole('dialog');
  await expect(dialog).toBeVisible();
  const message = await dialog.locator('p').textContent();
  await dialog.locator('.actions button').nth(accept ? 1 : 0).click();
  await expect(dialog).toBeHidden();
  return message ?? '';
}

export async function expectToast(page, action, text) {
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

// Hold selected responses without delaying state events or reordering HA request IDs.
export async function holdResponses(page, matches) {
  const held = [];
  let release = false;
  await page.routeWebSocket('**/api/websocket', (client) => {
    const server = client.connectToServer();
    const ids = new Set();
    client.onMessage((data) => {
      for (const msg of parseMessages(data)) {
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

export function setupCardSuite(test, deviceSpecs, { afterSetup } = {}) {
  const devices = {};
  let adminState;
  const count = Object.keys(deviceSpecs).length;

  test.describe.configure({ mode: 'serial' });
  test.beforeAll(async ({ browser }) => {
    test.setTimeout(240_000);
    await onboard('Card Test');
    for (const [name, spec] of Object.entries(deviceSpecs)) {
      const [suffix, details] = Array.isArray(spec) ? spec : [spec];
      devices[name] = await addDevice(suffix, details);
    }
    if (afterSetup) await afterSetup(devices);
    await ws({
      type: 'lovelace/dashboards/create',
      url_path: 'chihiros-cards',
      title: 'Chihiros',
      icon: 'mdi:fishbowl',
      show_in_sidebar: true,
      require_admin: false,
    });
    await ws({
      type: 'lovelace/config/save',
      url_path: 'chihiros-cards',
      config: {
        title: 'Chihiros',
        views: [{
          title: 'Overview',
          path: 'overview',
          type: 'masonry',
          cards: Object.entries(devices).map(([name, device]) => ({
            type: 'custom:chihiros-card',
            device: device.id,
            title: `Test ${name}`,
          })),
        }],
      },
    });

    // Reuse only the login, not a page with another test's clock or WebSocket routes.
    const page = await browser.newPage();
    try {
      await login(page, overview, count);
      adminState = await page.context().storageState();
    } finally {
      await page.close();
    }
  });
  test.use({ storageState: async ({}, use) => use(adminState) });
  test.beforeEach(async ({ page }) => {
    await page.goto(`${origin}${overview}`);
    await expect(page.locator('chihiros-card h2')).toHaveCount(count, { timeout: 15_000 });
  });

  async function card(page, title) {
    // Locate by device ID so Masonry column reflows and pump settings heading changes never shift the target card.
    const name = title.replace(/^Test /, '');
    const device = devices[name];
    expect(device, `Unknown test device for card title ${title}`).toBeTruthy();
    const locator = page.locator(`chihiros-card[data-device="${device.id}"]`);
    await expect(locator.locator('h2')).toHaveText(title);
    return locator;
  }

  return { devices, card };
}
