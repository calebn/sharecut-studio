import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { expect, it } from "vitest";
import { page } from "vitest/browser";
import preview from "../../.storybook/preview";
import * as stories from "./Toast.stories";

setProjectAnnotations(preview);
const { LargeTextPhone } = composeStories(stories);

it("keeps a large-text toast and its actions within a quarter of the screen", async () => {
  await page.viewport(390, 844);
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await LargeTextPhone.run({ canvasElement });
  await document.fonts.ready;
  const canvas = within(canvasElement);
  expect(canvas.getByText("Removed Closing thoughts")).toBeVisible();
  expect(canvas.getByRole("button", { name: "Undo" })).toBeVisible();
  expect(canvas.getByRole("button", { name: "Dismiss" })).toBeVisible();
  const card = canvasElement.querySelector<HTMLElement>(".ui-toast");
  if (!card) throw new Error("no toast");
  expect(card.getBoundingClientRect().width).toBeGreaterThan(0);
  // The layout height: the box of a card that still slides in is off by a rounding error.
  expect(card.offsetHeight).toBeLessThanOrEqual(window.innerHeight / 4);
  canvasElement.remove();
});
