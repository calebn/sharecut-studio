import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { userEvent as storyUser } from "storybook/test";
import { describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import * as stories from "./SegmentedControl.stories";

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

describe("SegmentedControl stories", () => {
  it("default story", async () => {
    const { canvasElement } = await show(stories.Default);
    const canvas = within(canvasElement);
    await storyUser.click(canvas.getByRole("button", { name: "FX" }));
    expect(canvas.getByRole("button", { name: "FX" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(canvas.getByRole("button", { name: "Mix" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });
});
