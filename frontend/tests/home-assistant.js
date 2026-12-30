import { randomUUID } from 'node:crypto';
import { expect } from '@playwright/test';

export const origin = `http://127.0.0.1:${process.env.HA_PORT || 8125}`;
const credentials = { username: 'cardtest', password: process.env.CARD_TEST_PASSWORD || randomUUID() };
let token;

export async function request(path, data, authenticated = true, method = data === undefined ? 'GET' : 'POST') {
  const response = await fetch(`${origin}${path}`, {
    method,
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

export async function ws(message) {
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

export async function onboard(name) {
  await expect.poll(async () => {
    try { return (await fetch(`${origin}/api/onboarding`)).ok; } catch { return false; }
  }, { timeout: 180_000, intervals: [1000, 2000, 5000] }).toBe(true);
  const client = `${origin}/`;
  const user = await request('/api/onboarding/users', { client_id: client, name, ...credentials, language: 'en' }, false);
  const response = await fetch(`${origin}/auth/token`, { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body: new URLSearchParams({ grant_type: 'authorization_code', code: user.auth_code, client_id: client }) });
  if (!response.ok) throw new Error(`Token exchange: ${response.status} ${await response.text()}`);
  token = (await response.json()).access_token;
  await request('/api/onboarding/core_config', {});
  await request('/api/onboarding/analytics', {});
  await request('/api/onboarding/integration', { client_id: client, redirect_uri: client });
}

export async function addDevice(suffix, details) {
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

export async function service(domain, action, data) {
  await request(`/api/services/${domain}/${action}`, data);
}

export function state(id) { return request(`/api/states/${id}`); }

export async function login(page, path, count, { username, password } = credentials) {
  await page.goto(`${origin}${path}`);
  await page.locator('input[name="username"]').fill(username);
  await page.locator('input[name="password"]').fill(password);
  await page.getByRole('button', { name: /log in/i }).click();
  await expect(page.locator('chihiros-card h2')).toHaveCount(count, { timeout: 15_000 });
}
