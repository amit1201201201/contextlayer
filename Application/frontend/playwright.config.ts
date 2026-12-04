import { defineConfig } from '@playwright/test'

/**
 * Runs against whatever is already up, deliberately.
 *
 * `npm run e2e` had no config at all, so every spec depended on a `baseURL`
 * Playwright could not know — `page.goto('/#/signin')` resolved against nothing.
 * This is the missing half, and it starts nothing: these specs drive the local
 * estate (helix-core on 8100, the worker on 8102, Vite on 3000), and a config
 * that booted its own server would either race the one already running or test a
 * different one than the developer is looking at.
 *
 * Serial, not parallel. The Pulse specs create and decide real runs against one
 * product, and that product's single-flight index means two of them at once is
 * an error rather than a race — reported honestly, and still a failed test for
 * a reason that has nothing to do with the code under test.
 */
export default defineConfig({
  testDir: './e2e',
  testMatch: /.*\.spec\.ts/,
  timeout: 90_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [['list']],
  use: {
    baseURL: process.env.HELIX_UI_URL ?? 'http://localhost:3000',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    viewport: { width: 1440, height: 900 },
  },
})
