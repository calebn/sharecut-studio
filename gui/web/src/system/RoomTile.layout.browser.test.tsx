import { composeStories } from "@storybook/react-vite";
import { screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import * as stories from "./RoomTile.stories";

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

it("fits every tile's content at phone widths", async () => {
  await page.viewport(390, 844);
  await show(S.PhoneWidth);
  const tiles = screen.getAllByRole("group");
  expect(tiles.length).toBeGreaterThan(0);
  for (const tile of tiles) {
    expect(tile.clientHeight).toBeGreaterThan(0);
    expect(tile.scrollHeight).toBeLessThanOrEqual(tile.clientHeight + 1);
  }
});
