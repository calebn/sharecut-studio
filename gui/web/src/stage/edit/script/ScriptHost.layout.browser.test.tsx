import { composeStories } from "@storybook/react-vite";
import { screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import * as stories from "./ScriptHost.stories";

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

it("centres the Transcribing label on its glyph inside the Script header", async () => {
  await page.viewport(1280, 800);
  await show(S.TranscribingOverWords);
  const label = await screen.findByText("Transcribing");
  expect(label).toBeVisible();
  const glyph = label.closest(".sys-status-line")?.querySelector(".sys-glyph");
  const header = label.closest(".sys-script-header");
  if (!glyph || !header)
    throw new Error("Expected the status line in a header");
  const row = label.getBoundingClientRect();
  const mark = glyph.getBoundingClientRect();
  expect(
    Math.abs(row.top + row.height / 2 - (mark.top + mark.height / 2)),
  ).toBeLessThan(4);
  expect(row.bottom).toBeLessThanOrEqual(header.getBoundingClientRect().bottom);
});
