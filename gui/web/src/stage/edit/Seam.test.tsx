import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as stories from "./Seam.stories";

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

describe("Seam stories", () => {
  it("cut seam with keep story", async () => {
    const { canvasElement } = await show(stories.CutSeamWithKeep);
    const canvas = within(canvasElement);
    expect(await canvas.findByRole("button", { name: "Keep" })).toBeEnabled();
    expect(canvas.getByRole("group", { name: "Join type" })).toBeVisible();
    expect(canvas.getAllByText(/Trim the false start/)[0]).toBeVisible();
    expect(canvas.getByRole("spinbutton", { name: "Offset" })).toHaveAttribute(
      "aria-valuenow",
      "0",
    );
    expect(canvas.getByText("A/B needs the host app")).toBeVisible();
  });

  it("blocked story", async () => {
    const { canvasElement } = await show(stories.Blocked);
    expect(
      await within(canvasElement).findByRole("button", { name: "Keep" }),
    ).toBeGated();
  });

  it("split seam story", async () => {
    const { canvasElement } = await show(stories.SplitSeam);
    const canvas = within(canvasElement);
    expect(
      await canvas.findByRole("group", { name: "Join type" }),
    ).toBeVisible();
    expect(canvas.queryByRole("button", { name: "Keep" })).toBeNull();
  });

  it("crossfade inspector story", async () => {
    const { canvasElement } = await show(stories.CrossfadeInspector);
    expect(
      await within(canvasElement).findByRole("spinbutton", { name: "Length" }),
    ).toHaveAttribute("aria-valuemin", "1");
  });
});
