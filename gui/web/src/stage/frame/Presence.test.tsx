import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as stories from "./Presence.stories";

setProjectAnnotations(preview);

async function show(story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  canvasElement.dataset.storyCanvas = "";
  await story.run({ canvasElement });
  return canvasElement;
}

afterEach(() => {
  for (const canvas of document.querySelectorAll("[data-story-canvas]"))
    canvas.remove();
});

const S = composeStories(stories);

describe("frame presence as a folded pill", () => {
  it("draws only the Following pill, which stops following", async () => {
    await show(S.FollowingFolded);
    expect(
      screen.queryByRole("button", { name: "Rosa, Commenter, Review, 23:14" }),
    ).toBeNull();
    expect(screen.queryByRole("button", { name: "+2 more" })).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Stop following Rosa" }),
    );
    expect(S.FollowingFolded.args.onUnfollow).toHaveBeenCalledTimes(1);
  });

  it("draws nothing while nobody is followed", async () => {
    const canvas = await show(S.FollowingFoldedIdle);
    expect(canvas.querySelector(".avatar-header")).toBeNull();
  });
});
