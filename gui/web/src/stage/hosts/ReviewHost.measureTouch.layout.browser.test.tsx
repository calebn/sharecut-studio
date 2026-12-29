import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as reviewHostStories from "./ReviewHost.stories";

setProjectAnnotations(preview);
const { GuestCommenterSelection } = composeStories(reviewHostStories);

it("keeps the selection bar's buttons at the touch size", async () => {
  expect(window.matchMedia("(pointer: coarse)").matches).toBe(true);
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await GuestCommenterSelection.run({ canvasElement });
  const bar = within(canvasElement).getByRole("toolbar", {
    name: "Selection actions",
  });
  const min = Number.parseFloat(
    getComputedStyle(bar).getPropertyValue("--touch-min"),
  );
  const rem = Number.parseFloat(
    getComputedStyle(document.documentElement).fontSize,
  );
  for (const button of within(bar).getAllByRole("button")) {
    const rect = button.getBoundingClientRect();
    expect(rect.width).toBeGreaterThanOrEqual(min * rem - 0.5);
    expect(rect.height).toBeGreaterThanOrEqual(min * rem - 0.5);
  }
  canvasElement.remove();
});
