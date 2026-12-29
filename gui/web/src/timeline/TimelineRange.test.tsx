import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen } from "@testing-library/react";
import type { ComponentType } from "react";
import { describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import { expectNoA11yViolations } from "../test/a11y";
import { at, first } from "../test/at";
import { partial, rule } from "../test/cssRules";
import { sampleComment } from "../test/fixtures";
import { AuditionOverlay } from "./AuditionOverlay";
import { CommentSelectionOverlay } from "./CommentSelectionOverlay";
import * as stories from "./TimelineRange.stories";

describe("timeline range overlays", () => {
  it("uses readable text ink for the audition label over its tinted range", () => {
    expect(rule(partial("layout.css"), ".audition-overlay-label")).toMatch(
      /color:\s*var\(--color-text-secondary\)/,
    );
  });

  it("draws .range-overlay with border-box sizing, 2 px edges, and selection fill", () => {
    const css = rule(partial("layout.css"), ".range-overlay");
    expect(css).toMatch(/box-sizing:\s*border-box/);
    expect(css).toMatch(/background:\s*var\(--color-selection-subtle\)/);
    expect(css).toMatch(/border-inline-width:\s*0\.125rem/);
    expect(css).toMatch(/border-inline-color:\s*var\(--color-selection\)/);
  });
  it("positions an audition range and keeps a short range visible", async () => {
    const { container } = render(
      <main>
        <AuditionOverlay
          startSec={2}
          endSec={10}
          zoomPxPerSec={20}
          height={120}
          label="Preview range"
        />
        <AuditionOverlay
          startSec={2}
          endSec={2}
          zoomPxPerSec={20}
          height={120}
        />
      </main>,
    );
    const overlays =
      container.querySelectorAll<HTMLElement>(".audition-overlay");
    const range = first(overlays);
    const point = at(overlays, 1);
    expect(range.style.left).toBe("40px");
    expect(range.style.width).toBe("160px");
    expect(range.textContent).toBe("Preview range");
    expect(point.style.width).toBe("3px");
    await expectNoA11yViolations(container);
  });

  it("names an audition range that draws no label, and gives it no tip", () => {
    const range = { startSec: 2, endSec: 10, height: 120 };
    const { container } = render(
      <>
        <AuditionOverlay {...range} zoomPxPerSec={5} label="Preview range" />
        <AuditionOverlay {...range} zoomPxPerSec={5} />
        <AuditionOverlay {...range} zoomPxPerSec={20} label="Preview range" />
        <CommentSelectionOverlay
          comment={sampleComment({ timeline_start: 5 })}
          zoomPxPerSec={20}
          height={120}
        />
      </>,
    );
    expect(
      screen.getAllByRole("img", { name: /Preview range|2\.0–10\.0s/ }),
    ).toHaveLength(2);
    const wide = at(
      container.querySelectorAll<HTMLElement>(".audition-overlay"),
      2,
    );
    expect(wide).not.toHaveAttribute("role");
    expect(wide).not.toHaveAttribute("aria-label");
    expect(container.querySelector("[data-tip]")).toBeNull();
  });

  it("positions a comment span and centers a point pin", async () => {
    const { container } = render(
      <main>
        <CommentSelectionOverlay
          comment={sampleComment({
            timeline_start: 4,
            timeline_end: 9,
          })}
          zoomPxPerSec={20}
          height={120}
        />
        <CommentSelectionOverlay
          comment={sampleComment({ timeline_start: 5 })}
          zoomPxPerSec={20}
          height={120}
        />
      </main>,
    );
    const span = container.querySelector<HTMLElement>(
      ".comment-selection-overlay.span",
    );
    const pin = container.querySelector<HTMLElement>(
      ".comment-selection-overlay.pin",
    );
    expect(span?.style.left).toBe("80px");
    expect(span?.style.width).toBe("100px");
    expect(pin?.style.left).toBe("98px");
    expect(pin?.style.width).toBe("4px");
    await expectNoA11yViolations(container);
  });
});

setProjectAnnotations(preview);

const { AuditionRange, SelectedCommentSpan, SelectedCommentPin } =
  composeStories(stories);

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

describe("TimelineRange stories", () => {
  it("places and labels the preview range", async () => {
    const canvasElement = await runStory(AuditionRange);
    const range = canvasElement.querySelector(
      ".audition-overlay",
    ) as HTMLElement;
    expect(range.style.left).toBe("40px");
    expect(range.style.width).toBe("160px");
    expect(range.textContent).toBe("Preview range");
  });

  it("places a selected comment span", async () => {
    const canvasElement = await runStory(SelectedCommentSpan);
    const selection = canvasElement.querySelector(
      ".comment-selection-overlay.span",
    ) as HTMLElement;
    expect(selection.style.left).toBe("80px");
    expect(selection.style.width).toBe("100px");
  });

  it("centres a narrow overlay on a selected comment pin", async () => {
    const canvasElement = await runStory(SelectedCommentPin);
    const selection = canvasElement.querySelector(
      ".comment-selection-overlay.pin",
    ) as HTMLElement;
    expect(selection.style.left).toBe("98px");
    expect(selection.style.width).toBe("4px");
  });
});
