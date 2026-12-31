import { act, render, renderHook } from "@testing-library/react";
import { memo } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ReviewQueue } from "../../review/ReviewQueue";
import { useDawStore } from "../../state/dawStore";
import { reviewContent } from "../../storybook/reviewContent";
import type { QueueRowProps } from "../../system/QueueRow";
import {
  minimalProject,
  pendingEditView,
  sampleTrack,
} from "../../test/fixtures";
import type { PipelineJobSnapshot } from "../../types/pipeline";
import type { PendingEditView, TrackView } from "../../types/project";
import {
  type UseReviewQueueEntriesParams,
  useReviewQueueEntries,
} from "./useReviewQueueEntries";

let queueRowRenders = 0;

vi.mock("../../system/QueueRow", async (importOriginal) => {
  const mod = await importOriginal<typeof import("../../system/QueueRow")>();
  const RealQueueRow = mod.QueueRow;
  const CountingQueueRow = memo(function CountingQueueRow(
    props: QueueRowProps,
  ) {
    queueRowRenders += 1;
    return <RealQueueRow {...props} />;
  });
  return { ...mod, QueueRow: CountingQueueRow };
});

describe("useReviewQueueEntries & ReviewQueue 400-item identity", () => {
  const tracks: TrackView[] = [
    sampleTrack({ id: "host", speaker: "Maya", role: "dialogue" }),
  ];

  function makePending(count = 400): PendingEditView[] {
    return Array.from({ length: count }, (_, i) =>
      pendingEditView({
        id: `e-${i}`,
        kind: "filler",
        track_id: "host",
        label: `um ${i}`,
        timeline_start: i * 5,
        timeline_end: i * 5 + 0.4,
        timeline_spans: [{ start: i * 5, end: i * 5 + 0.4 }],
        review_required: true,
        applied: false,
      }),
    );
  }

  beforeEach(() => {
    queueRowRenders = 0;
    useDawStore
      .getState()
      .hydrate("/tmp/rq-perf/ep.sharecut", minimalProject({ tracks }));
  });

  it("preserves exact entry identity for 399 untouched entries when 1 item updates in a 400-item queue", () => {
    const pending = makePending(400);
    const baseParams: UseReviewQueueEntriesParams = {
      guest: false,
      canDecide: true,
      projectPath: "/tmp/rq-perf/ep.sharecut",
      projectEpoch: 1,
      pending,
      sessions: [],
      tracks,
      transcriptUtterances: [],
      status: null,
      debleed: { live: null, ended: null },
      itemRuns: new Map<string, PipelineJobSnapshot>(),
      commentEntries: [],
    };
    const { result, rerender } = renderHook(
      (props: UseReviewQueueEntriesParams) => useReviewQueueEntries(props),
      { initialProps: baseParams },
    );
    const initial = result.current.open;
    expect(initial).toHaveLength(400);

    // 1. Update itemRuns for 1 item
    const nextRuns = new Map<string, PipelineJobSnapshot>([
      [
        "e-10",
        {
          id: "job-1",
          project_path: "/tmp/rq-perf/ep.sharecut",
          from_step: null,
          only_step: null,
          kind: "debleed",
          status: "error",
          item_id: "e-10",
          current: null,
          total: null,
          message: null,
          error: "Could not remove bleed",
          elapsed_sec: 1,
          steps: [],
        },
      ],
    ]);
    rerender({ ...baseParams, itemRuns: nextRuns });
    const afterRun = result.current.open;
    for (let i = 0; i < 400; i += 1) {
      if (i === 10) expect(afterRun[i]).not.toBe(initial[i]);
      else expect(afterRun[i]).toBe(initial[i]);
    }

    // 2. Update 1 PendingEditView in pending array
    const nextPending = pending.map((edit, i) =>
      i === 42 ? { ...edit, label: "uh updated" } : edit,
    );
    rerender({ ...baseParams, itemRuns: nextRuns, pending: nextPending });
    const afterPending = result.current.open;
    for (let i = 0; i < 400; i += 1) {
      if (i === 42) expect(afterPending[i]).not.toBe(afterRun[i]);
      else expect(afterPending[i]).toBe(afterRun[i]);
    }

    // 3. Update held state for 1 item
    act(() => {
      result.current.setHeld(
        new Map([
          ["edit:e-77", { reason: "Needs a closer look", range: "[]" }],
        ]),
      );
    });
    const afterHeld = result.current.open;
    for (let i = 0; i < 400; i += 1) {
      if (i === 77) expect(afterHeld[i]).not.toBe(afterPending[i]);
      else expect(afterHeld[i]).toBe(afterPending[i]);
    }
  });

  it("skips re-rendering untouched rows when 1 item updates in a 400-item ReviewQueue", () => {
    const items = Array.from({ length: 400 }, (_, i) => ({
      id: `f-${i}`,
      kind: "filler" as const,
      at: i * 5,
      savedSeconds: 0.4,
    }));
    const { rerender } = render(
      <ReviewQueue
        items={items}
        content={reviewContent}
        selectedId="f-0"
        filter="all"
        onFilter={vi.fn()}
        onSelect={vi.fn()}
        onVerb={vi.fn()}
        onKeep={vi.fn()}
      />,
    );
    expect(queueRowRenders).toBe(400);
    queueRowRenders = 0;

    const updated = items.map((item, i) =>
      i === 120 ? { ...item, blocked: true } : item,
    );
    rerender(
      <ReviewQueue
        items={updated}
        content={reviewContent}
        selectedId="f-0"
        filter="all"
        onFilter={vi.fn()}
        onSelect={vi.fn()}
        onVerb={vi.fn()}
        onKeep={vi.fn()}
      />,
    );
    expect(queueRowRenders).toBeLessThanOrEqual(2);
  });
});
