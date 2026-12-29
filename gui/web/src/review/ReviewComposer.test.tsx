import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import * as stories from "./ReviewComposer.stories";

setProjectAnnotations(preview);

const { Empty, EmptyingATypedPin } = composeStories(stories);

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

describe("ReviewComposer stories", () => {
  it("gates Post until there is text and posts on Enter", async () => {
    const canvasElement = await runStory(Empty);
    const canvas = within(canvasElement);
    expect(canvas.getByRole("button", { name: "Post" })).toBeGated();
    await userEvent.type(
      canvas.getByRole("textbox", { name: "Comment" }),
      "Lose the cough{Enter}",
    );
    expect(Empty.args.onSubmit).toHaveBeenCalledOnce();
  });

  it("unpins when a typed comment is emptied", async () => {
    const canvasElement = await runStory(EmptyingATypedPin);
    const canvas = within(canvasElement);
    const field = canvas.getByRole("textbox", { name: "Comment" });
    await userEvent.type(field, "Hm");
    expect(EmptyingATypedPin.args.onAnchor).toHaveBeenCalledWith("pin");
    expect(
      canvas.getByRole("button", {
        name: "Pinned at 12:04. Move to the playhead",
      }),
    ).toBeVisible();
    await userEvent.clear(field);
    expect(
      canvas.getByRole("button", {
        name: "Comment at 12:04, follows the playhead. Pin it here",
      }),
    ).toBeVisible();
  });
});
