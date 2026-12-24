import { describe, expect, it } from "vitest";
import { appliedEditRecord, clipRow } from "../test/fixtures";
import type { ClipRow, ExactRangeTarget } from "../types/project";
import { appliedMuteTimelineSpan } from "./appliedMute";

/** A guest whose clock ran 100 ppm slow, with half a second skipped after 1000 s. */
const TIMED: ClipRow = {
  ...clipRow({
    id: "guest",
    track_id: "guest",
    source_id: "recording",
    source_start: 0,
    source_end: 3600,
    timeline_start: 0,
    timeline_end: 3599.85995,
  }),
  timing: {
    steps: [{ at: 1000, delta_sec: -0.5 }],
    drift_ppm: 100,
    micro_fade_ms: 10,
  } as ClipRow["timing"],
};

function muted(start: number, end: number) {
  const target: ExactRangeTarget = {
    kind: "exact_range",
    intervals: [{ start, end }],
    track_ids: ["guest"],
    clips: [{ ...TIMED, mute_regions: [] }],
    media_seals: { guest: "seal" },
  };
  return appliedEditRecord({
    operation: "edit_selected_range",
    track_ids: ["guest"],
    source_start: null,
    source_end: null,
    timeline_start: start,
    timeline_end: end,
    params: { action: "mute", exact_range: target },
    reason: null,
  });
}

describe("appliedMuteTimelineSpan", () => {
  it("shows a muted range where it plays on a clock-corrected clip", () => {
    const at = (clip: ClipRow) =>
      appliedMuteTimelineSpan(muted(3000, 3002), "guest", [clip]);
    expect(at(TIMED)?.start).toBeCloseTo(3000, 6);
    expect(at(TIMED)?.end).toBeCloseTo(3002, 6);
    const moved = { ...TIMED, timeline_start: 5, timeline_end: 3604.85995 };
    expect(at(moved)?.start).toBeCloseTo(3005, 6);
  });

  it("covers a muted range that a correction runs through", () => {
    const span = appliedMuteTimelineSpan(muted(995, 1005), "guest", [TIMED]);
    expect(span?.start).toBeCloseTo(995, 6);
    expect(span?.end).toBeCloseTo(1005, 6);
  });
});
