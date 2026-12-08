import { describe, expect, it } from "vitest";
import type { PendingEditView } from "../types/project";
import { pendingOverlayLabel, pendingOverlayName } from "./pendingOverlayLabel";

function pending(over: Partial<PendingEditView>): PendingEditView {
  return {
    id: "p1",
    track_id: "t1",
    type: "remove",
    reason: null,
    source_start: 12,
    source_end: 12.2,
    source_start_timeline: null,
    source_end_timeline: null,
    timeline_start: null,
    timeline_end: null,
    timeline_spans: [],
    mappable: true,
    crossfade_ms: null,
    boundary_mode: null,
    cut_confidence: null,
    review_required: false,
    applied: false,
    suggest_reason: null,
    ...over,
  } as PendingEditView;
}

const LEAKS =
  /remove|apply_ducking|set_envelope|pending|suggested|host:|agent:/;

describe("pendingOverlayLabel and pendingOverlayName", () => {
  it("names a tighten cut by noun and length", () => {
    const edit = pending({ reason: "filler:um", kind: "filler" });
    expect(pendingOverlayLabel(edit)).toBe("Cut 0.2 s");
    expect(pendingOverlayName(edit)).toBe(
      'Suggested cut 0.2 s, Filler word "um", 0:12',
    );
  });

  it("leaves a source code and an author out of every name", () => {
    for (const reason of ["host:range", "guest:suggest", "nl:manual"]) {
      const edit = pending({ reason, kind: "other" });
      expect(pendingOverlayName(edit)).toBe("Suggested cut 0.2 s, 0:12");
    }
  });

  it("names a mute, a split, a chapter, a ducking and an envelope", () => {
    const mute = pending({
      type: "mute",
      source_start: 3,
      source_end: 4,
      timebase: "timeline",
      timeline_start: 3,
      timeline_end: 4,
    });
    expect(pendingOverlayLabel(mute)).toBe("Mute 1.0 s");
    expect(pendingOverlayName(mute)).toBe("Suggested mute 1.0 s, 0:03");

    const split = pending({
      type: "split",
      timebase: "timeline",
      timeline_start: 5,
      timeline_end: 5,
    });
    expect(pendingOverlayLabel(split)).toBe("Split 0:05.0");
    expect(pendingOverlayName(split)).toBe("Suggested split 0:05.0");

    const chapter = pending({
      type: "add_chapter",
      chapter_title: "Intro",
      timeline_start: 12,
      timeline_end: 12,
    });
    expect(pendingOverlayLabel(chapter)).toBe("Chapter “Intro” 0:12");
    expect(pendingOverlayName(chapter)).toBe("Suggested chapter “Intro” 0:12");
    const spanned = pending({
      type: "add_chapter",
      chapter_title: "Intro",
      timeline_start: 12,
      timeline_end: 30,
    });
    expect(pendingOverlayLabel(spanned)).toBe("Chapter “Intro” 0:12");

    const ducking = pending({
      type: "apply_ducking",
      timeline_start: 2,
      timeline_end: 6,
    });
    expect(pendingOverlayLabel(ducking)).toBe("Music ducking 4.0 s");
    expect(pendingOverlayName(ducking)).toBe(
      "Suggested music ducking 4.0 s, 0:02",
    );

    const envelope = pending({
      type: "set_envelope",
      timeline_start: 2,
      timeline_end: 6,
    });
    expect(pendingOverlayLabel(envelope)).toBe("Volume envelope 4.0 s");
    expect(pendingOverlayName(envelope)).toBe(
      "Suggested volume envelope 4.0 s, 0:02",
    );
  });

  it("names an exact range by its islands and a pause shorten and a leave by their act", () => {
    const exact = pending({
      exact_range: {
        intervals: [{ start: 8, end: 8.3 }],
        track_ids: ["t1", "t2"],
      } as never,
    });
    expect(pendingOverlayLabel(exact)).toBe("Cut 0:08.0 – 0:08.3");
    expect(pendingOverlayName(exact)).toBe("Suggested cut 0:08.0 – 0:08.3");

    const shorten = pending({ suggested_action: "shorten", kind: "pause" });
    expect(pendingOverlayLabel(shorten)).toBe("Shorter pause 0.2 s");
    expect(pendingOverlayName(shorten)).toBe(
      "Suggested shorter pause 0.2 s, 0:12",
    );

    const leave = pending({ suggested_action: "leave" });
    expect(pendingOverlayLabel(leave)).toBe("Leave 0.2 s");
    expect(pendingOverlayName(leave)).toBe("Suggestion to leave 0.2 s, 0:12");

    const lower = pending({ suggested_action: "lower" });
    expect(pendingOverlayLabel(lower)).toBe("Quieter sound 0.2 s");
    expect(pendingOverlayName(lower)).toBe(
      "Suggested quieter sound 0.2 s, 0:12",
    );
  });

  it("keeps the why and the unavailable-bounds notes", () => {
    expect(
      pendingOverlayLabel(
        pending({ type: "apply_ducking", timeline_start: null, why: "Music" }),
      ),
    ).toBe("Music ducking · Music");
    expect(
      pendingOverlayLabel(pending({ source_start: null, source_end: null })),
    ).toBe("Cut · source bounds unavailable");
  });

  it("never shows an internal type, code or status word in the visible label", () => {
    for (const type of ["remove", "apply_ducking", "set_envelope", "mute"]) {
      const edit = pending({
        type,
        timeline_start: 1,
        timeline_end: 2,
        reason: "host:range",
      });
      expect(pendingOverlayLabel(edit)).not.toMatch(LEAKS);
    }
  });
});
