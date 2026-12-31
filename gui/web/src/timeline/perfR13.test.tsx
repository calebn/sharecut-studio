import { act, render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { ShownRow } from "../document/shownTranscript";
import { seamsForLane, seamsOnTrack } from "../edit/seam";
import { commentCardOf } from "../stage/hosts/commentCardData";
import { guestScriptOf } from "../stage/hosts/guestScript";
import { useDawStore } from "../state/dawStore";
import {
  clipRow,
  minimalProject,
  pendingEditView,
  sampleComment,
  sampleTrack,
} from "../test/fixtures";
import type { AppliedEditRecord, TranscriptWordView } from "../types/project";
import { AppliedEditOverlay } from "./AppliedEditOverlay";
import { PendingEditOverlayView } from "./PendingEditOverlayView";
import { SeamLayer } from "./SeamLayer";

const noop = () => {};
const isMoving = () => false;

const mkWord = (
  text: string,
  start: number | null,
  extra: Partial<TranscriptWordView> = {},
): TranscriptWordView => ({
  text,
  start: 0,
  end: 0,
  timeline_start: start,
  timeline_end: start === null ? null : start + 0.4,
  ...extra,
});

describe("Round 13 FE perf parity & invariants (#7583)", () => {
  it("guestScriptOf handles huge live utterances without stack overflow and preserves empty states", () => {
    const hugeWords = Array.from({ length: 20000 }, (_, i) =>
      mkWord(`w${i}`, i * 0.5, { word_index: i }),
    );
    const liveRow: ShownRow = {
      kind: "live",
      utterance: {
        track_id: "t1",
        source_id: "s1",
        speaker: "Host",
        start: 0,
        end: 10000,
        text: "",
        words: hugeWords,
      },
    };
    const model = guestScriptOf([liveRow]);
    expect(model.words).toHaveLength(20000);
    expect(model.spans[0]!.end).toBe(10000);

    const cutRow: ShownRow = {
      kind: "live",
      utterance: {
        track_id: "t1",
        source_id: "s1",
        speaker: "Host",
        start: 0,
        end: 1,
        text: "",
        words: [mkWord("cutme", null, { suppressed: true })],
      },
    };
    expect(guestScriptOf([cutRow]).empty).toBe("cut");

    const unplacedRow: ShownRow = {
      kind: "live",
      utterance: {
        track_id: "t1",
        source_id: "s1",
        speaker: "Host",
        start: 0,
        end: 1,
        text: "",
        words: [mkWord("unplaced", null)],
      },
    };
    expect(guestScriptOf([unplacedRow]).empty).toBe("unplaced");
  });

  it("AppliedEditOverlay shares nonRestorable filter and renders only non-restorable ticks", () => {
    const c1 = clipRow({
      id: "c1",
      track_id: "t1",
      timeline_start: 0,
      timeline_end: 10,
      source_start: 0,
      source_end: 10,
    });
    const c2 = clipRow({
      id: "c2",
      track_id: "t1",
      timeline_start: 10,
      timeline_end: 20,
      source_start: 15,
      source_end: 25,
    });
    const records: AppliedEditRecord[] = [
      {
        id: "r-trim",
        applied_at: "2026-12-31T00:00:00Z",
        operation: "trim_clip_edge",
        track_ids: ["t1"],
        timeline_start: 0,
        timeline_end: 10,
        source_start: 0,
        source_end: 10,
        reason: null,
        params: { edge: "out" },
        restore: { state: "ready" },
      },
      {
        id: "r-mute",
        applied_at: "2026-12-31T00:00:00Z",
        operation: "approve_edits",
        track_ids: ["t1"],
        timeline_start: 2,
        timeline_end: 4,
        source_start: 2,
        source_end: 4,
        reason: null,
        params: { mute: true },
        restore: { state: "ready" },
      },
    ];
    const { container } = render(
      <AppliedEditOverlay
        records={records}
        clips={[c1, c2]}
        trackId="t1"
        zoomPxPerSec={10}
      />,
    );
    expect(container.querySelectorAll(".applied-tick")).toHaveLength(1);
  });

  it("seamsForLane caches cleanly without edit_boundaries and SeamLayer ignores unrelated project changes", () => {
    const left = clipRow({
      id: "left",
      track_id: "t1",
      timeline_start: 0,
      timeline_end: 10,
      source_start: 0,
      source_end: 10,
    });
    const right = clipRow({
      id: "right",
      track_id: "t1",
      timeline_start: 10,
      timeline_end: 20,
      source_start: 12,
      source_end: 22,
    });
    const project = minimalProject({
      tracks: [sampleTrack({ id: "t1" })],
      clips: { tracks: { t1: [left, right] }, clip_count: 2 },
      edit_boundaries: [
        {
          id: "eb:left:right",
          track_id: "t1",
          left_clip_id: "left",
          right_clip_id: "right",
          timeline_join_sec: 10,
          has_cutaway: true,
          cutaway_source_start: 10,
          cutaway_source_end: 12,
          cutaway_word_ids: [],
        },
      ],
    });
    delete (project as { edit_boundaries?: unknown }).edit_boundaries;
    const s1 = seamsOnTrack(project, "t1");
    const s2 = seamsOnTrack(project, "t1");
    expect(s1).toBe(s2);
    expect(seamsForLane(undefined, undefined, undefined, "t1")).toEqual([]);

    const withSeam = minimalProject({
      tracks: [sampleTrack({ id: "t1" })],
      clips: { tracks: { t1: [left, right] }, clip_count: 2 },
      edit_boundaries: [
        {
          id: "eb:left:right",
          track_id: "t1",
          left_clip_id: "left",
          right_clip_id: "right",
          timeline_join_sec: 10,
          has_cutaway: true,
          cutaway_source_start: 10,
          cutaway_source_end: 12,
          cutaway_word_ids: [],
        },
      ],
    });
    useDawStore.setState({ project: withSeam, projectPath: "/tmp/seams.json" });
    const { container } = render(
      <SeamLayer
        trackId="t1"
        zoomPxPerSec={10}
        rollPreview={null}
        onRollPreview={noop}
        isMoving={isMoving}
        onSelectSeam={noop}
      />,
    );
    expect(container.querySelectorAll("[data-lane-seam-id]")).toHaveLength(1);
    act(() =>
      useDawStore.setState({
        project: { ...withSeam, timeline_duration_sec: 999 },
      }),
    );
    expect(container.querySelectorAll("[data-lane-seam-id]")).toHaveLength(1);
  });

  it("PendingEditOverlayView filters mappable track edits cleanly", () => {
    const edits = [
      pendingEditView({
        id: "e-t1",
        track_id: "t1",
        track_ids: ["t1"],
        timeline_start: 1,
        timeline_end: 3,
        timeline_spans: [{ start: 1, end: 3 }],
        source_start: 1,
        source_end: 3,
      }),
      pendingEditView({
        id: "e-t2",
        track_id: "t2",
        track_ids: ["t2"],
        timeline_start: 4,
        timeline_end: 5,
        timeline_spans: [{ start: 4, end: 5 }],
        source_start: 4,
        source_end: 5,
      }),
    ];
    const { container } = render(
      <PendingEditOverlayView
        edits={edits}
        trackId="t1"
        zoomPxPerSec={10}
        selectedId={null}
        projectPath="/tmp/p.json"
        timelineWidthPx={500}
        clipsByTrack={{}}
        canAdjust={false}
        onSelect={noop}
        onCommitSpan={noop}
      />,
    );
    expect(container.querySelectorAll('[data-pending-id="e-t1"]')).toHaveLength(
      1,
    );
    expect(container.querySelectorAll('[data-pending-id="e-t2"]')).toHaveLength(
      0,
    );
  });

  it("commentCardOf groups root and reply time_mentions in one pass", () => {
    const comment = sampleComment({
      id: "c1",
      timeline_start: 10,
      replies: [
        {
          id: "r1",
          author: "Ana",
          body: "Check 0:20",
          created_at: "2026-12-31T00:00:00Z",
        },
        {
          id: "r2",
          author: "Ben",
          body: "No timestamp",
          created_at: "2026-12-31T00:01:00Z",
        },
      ],
      time_mentions: [
        { char_start: 0, char_end: 4, original_text: "0:12", timeline_sec: 12 },
        {
          char_start: 6,
          char_end: 10,
          original_text: "0:20",
          reply_id: "r1",
          timeline_sec: 20,
        },
        {
          char_start: 12,
          char_end: 16,
          original_text: "0:25",
          reply_id: "r1",
          timeline_sec: 25,
        },
        {
          char_start: 0,
          char_end: 4,
          original_text: "1:39",
          reply_id: "missing",
          timeline_sec: 99,
        },
      ],
    });
    const card = commentCardOf(comment, false, 600);
    expect(card.timeMentions).toEqual([
      { char_start: 0, char_end: 4, original_text: "0:12", timeline_sec: 12 },
    ]);
    expect(card.replies[0]!.timeMentions).toEqual([
      {
        char_start: 6,
        char_end: 10,
        original_text: "0:20",
        reply_id: "r1",
        timeline_sec: 20,
      },
      {
        char_start: 12,
        char_end: 16,
        original_text: "0:25",
        reply_id: "r1",
        timeline_sec: 25,
      },
    ]);
    expect(card.replies[1]!.timeMentions).toBeUndefined();
  });
});
