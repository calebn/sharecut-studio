import react from "@vitejs/plugin-react";
import { playwright } from "@vitest/browser-playwright";
import { defineConfig } from "vitest/config";

const launchOptions = process.env.PW_CHROME
  ? { executablePath: process.env.PW_CHROME }
  : {};
/** Needs `pointer: coarse` (a Safari viewport pan only exists on touch); it runs in the hasTouch instance only. */
const TOUCH = [
  "src/**/*.hostPan.layout.browser.test.tsx",
  "src/**/*.measureTouch.layout.browser.test.tsx",
];

export default defineConfig({
  plugins: [react()],
  optimizeDeps: { include: ["storybook/preview-api"] },
  test: {
    name: "stories",
    globals: true,
    include: ["src/**/*.browser.test.tsx"],
    setupFiles: ["./.storybook/vitest.setup.ts"],
    browser: {
      enabled: true,
      headless: true,
      provider: playwright({ launchOptions }),
      instances: [
        { browser: "chromium", exclude: TOUCH },
        {
          browser: "chromium",
          name: "chromium-touch",
          include: TOUCH,
          provider: playwright({
            launchOptions,
            contextOptions: { hasTouch: true },
          }),
        },
        {
          browser: "webkit",
          name: "webkit-inbox",
          include: ["src/record/inbox/**/*.browser.test.tsx"],
          provider: playwright(),
        },
      ],
    },
  },
});
