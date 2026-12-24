import react from "@vitejs/plugin-react";
import { playwright } from "@vitest/browser-playwright";
import { defineConfig } from "vitest/config";
import type { BrowserCommand } from "vitest/node";

const launchOptions = process.env.PW_CHROME
  ? { executablePath: process.env.PW_CHROME }
  : {};
/** Needs `pointer: coarse` (a Safari viewport pan only exists on touch); it runs in the hasTouch instance only. */
const TOUCH = [
  "src/**/*.hostPan.layout.browser.test.tsx",
  "src/**/*.measureTouch.layout.browser.test.tsx",
];

/**
 * Cuts the page off from the server, or restores it. Only http(s) is aborted:
 * WebKit reads blobs through requests too, and `setOffline` hangs the runner.
 */
const cutNetwork: BrowserCommand<[cut: boolean]> = async ({ context }, cut) => {
  const served = /^https?:/;
  if (cut) await context.route(served, (route) => route.abort());
  else await context.unroute(served);
};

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
      commands: { cutNetwork },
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
