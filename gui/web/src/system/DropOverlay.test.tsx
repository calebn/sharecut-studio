import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import { describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import * as stories from "./DropOverlay.stories";

setProjectAnnotations(preview);

async function show(
  story: (typeof stories)[Exclude<keyof typeof stories, "default">],
) {
  const Story = composeStory({ ...story, play: undefined }, stories.default);
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return {
    canvasElement,
    args: Story.args as NonNullable<typeof stories.default.args> &
      Record<string, unknown>,
  };
}

describe("DropOverlay stories", () => {
  it("new tracks story", async () => {
    const { canvasElement } = await show(stories.NewTracks);
    expect(canvasElement.querySelector(".sys-drop")).toHaveAttribute(
      "aria-hidden",
      "true",
    );
  });
});
