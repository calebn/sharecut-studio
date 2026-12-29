import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import { expectNoA11yViolations } from "../../test/a11y";
import { UNAVAILABLE_REASON } from "../../utils/disabledReason";
import { EmptySessionView } from "./EmptySessionView";
import * as stories from "./EmptySessionView.stories";

function setup(over = false, fileCount = 1) {
  const props = {
    onDragOver: vi.fn(),
    onDragLeave: vi.fn(),
    onDrop: vi.fn(),
    onImport: vi.fn(),
    onRecord: vi.fn(),
  };
  const view = render(
    <EmptySessionView over={over} fileCount={fileCount} {...props} />,
  );
  return { ...props, ...view };
}

describe("EmptySessionView", () => {
  it("offers Import audio and Record and no coach text", async () => {
    const { onImport, onRecord } = setup();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /^Import audio/ }));
    await user.click(screen.getByRole("button", { name: /^Record/ }));
    expect(onImport).toHaveBeenCalledOnce();
    expect(onRecord).toHaveBeenCalledOnce();
    expect(screen.queryByText(/one file per speaker/i)).toBeNull();
    expect(screen.queryByRole("button", { name: "Got it" })).toBeNull();
  });

  it("takes dropped audio on the tiles' area and words the drop", () => {
    const { onDrop, onDragOver } = setup(true, 3);
    const area = screen.getByRole("region", { name: "Start" }).parentElement;
    if (!area) throw new Error("no drop area");
    fireEvent.dragOver(area);
    fireEvent.drop(area);
    expect(onDragOver).toHaveBeenCalledOnce();
    expect(onDrop).toHaveBeenCalledOnce();
    expect(
      screen.getByRole("button", { name: /Drop to add 3 files/ }),
    ).toBeInTheDocument();
  });

  it("says one file per person works best, and describes the Start group with it", () => {
    setup();
    const hint = screen.getByText("One file per person works best.");
    expect(hint).toBeVisible();
    const start = screen.getByRole("region", { name: "Start" });
    expect(start).toHaveAccessibleDescription(
      "One file per person works best.",
    );
    expect(hint.tagName).toBe("P");
  });

  it("frames the tiles in one centered dashed drop target with a waveform glyph", () => {
    const { container } = setup();
    const target = container.querySelector(".empty-session-target");
    expect(target).not.toBeNull();
    expect(target).toContainElement(
      screen.getByRole("button", { name: /^Import audio/ }),
    );
    expect(target).toContainElement(
      screen.getByRole("button", { name: /^Record/ }),
    );
    expect(target).toContainElement(
      screen.getByText("One file per person works best."),
    );
    expect(target?.querySelector("svg[aria-hidden='true']")).not.toBeNull();
    expect(target).not.toHaveAttribute("data-over", "true");
  });

  it("marks the target while files are dragged over it", () => {
    const { container } = setup(true, 3);
    expect(container.querySelector(".empty-session-target")).toHaveAttribute(
      "data-over",
      "true",
    );
  });

  it("stacks 64 px tiles on a phone", () => {
    const { container } = render(
      <EmptySessionView
        over={false}
        fileCount={1}
        phone
        onDragOver={vi.fn()}
        onDragLeave={vi.fn()}
        onDrop={vi.fn()}
        onImport={vi.fn()}
        onRecord={vi.fn()}
      />,
    );
    expect(
      container.querySelector(".empty-session-target--phone"),
    ).not.toBeNull();
    expect(container.querySelectorAll(".sys-start--phone-stack")).toHaveLength(
      2,
    );
  });

  it("has no accessibility violations", async () => {
    const { container } = setup();
    await expectNoA11yViolations(container);
  });

  it.each(["", "   "])(
    "keeps Record disabled with UNAVAILABLE_REASON for blank recordDisabledReason %j",
    async (blank) => {
      const onRecord = vi.fn();
      render(
        <EmptySessionView
          over={false}
          fileCount={1}
          recordDisabledReason={blank}
          onDragOver={vi.fn()}
          onDragLeave={vi.fn()}
          onDrop={vi.fn()}
          onImport={vi.fn()}
          onRecord={onRecord}
        />,
      );
      const record = screen.getByRole("button", { name: /^Record/ });
      expect(record).toHaveAttribute("aria-disabled", "true");
      expect(screen.getByText(UNAVAILABLE_REASON)).toBeVisible();
      await userEvent.click(record);
      expect(onRecord).not.toHaveBeenCalled();
    },
  );
});

setProjectAnnotations(preview);

const { Desktop } = composeStories(stories);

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

describe("EmptySessionView stories", () => {
  it("runs Import and Record", async () => {
    const canvasElement = await runStory(Desktop);
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: /^Import audio/ }),
    );
    expect(Desktop.args.onImport).toHaveBeenCalledOnce();
    await userEvent.click(canvas.getByRole("button", { name: /^Record/ }));
    expect(Desktop.args.onRecord).toHaveBeenCalledOnce();
  });
});
