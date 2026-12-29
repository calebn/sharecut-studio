import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { describe, expect, it } from "vitest";
import preview from "../../../../.storybook/preview";
import * as stories from "./ListenLinkRow.stories";

setProjectAnnotations(preview);

const { ShareSheet } = composeStories(stories);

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

describe("ListenLinkRow stories", () => {
  it("shares the listen link", async () => {
    const canvasElement = await runStory(ShareSheet);
    const view = within(canvasElement);
    const btn = view.getByRole("button", { name: "Share listen link" });
    await userEvent.click(btn);
    await waitFor(() =>
      expect(ShareSheet.args.options?.onShare).toHaveBeenCalledWith(
        "link",
        "listen-story-1",
        "Link",
        "https://share.example.app/r/listen-story-1",
      ),
    );
  });
});
