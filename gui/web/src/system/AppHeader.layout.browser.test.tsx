import { composeStories } from "@storybook/react-vite";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import * as storyModule from "./AppHeader.stories";

const { Host } = composeStories(storyModule);

let host: HTMLElement | undefined;

afterEach(() => {
  host?.remove();
  host = undefined;
});

async function show(width: number) {
  await page.viewport(width, 800);
  host = document.createElement("div");
  host.id = "storybook-root";
  document.body.appendChild(host);
  await Host.run({ canvasElement: host, globals: { theme: "light" } });
  await document.fonts.ready;
  return host;
}

describe("AppHeader stage labels on a wide header", () => {
  it("keeps every unselected tab's label readable", async () => {
    const canvas = await show(1280);
    const header = canvas.querySelector(".sys-app-header-host");
    expect(header?.getBoundingClientRect().width).toBeGreaterThan(1100);
    const labels = canvas.querySelectorAll(
      '[role="tab"][aria-selected="false"] .sys-stage-label',
    );
    expect(labels.length).toBeGreaterThan(0);
    for (const label of labels) {
      expect(label.getBoundingClientRect().width).toBeGreaterThan(24);
    }
  });
});
