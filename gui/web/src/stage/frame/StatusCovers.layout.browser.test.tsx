import { composeStories } from "@storybook/react-vite";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import * as stories from "./StatusCovers.stories";

const composed = composeStories(stories);

let host: HTMLElement | undefined;

afterEach(() => {
  host?.remove();
  host = undefined;
  document.documentElement.style.fontSize = "";
});

async function button(story: keyof typeof composed, name: string) {
  await page.viewport(390, 844);
  host = document.body.appendChild(document.createElement("div"));
  await composed[story].run({ canvasElement: host });
  await document.fonts.ready;
  const box = page
    .elementLocator(host)
    .getByRole("button", { name, exact: true })
    .element()
    .getBoundingClientRect();
  expect(box.width).toBeGreaterThan(0);
  return box;
}

it.each(["HostAsleepLargeText", "YouAreOfflineLargeText"] as const)(
  "%s keeps Try now in the window",
  async (story) => {
    const box = await button(story, "Try now");
    expect(box.left).toBeGreaterThanOrEqual(0);
    expect(box.right).toBeLessThanOrEqual(window.innerWidth);
    expect(box.bottom).toBeLessThanOrEqual(window.innerHeight);
  },
);

it("keeps Open in the window for a very long episode name", async () => {
  const box = await button("NotServedLongName", `Open ${"Rosa".repeat(20)}`);
  expect(box.left).toBeGreaterThanOrEqual(0);
  expect(box.right).toBeLessThanOrEqual(window.innerWidth);
});
