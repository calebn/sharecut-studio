import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as storyModule from "./WordPointInspector.stories";

setProjectAnnotations(preview);
const composed = composeStories(storyModule);

async function runStory(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return canvasElement;
}

describe("WordPointInspector", () => {
  it("meters a low-confidence word at two dots or fewer", async () => {
    const canvas = within(await runStory(composed.WordLowConfidence));
    expect(
      await canvas.findByRole("img", { name: /^Confidence [0-2] of 5$/ }),
    ).toBeVisible();
  });
});
