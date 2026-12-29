import { composeStories } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import * as storyModule from "./EpisodeFile.stories";

const { ExportedWithPartsPhone } = composeStories(storyModule);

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
  await ExportedWithPartsPhone.run({
    canvasElement: host,
    globals: { theme: "light" },
  });
  await document.fonts.ready;
  return host;
}

describe("EpisodeFile Parts on a phone", () => {
  it("do not scroll sideways", async () => {
    const canvas = await show(360);
    const parts = within(canvas).getByRole("group", { name: "Parts" });
    expect(parts.clientWidth).toBeGreaterThan(0);
    expect(parts.scrollWidth).toBeLessThanOrEqual(parts.clientWidth);
  });
});
