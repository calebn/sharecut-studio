import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { cleanup, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import preview from "../../../.storybook/preview";
import * as reviewHostStories from "./ReviewHost.stories";

setProjectAnnotations(preview);
const S = composeStories(reviewHostStories);

let canvasElement: HTMLElement;
afterEach(() => {
  cleanup();
  canvasElement.remove();
});

async function show(story: typeof S.Default, width: number) {
  await page.viewport(width, 800);
  canvasElement = document.body.appendChild(document.createElement("div"));
  await story.run({ canvasElement });
  return within(canvasElement);
}

describe("guest Review on a phone", () => {
  it.each([
    "GuestCommenterTranscriptPending",
    "GuestCommenterTranscriptFailure",
    "GuestCommenterEmpty",
  ] as const)(
    "keeps the overview and Comment at usable in %s",
    async (name) => {
      const canvas = await show(S[name], 360);
      expect(
        await canvas.findByRole("slider", { name: "Episode overview" }),
      ).toBeVisible();
      expect(
        await canvas.findByRole("button", { name: /^Comment at/ }),
      ).toBeEnabled();
    },
  );

  it("offers a Viewer the overview and no Comment at", async () => {
    const canvas = await show(S.GuestViewerTranscriptWordsUnavailable, 360);
    expect(
      await canvas.findByRole("slider", { name: "Episode overview" }),
    ).toBeVisible();
    expect(canvas.queryByRole("button", { name: /^Comment at/ })).toBeNull();
  });
});

it("floats the selection bar inside the viewport, clear of the word", async () => {
  const canvas = await show(S.GuestCommenterSelection, 1280);
  const word = canvasElement.querySelector<HTMLElement>(
    ".sys-script-word[data-selected]",
  );
  if (!word) throw new Error("no selected word");
  const bar = canvas.getByRole("toolbar", { name: "Selection actions" });
  await expect
    .poll(() => {
      const box = bar.getBoundingClientRect();
      const sel = word.getBoundingClientRect();
      return (
        box.width > 0 &&
        box.left >= 0 &&
        box.right <= window.innerWidth &&
        (box.bottom <= sel.top ||
          box.top >= sel.bottom ||
          box.right <= sel.left ||
          box.left >= sel.right)
      );
    })
    .toBe(true);
});
