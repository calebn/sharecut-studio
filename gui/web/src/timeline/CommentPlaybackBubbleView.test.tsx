import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen } from "@testing-library/react";
import type { ComponentType } from "react";
import { describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { sampleComment } from "../test/fixtures";
import { CommentPlaybackBubbleView } from "./CommentPlaybackBubbleView";
import * as stories from "./CommentPlaybackBubbleView.stories";

describe("CommentPlaybackBubbleView", () => {
  it("renders the comment, positioned by start time and zoom, and calls onSelect", async () => {
    const onSelect = vi.fn();
    const comment = sampleComment({
      id: "a",
      author: "caleb",
      body: "Tighten the open",
      timeline_start: 12,
    });
    const { container } = render(
      <CommentPlaybackBubbleView
        comment={comment}
        zoomPxPerSec={10}
        onSelect={onSelect}
      />,
    );
    const button = screen.getByRole("button");
    expect(button).toHaveTextContent("caleb");
    expect(button).toHaveTextContent("Tighten the open");
    expectTip(button, "caleb: Tighten the open");
    expect((button as HTMLElement).style.left).toBe("120px");
    button.click();
    expect(onSelect).toHaveBeenCalledWith(comment);
    await expectNoA11yViolations(container);
  });

  it("truncates a long body to 79 characters plus an ellipsis, keeping the full body in the title", () => {
    const body = "x".repeat(120);
    const comment = sampleComment({ id: "a", author: "caleb", body });
    render(
      <CommentPlaybackBubbleView
        comment={comment}
        zoomPxPerSec={10}
        onSelect={vi.fn()}
      />,
    );
    const button = screen.getByRole("button");
    expect(
      button.querySelector(".comment-playback-bubble-body"),
    ).toHaveTextContent(`${"x".repeat(79)}…`);
    expectTip(button, `caleb: ${body}`);
  });

  it("renders nothing for a null comment", () => {
    const { container } = render(
      <CommentPlaybackBubbleView
        comment={null}
        zoomPxPerSec={10}
        onSelect={vi.fn()}
      />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});

setProjectAnnotations(preview);

const { Playing, LongBody, NoActiveComment } = composeStories(stories);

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

describe("CommentPlaybackBubbleView stories", () => {
  it("places the bubble and selects its comment", async () => {
    const canvasElement = await runStory(Playing);
    const button = canvasElement.querySelector(
      ".comment-playback-bubble",
    ) as HTMLElement;
    expect(button).toHaveStyle({ left: "60px" });
    button.click();
    expect(Playing.args.onSelect).toHaveBeenCalledWith(Playing.args.comment);
  });

  it("cuts a long body with an ellipsis", async () => {
    const canvasElement = await runStory(LongBody);
    const body = canvasElement.querySelector(".comment-playback-bubble-body");
    expect(body?.textContent).toBe(`${"x".repeat(79)}…`);
  });

  it("draws nothing without a comment", async () => {
    const canvasElement = await runStory(NoActiveComment);
    expect(canvasElement.querySelector(".comment-playback-bubble")).toBeNull();
  });
});
