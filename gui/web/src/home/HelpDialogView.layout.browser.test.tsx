import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import * as stories from "./HelpDialogView.stories";

setProjectAnnotations(preview);
const { Popover } = composeStories(stories);

let host: HTMLElement | undefined;

afterEach(() => {
  host?.remove();
  host = undefined;
});

async function show(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  host = document.body.appendChild(document.createElement("div"));
  await Story.run({ canvasElement: host });
  return host;
}

describe("HelpDialogView popover", () => {
  it("sits at its anchor and stays inside the viewport", async () => {
    const canvas = await show(Popover);
    const dialog = within(document.body).getByRole("dialog", { name: "Help" });
    const panel = dialog.closest(".help-sheet-panel");
    const anchor = canvas.querySelector("[data-story-anchor]");
    if (!panel || !anchor) throw new Error("Popover panel or anchor missing");
    const rootPx = Number.parseFloat(
      getComputedStyle(document.documentElement).fontSize,
    );
    // Mirror visualViewportBox; innerWidth would also count a scrollbar.
    const vv = window.visualViewport;
    const minLeft = (vv?.offsetLeft ?? 0) + 0.5 * rootPx;
    const maxRight = minLeft + (vv?.width ?? window.innerWidth) - rootPx;
    const anchorLeft = anchor.getBoundingClientRect().left;
    const rect = panel.getBoundingClientRect();
    expect(rect.width).toBeGreaterThan(0);
    expect(rect.left).toBeGreaterThanOrEqual(minLeft - 0.5);
    expect(rect.right).toBeLessThanOrEqual(maxRight + 0.5);
    if (anchorLeft + rect.width <= maxRight) {
      expect(rect.left).toBeCloseTo(anchorLeft, 0);
    } else {
      expect(rect.right).toBeCloseTo(maxRight, 0);
    }
  });
});
