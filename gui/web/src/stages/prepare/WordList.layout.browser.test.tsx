import { composeStories } from "@storybook/react-vite";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import * as stories from "./WordList.stories";

const { LongWords, PhoneFilter } = composeStories(stories);

let canvas: HTMLElement | undefined;

afterEach(() => canvas?.remove());

it.each([
  ["long words", LongWords, 1280],
  ["a filtered phone list", PhoneFilter, 360],
] as const)("never scrolls sideways with %s", async (_name, Story, width) => {
  await page.viewport(width, 800);
  canvas = document.body.appendChild(document.createElement("div"));
  await Story.run({ canvasElement: canvas });
  const group = canvas.querySelector<HTMLElement>("[data-word-list]");
  expect(group?.clientWidth).toBeGreaterThan(0);
  expect(group?.scrollWidth).toBeLessThanOrEqual((group?.clientWidth ?? 0) + 1);
});
