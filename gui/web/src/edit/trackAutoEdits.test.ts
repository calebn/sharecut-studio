import { describe, expect, it } from "vitest";
import {
  appliedEditRecord,
  clipRow,
  minimalProject,
  sampleTrack,
} from "../test/fixtures";
import { GUEST_HISTORY_ONLY, UNDO_IN_HISTORY } from "./seam";
import {
  firstRestorableTrackAutoEditTrackId,
  primaryAutoEditSelection,
  primaryTrackAutoEditSelection,
  trackAutoEditDetail,
  trackAutoEditRecords,
  trackAutoEditRestorePlan,
} from "./trackAutoEdits";

describe("trackAutoEdits", () => {
  it("filters and reverses track-wide auto-edit records for a track", () => {
    const records = [
      appliedEditRecord({
        id: "r-cut",
        operation: "approve_edits",
        track_ids: ["host"],
      }),
      appliedEditRecord({
        id: "r-bed",
        operation: "extract_room_tone_beds",
        track_ids: ["host"],
        restore: { state: "ready" },
      }),
      appliedEditRecord({
        id: "r-gate-other",
        operation: "fill_gate_holes",
        track_ids: ["guest"],
        restore: { state: "ready" },
      }),
      appliedEditRecord({
        id: "r-balance",
        operation: "balance_levels",
        track_ids: ["host", "guest"],
        restore: { state: "ready" },
      }),
    ];

    expect(trackAutoEditRecords(records, "host").map((r) => r.id)).toEqual([
      "r-balance",
      "r-bed",
    ]);
    expect(trackAutoEditRecords(records, "guest").map((r) => r.id)).toEqual([
      "r-balance",
      "r-gate-other",
    ]);
  });

  it("plans ready, blocked, and history_only restores for host and guest", () => {
    const ready = appliedEditRecord({
      id: "r1",
      operation: "balance_levels",
      track_ids: ["host", "guest"],
      restore: { state: "ready" },
    });
    expect(trackAutoEditRestorePlan(ready, "host")).toEqual({
      kind: "restore",
      id: "r1",
      trackCount: 2,
    });

    const blocked = appliedEditRecord({
      id: "r2",
      operation: "fill_gate_holes",
      track_ids: ["host"],
      restore: {
        state: "blocked",
        code: "gate_fill_changed",
        message: "Track host gate fill changed after this step.",
        blocked_by: [],
      },
    });
    expect(trackAutoEditRestorePlan(blocked, "host")).toEqual({
      kind: "disabled",
      state: "blocked",
      reason: "Track host gate fill changed after this step.",
      openHistory: false,
    });

    const historyOnly = appliedEditRecord({
      id: "r3",
      operation: "extract_room_tone_beds",
      track_ids: ["host"],
      restore: { state: "history_only" },
    });
    expect(trackAutoEditRestorePlan(historyOnly, "host")).toEqual({
      kind: "disabled",
      state: "history_only",
      reason: UNDO_IN_HISTORY,
      openHistory: true,
    });
    expect(trackAutoEditRestorePlan(historyOnly, "guest")).toEqual({
      kind: "disabled",
      state: "history_only",
      reason: GUEST_HISTORY_ONLY,
      openHistory: false,
    });
  });

  it("formats detail with relative time, span when present, and multi-track names", () => {
    const now = new Date("2026-12-05T12:10:00Z");
    const rec = appliedEditRecord({
      id: "r1",
      operation: "balance_levels",
      applied_at: "2026-12-05T12:05:00Z",
      track_ids: ["host", "guest"],
      timeline_start: 1.5,
      timeline_end: 4.0,
      source_start: null,
      source_end: null,
    });
    const labels = new Map([
      ["host", "Mira"],
      ["guest", "Tomas"],
    ]);
    expect(trackAutoEditDetail(rec, "host", labels, now)).toBe(
      "5 min ago · 0:01.5 – 0:04.0 · Mira, Tomas",
    );
  });

  it("resolves primary restorable track auto-edit and general fallback targets", () => {
    const projectWithAutoEdit = minimalProject({
      tracks: [sampleTrack({ id: "host" }), sampleTrack({ id: "guest" })],
      applied_edits: {
        count: 2,
        records: [
          appliedEditRecord({
            id: "b1",
            operation: "balance_levels",
            track_ids: ["host"],
            restore: {
              state: "blocked",
              code: "track_levels_changed",
              message: "Changed",
              blocked_by: [],
            },
          }),
          appliedEditRecord({
            id: "g1",
            operation: "fill_gate_holes",
            track_ids: ["guest"],
            restore: { state: "ready" },
          }),
        ],
      },
    });
    expect(firstRestorableTrackAutoEditTrackId(projectWithAutoEdit)).toBe(
      "guest",
    );
    expect(primaryTrackAutoEditSelection(projectWithAutoEdit)).toEqual({
      kind: "track",
      trackId: "guest",
    });
    expect(primaryAutoEditSelection(projectWithAutoEdit)).toEqual({
      kind: "track",
      trackId: "guest",
    });

    const projectWithMute = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      clips: {
        tracks: {
          host: [
            clipRow({
              id: "c1",
              track_id: "host",
              source_start: 0,
              source_end: 10,
              timeline_start: 0,
              timeline_end: 10,
            }),
          ],
        },
        clip_count: 1,
      },
      applied_edits: {
        count: 1,
        records: [
          appliedEditRecord({
            id: "m1",
            operation: "approve_edits",
            track_ids: ["host"],
            params: { mute: true },
            restore: { state: "ready" },
          }),
        ],
      },
    });
    expect(primaryTrackAutoEditSelection(projectWithMute)).toBeNull();
    expect(primaryAutoEditSelection(projectWithMute)).toEqual({
      kind: "appliedMute",
      id: "m1",
      trackId: "host",
    });
  });
});
