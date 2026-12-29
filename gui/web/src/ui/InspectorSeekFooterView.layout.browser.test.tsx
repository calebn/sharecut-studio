import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { expect, it } from "vitest";
import { page } from "vitest/browser";
import preview from "../../.storybook/preview";
import * as stories from "./InspectorSeekFooterView.stories";

setProjectAnnotations(preview);
const { PhoneWidth } = composeStories(stories);

it("fits the 360 px inspector without sideways scroll", async () => {
  await page.viewport(360, 800);
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await PhoneWidth.run({ canvasElement });
  await document.fonts.ready;
  const inspector = canvasElement.querySelector(".modifier-inspector");
  if (!(inspector instanceof HTMLElement))
    throw new Error("The inspector did not render.");
  expect(inspector.clientWidth).toBeGreaterThan(0);
  expect(inspector.scrollWidth).toBeLessThanOrEqual(inspector.clientWidth);
  canvasElement.remove();
});
