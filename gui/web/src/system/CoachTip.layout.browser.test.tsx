import { composeStories } from "@storybook/react-vite";
import { screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import { COACH_TIPS } from "../utils/coachTip";
import * as stories from "./CoachTip.stories";

const S = composeStories(stories);

async function show(story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  canvasElement.dataset.storyCanvas = "";
  await story.run({ canvasElement });
  return canvasElement;
}

afterEach(() => {
  for (const canvas of document.querySelectorAll("[data-story-canvas]"))
    canvas.remove();
});

it("places the trim hint clear of the trim handle", async () => {
  await page.viewport(1280, 800);
  const canvas = await show(S.TrimHint);
  const note = await screen.findByRole("note");
  expect(note).toHaveTextContent(COACH_TIPS.trim);
  expect(screen.getByRole("button", { name: "Dismiss hint" })).toBeVisible();
  const handle = canvas.querySelector(".trim-handle.in");
  const tip = document.querySelector(".sys-coach-tip");
  if (!handle || !tip) throw new Error("Expected the tip and the trim handle");
  await expect
    .poll(() => {
      const a = tip.getBoundingClientRect();
      const b = handle.getBoundingClientRect();
      return (
        a.right <= b.left ||
        a.left >= b.right ||
        a.bottom <= b.top ||
        a.top >= b.bottom
      );
    })
    .toBe(true);
});
