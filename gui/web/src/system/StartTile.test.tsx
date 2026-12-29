import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import * as stories from "./StartTile.stories";

setProjectAnnotations(preview);

const { ImportRest, Large240, DragHover, Disabled } = composeStories(stories);

async function runStory(story: object) {
  const Story = story as ComponentType & {
    args: object;
    play?: (context: object) => unknown;
  };
  for (const arg of Object.values(Story.args))
    (arg as { mockClear?: () => void } | undefined)?.mockClear?.();
  const { container } = render(<Story />);
  await Story.play?.({ canvasElement: container, args: Story.args });
  return container;
}

describe("StartTile stories", () => {
  it("runs on click", async () => {
    const canvasElement = await runStory(ImportRest);
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: /^Import audio/ }),
    );
    expect(ImportRest.args.onActivate).toHaveBeenCalledOnce();
  });

  it("takes its size class", async () => {
    const canvasElement = await runStory(Large240);
    expect(
      within(canvasElement).getByRole("button", { name: /^Import audio/ }),
    ).toHaveClass("sys-start--240");
  });

  it("says how many files a drop adds", async () => {
    const canvasElement = await runStory(DragHover);
    expect(
      within(canvasElement).getByText("Drop to add 3 files"),
    ).toBeVisible();
  });

  it("names why it is off and does not run", async () => {
    const canvasElement = await runStory(Disabled);
    const canvas = within(canvasElement);
    const tile = canvas.getByRole("button", { name: /^Record/ });
    expect(tile).toHaveAttribute("aria-disabled", "true");
    expect(tile).toHaveAccessibleName(/Finish the current save first\./);
    await userEvent.click(tile);
    expect(Disabled.args.onActivate).not.toHaveBeenCalled();
  });
});
