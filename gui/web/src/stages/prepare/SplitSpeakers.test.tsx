import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { userEvent as storyUser } from "storybook/test";
import { describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as stories from "./SplitSpeakers.stories";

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

describe("SplitSpeakers stories", () => {
  it("prompt story", async () => {
    const { canvasElement } = await show(stories.Prompt);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("button", { name: "Split speakers for Track 1" }),
    ).toBeVisible();
  });

  it("splitting story", async () => {
    const { canvasElement } = await show(stories.Splitting);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("progressbar", { name: "Finding voices" }),
    ).toHaveAttribute("aria-valuetext", "About 1 min left");
  });

  it("name voices story", async () => {
    const { canvasElement } = await show(stories.NameVoices);
    const canvas = within(canvasElement);
    expect(canvas.getByRole("button", { name: "Hear voice 2" })).toBeVisible();
    const secondName = canvas.getAllByLabelText(/^Speaker name/)[1];
    if (!secondName) throw new Error("Expected second speaker name input");
    await storyUser.type(secondName, "Anneke");
    expect(canvas.getByRole("button", { name: "Hear Anneke" })).toBeVisible();
  });

  it("failed story", async () => {
    const { canvasElement } = await show(stories.Failed);
    const canvas = within(canvasElement);
    expect(canvas.getByText("Could not tell the voices apart.")).toBeVisible();
  });
});
