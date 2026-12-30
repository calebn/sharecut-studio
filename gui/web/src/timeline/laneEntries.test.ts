import * as fc from "fast-check";
import { describe, expect, it } from "vitest";
import { clipRow, pendingEditView } from "../test/fixtures";
import type { ClipRow, PendingEditView } from "../types/project";
import {
  drawnLaneEntries,
  type LaneEntry,
  laneEntries,
  type PendingLaneEntry,
  pendingLaneEntries,
} from "./laneEntries";
import { LANE_JUMP, orderLaneItems } from "./timelineFocusOrder";
import type { LaneViewportWindow } from "./useLaneViewportWindow";

function referencePendingLaneEntries(
  pendingEdits: readonly PendingEditView[],
  trackId: string,
): PendingLaneEntry[] {
  return orderLaneItems(
    pendingEdits.flatMap((edit) =>
      edit.mappable &&
      (edit.track_ids ?? (edit.track_id ? [edit.track_id] : [])).includes(
        trackId,
      )
        ? edit.timeline_spans.map((span, spanIndex) => ({
            kind: "pending" as const,
            id: `${edit.id}:${spanIndex}`,
            start: span.start,
            edits: [edit],
            span: spanIndex,
          }))
        : [],
    ),
  );
}

function referenceLaneEntries(
  clips: readonly ClipRow[],
  clipIndices: readonly number[],
  pendingEntries: readonly PendingLaneEntry[],
): LaneEntry[] {
  const clipEntries = clipIndices.flatMap((index): LaneEntry[] => {
    const clip = clips[index];
    return clip
      ? [{ kind: "clip", id: clip.id, start: clip.timeline_start, index }]
      : [];
  });
  return orderLaneItems([...clipEntries, ...pendingEntries]);
}

function referenceDrawnLaneEntries(opts: {
  entries: readonly LaneEntry[];
  zoomPxPerSec: number;
  window: LaneViewportWindow | null;
  retainEditIds: ReadonlySet<string>;
  focusedId: string | null;
}): readonly LaneEntry[] {
  const { entries, zoomPxPerSec, window, retainEditIds, focusedId } = opts;
  if (!window || zoomPxPerSec <= 0) return entries;
  const keep = new Set<number>([0, entries.length - 1]);
  let before: number | null = null;
  let after: number | null = null;
  for (const [at, entry] of entries.entries()) {
    const id = entry.kind === "clip" ? entry.id : entry.edits[0]?.id;
    if (id !== undefined && id === focusedId) {
      for (let i = at - LANE_JUMP; i <= at + LANE_JUMP; i++) keep.add(i);
    }
    if (entry.kind === "clip") {
      keep.add(at);
      continue;
    }
    const span = entry.edits[0]?.timeline_spans[entry.span];
    const side = !span
      ? 0
      : span.end * zoomPxPerSec < window.leftPx
        ? -1
        : span.start * zoomPxPerSec > window.rightPx
          ? 1
          : 0;
    if (side === 0 || (id !== undefined && retainEditIds.has(id))) keep.add(at);
    if (side < 0) before = at;
    if (side > 0) after ??= at;
  }
  if (before !== null) keep.add(before);
  if (after !== null) keep.add(after);
  return entries.filter((_, at) => keep.has(at));
}

describe("laneEntries", () => {
  it("places clips before pending entries on equal start times and falls back cleanly for unsorted custom inputs", () => {
    const clips = [
      clipRow({ id: "c1", timeline_start: 10, timeline_end: 15 }),
      clipRow({ id: "c2", timeline_start: 5, timeline_end: 8 }),
    ];
    const customUnsortedPending: PendingLaneEntry[] = [
      {
        kind: "pending",
        id: "p2:0",
        start: 20,
        edits: [
          pendingEditView({
            id: "p2",
            timeline_spans: [{ start: 20, end: 21 }],
          }),
        ],
        span: 0,
      },
      {
        kind: "pending",
        id: "p1:0",
        start: 10,
        edits: [
          pendingEditView({
            id: "p1",
            timeline_spans: [{ start: 10, end: 11 }],
          }),
        ],
        span: 0,
      },
    ];
    const out = laneEntries(clips, [0, 1], customUnsortedPending);
    expect(out.map((e) => e.id)).toEqual(["c2", "c1", "p1:0", "p2:0"]);
  });

  it("matches reference order across randomized clips, pending edits, ties, and viewport windows", async () => {
    const spanArb = fc
      .tuple(
        fc.double({ min: 0, max: 200, noNaN: true, noDefaultInfinity: true }),
        fc.double({ min: 0.1, max: 15, noNaN: true, noDefaultInfinity: true }),
      )
      .map(([start, len]) => ({ start, end: start + len }));

    await fc.assert(
      fc.property(
        fc.array(
          fc.double({ min: 0, max: 200, noNaN: true, noDefaultInfinity: true }),
          { maxLength: 25 },
        ),
        fc.boolean(),
        fc.array(
          fc.record({
            mappable: fc.boolean(),
            track: fc.constantFrom("host", "guest"),
            spans: fc.array(spanArb, { minLength: 1, maxLength: 3 }),
          }),
          { maxLength: 25 },
        ),
        fc.double({ min: 0, max: 150, noNaN: true, noDefaultInfinity: true }),
        fc.double({ min: 10, max: 100, noNaN: true, noDefaultInfinity: true }),
        (rawStarts, sortClips, rawEdits, winLeft, winWidth) => {
          const starts = sortClips
            ? [...rawStarts].sort((a, b) => a - b)
            : rawStarts;
          const clips = starts.map((s, i) =>
            clipRow({ id: `c${i}`, timeline_start: s, timeline_end: s + 2 }),
          );
          const clipIndices = clips.map((_, i) => i);
          const edits = rawEdits.map((e, i) =>
            pendingEditView({
              id: `e${i}`,
              mappable: e.mappable,
              track_id: e.track,
              track_ids: [e.track],
              timeline_spans: e.spans,
            }),
          );

          const pending = pendingLaneEntries(edits, "host");
          expect(pending).toEqual(referencePendingLaneEntries(edits, "host"));

          const entries = laneEntries(clips, clipIndices, pending);
          expect(entries).toEqual(
            referenceLaneEntries(clips, clipIndices, pending),
          );

          const window = {
            leftPx: winLeft * 10,
            rightPx: (winLeft + winWidth) * 10,
          };
          const retainEditIds = new Set(edits[0] ? [edits[0].id] : []);
          const focusedId = entries[Math.floor(entries.length / 2)]?.id ?? null;
          expect(
            drawnLaneEntries({
              entries,
              zoomPxPerSec: 10,
              window,
              retainEditIds,
              focusedId,
            }),
          ).toEqual(
            referenceDrawnLaneEntries({
              entries,
              zoomPxPerSec: 10,
              window,
              retainEditIds,
              focusedId,
            }),
          );
        },
      ),
      { numRuns: 200 },
    );
  });
});
