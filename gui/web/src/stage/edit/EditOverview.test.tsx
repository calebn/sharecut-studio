import { act, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import {
  minimalProject,
  pendingEditView,
  sampleComment,
} from "../../test/fixtures";
import { EditOverview } from "./EditOverview";

describe("EditOverview", () => {
  beforeEach(() => {
    useDawStore
      .getState()
      .hydrate(
        "/tmp/overview/ep.sharecut",
        minimalProject({ timeline_duration_sec: 1000 }),
      );
    useDawStore.setState({ playheadSec: 0 });
  });

  it("isolates 60 fps playhead updates from mark derivation and SVG mark DOM nodes while keeping ARIA live", async () => {
    let pendingReads = 0;
    let commentReads = 0;
    const pendingEdits = Array.from({ length: 500 }, (_, i) => {
      const start = i * 1.9 + 1;
      const base = pendingEditView({
        id: `pe-${i}`,
        timeline_start: start,
        timeline_end: start + 0.5,
      });
      if (i !== 0) return base;
      return {
        ...base,
        get timeline_start() {
          pendingReads += 1;
          return start;
        },
      };
    });
    const baseComment = sampleComment({ id: "c1", timeline_start: 120 });
    const comments = [
      {
        ...baseComment,
        get timeline_start() {
          commentReads += 1;
          return 120;
        },
      },
    ];
    useDawStore.getState().hydrate(
      "/tmp/overview/ep.sharecut",
      minimalProject({
        timeline_duration_sec: 1000,
        pending_edits: pendingEdits,
        comments,
      }),
    );

    const { container } = render(<EditOverview height={32} guest={false} />);
    const slider = screen.getByRole("slider", { name: "Episode overview" });
    const svgBefore = container.querySelector("svg");
    const firstLineBefore = container.querySelector("line.sys-overview-tick");
    expect(container.querySelectorAll("line.sys-overview-tick")).toHaveLength(
      500,
    );
    expect(container.querySelectorAll(".sys-overview-dot")).toHaveLength(1);
    const initialPendingReads = pendingReads;
    const initialCommentReads = commentReads;
    expect(initialPendingReads).toBeGreaterThan(0);
    expect(initialCommentReads).toBeGreaterThan(0);

    for (let f = 1; f <= 60; f++) {
      act(() => {
        useDawStore.getState().setPlayheadSec(f * 2.5);
      });
    }

    expect(pendingReads).toBe(initialPendingReads);
    expect(commentReads).toBe(initialCommentReads);
    expect(container.querySelector("svg")).toBe(svgBefore);
    expect(container.querySelector("line.sys-overview-tick")).toBe(
      firstLineBefore,
    );
    expect(slider).toHaveAttribute("aria-valuenow", "150");
    expect(slider).toHaveAttribute("aria-valuetext", "2:30 of 16:40");
    expect(
      container.querySelector<HTMLElement>(".sys-overview-playhead")?.style
        .insetInlineStart,
    ).toBe("15%");

    await expectNoA11yViolations(container);
  });
});
