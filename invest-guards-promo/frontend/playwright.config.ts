import { defineConfig, devices } from "@playwright/test";

// Smoke tests of the interface: the API is mocked in each test (page.route), no backend and no external requests.
const port = 4179;
export default defineConfig({
  testDir: "e2e",
  timeout: 30_000,
  fullyParallel: true,
  reporter: [["list"]],
  use: {
    baseURL: `http://127.0.0.1:${port}`,
    trace: "retain-on-failure",
    // A browser build already on the machine when `npm run test:browser:install` is not possible (offline).
    ...(process.env.PW_CHROMIUM_PATH && { launchOptions: { executablePath: process.env.PW_CHROMIUM_PATH } }),
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1360, height: 900 } } }],
  webServer: {
    command: `npx vite --host 127.0.0.1 --port ${port} --strictPort`,
    url: `http://127.0.0.1:${port}`,
    reuseExistingServer: false,
    // Nothing should reach a real API: requests not mocked by a test fail fast.
    env: { API_PROXY_TARGET: "http://127.0.0.1:9" },
  },
});
