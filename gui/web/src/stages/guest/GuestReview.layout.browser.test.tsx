import { composeStories } from "@storybook/react-vite";
import { screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import * as stories from "./GuestReview.stories";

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

it("fits a commenter's phone screen without sideways scroll", async () => {
  await page.viewport(390, 844);
  await show(S.CommenterPhone);
  expect(
    await screen.findByRole("button", { name: /^Comment at/ }),
  ).toBeVisible();
  expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
    window.innerWidth,
  );
});

it("keeps the role hint on screen and above what it points at", async () => {
  await page.viewport(390, 844);
  await show(S.FirstVisitRoleHint);
  const note = await screen.findByRole("note");
  const comment = await screen.findByRole("button", { name: /^Comment at/ });
  const row = screen.getByRole("button", { name: /^Show\b.*\bcomments?/ });
  await expect
    .poll(() => {
      const bubble = note.getBoundingClientRect();
      return (
        bubble.left >= 0 &&
        bubble.right <= window.innerWidth &&
        bubble.bottom <= comment.getBoundingClientRect().top &&
        bubble.bottom <= row.getBoundingClientRect().top
      );
    })
    .toBe(true);
});
