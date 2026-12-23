import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir: "e2e",
  workers: 1,
  timeout: 60000,
  use: {
    baseURL: process.env.DEMO_E2E_URL || "http://127.0.0.1:5178",
    channel: "chrome",
    viewport: { width: 1440, height: 960 },
  },
  webServer: process.env.DEMO_E2E_URL
    ? []
    : [
        {
          command:
            'cd .. && "${DEMO_PYTHON:-.venv/bin/python}" -m server.dev --fake --port 8018',
          url: "http://127.0.0.1:8018/api/health",
          reuseExistingServer: false,
          timeout: 60000,
        },
        {
          command: "DEMO_API=http://127.0.0.1:8018 npm run dev -- --port 5178",
          url: "http://127.0.0.1:5178",
          reuseExistingServer: false,
          timeout: 60000,
        },
      ],
});
