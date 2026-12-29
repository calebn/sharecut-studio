import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import * as stories from "./SoloChip.stories";

describe("SoloChip stories", () => {
  setProjectAnnotations(preview);
  const composed = composeStories(stories);
  const canvases: HTMLElement[] = [];

  afterEach(() => {
    for (const canvas of canvases.splice(0)) canvas.remove();
  });

  async function show(name: keyof typeof composed) {
    const canvasElement = document.body.appendChild(
      document.createElement("div"),
    );
    canvases.push(canvasElement);
    await composed[name].run({ canvasElement });
    return { canvasElement, canvas: within(canvasElement) };
  }

  it("offers to clear the solo of a soloed episode", async () => {
    const { canvas } = await show("Soloed");
    expect(
      await canvas.findByRole("button", { name: /Clear solo/ }),
    ).toBeVisible();
  });
});
