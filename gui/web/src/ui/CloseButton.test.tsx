import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { CloseButton } from "./CloseButton";
import * as stories from "./CloseButton.stories";

describe("CloseButton", () => {
  it("is named Close and defaults to a type=button with the Esc hint", () => {
    render(<CloseButton />);
    const button = screen.getByRole("button", { name: "Close" });
    expect(button).toHaveAttribute("type", "button");
    expectTip(button, "Close (Esc)");
  });

  it("appends a custom className to the shared dialog-close class", () => {
    render(<CloseButton className="x" />);
    expect(screen.getByRole("button", { name: "Close" })).toHaveClass(
      "ui-control dialog-close x",
    );
  });

  it("lets a custom title override the default", () => {
    render(<CloseButton tip="Dismiss" />);
    expectTip(screen.getByRole("button", { name: "Close" }), "Dismiss");
  });

  it("is axe-clean", async () => {
    const { container } = render(<CloseButton />);
    await expectNoA11yViolations(container);
  });
});

setProjectAnnotations(preview);

const { Default } = composeStories(stories);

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

describe("CloseButton stories", () => {
  it("runs its click and carries the Escape tip", async () => {
    const canvasElement = await runStory(Default);
    const button = within(canvasElement).getByRole("button", {
      name: "Close",
    });
    await userEvent.click(button);
    expect(Default.args.onClick).toHaveBeenCalledOnce();
    expect(button).toHaveAttribute("data-tip", "Close (Esc)");
  });
});
