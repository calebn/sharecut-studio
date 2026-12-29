import { composeStories } from "@storybook/react-vite";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import * as storyModule from "./Timeline.stories";

const { HeadersFitTheirLanes } = composeStories(storyModule);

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
  await HeadersFitTheirLanes.run({
    canvasElement: host,
    globals: { theme: "light" },
  });
  await document.fonts.ready;
  return host;
}

describe("Timeline track headers", () => {
  it("fit inside their lanes", async () => {
    const canvas = await show(1280);
    const slots = canvas.querySelectorAll<HTMLElement>(".track-column-row");
    expect(slots).toHaveLength(3);
    for (const slot of slots) {
      const header = slot.querySelector<HTMLElement>(".sys-track");
      expect(header?.scrollHeight).toBeGreaterThan(0);
      expect(header?.scrollHeight ?? 0).toBeLessThanOrEqual(slot.clientHeight);
    }
  });
});
