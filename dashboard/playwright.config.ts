import { defineConfig, devices } from "@playwright/test";

// Uçtan uca testler: gerçek FastAPI (DRY_RUN, ayrı E2E veritabanı, demo verisi) + panelin üretim derlemesi.
// Çalıştırma: E2E_DATABASE_URL=postgresql+psycopg://... npm run e2e -- --trace off
const API_PORT = process.env.E2E_API_PORT ?? "8100";
const WEB_PORT = process.env.E2E_WEB_PORT ?? "3100";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1, // senaryolar aynı veritabanı durumunu sırayla değiştirir
  retries: 0,
  timeout: 30_000,
  expect: { timeout: 10_000 },
  reporter: [["list"]],
  use: {
    baseURL: `http://127.0.0.1:${WEB_PORT}`,
    locale: "tr-TR",
    timezoneId: "Europe/Istanbul",
    ...devices["Desktop Chrome"],
    ...(process.env.CHROMIUM_PATH ? { launchOptions: { executablePath: process.env.CHROMIUM_PATH } } : {}),
  },
  webServer: [
    {
      command: "bash e2e/start-api.sh",
      url: `http://127.0.0.1:${API_PORT}/health`,
      timeout: 120_000,
      reuseExistingServer: false,
      stdout: "pipe",
      env: { E2E_API_PORT: API_PORT },
    },
    {
      command: "bash e2e/start-dashboard.sh",
      url: `http://127.0.0.1:${WEB_PORT}/login`,
      timeout: 240_000,
      reuseExistingServer: false,
      env: { E2E_API_PORT: API_PORT, E2E_WEB_PORT: WEB_PORT },
    },
  ],
});
