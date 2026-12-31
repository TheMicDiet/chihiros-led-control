import { defineConfig } from '@playwright/test';

const isCI = Boolean(process.env.CI) && process.env.CI !== 'false' && process.env.CI !== '0';

export default defineConfig({
  testDir: './tests',
  workers: 1,
  // Retries run in run-ha.sh with a fresh Home Assistant container so serial specs never retry against dirty state.
  retries: 0,
  expect: {
    timeout: 10_000,
  },
  reporter: isCI ? [['list'], ['html', { open: 'never' }]] : 'list',
  use: {
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
});
