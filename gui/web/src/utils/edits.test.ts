import { describe, expect, it } from "vitest";
import { pendingEditView } from "../test/fixtures";
import {
  isNonSplitTimelineOp,
  isPendingProposalOp,
  pendingEditTrackIds,
} from "./edits";

describe("pendingEditTrackIds", () => {
  it("returns [] for trackless edits when track_ids is empty and track_id is ''", () => {
    expect(
      pendingEditTrackIds(
        pendingEditView({ type: "add_chapter", track_id: "", track_ids: [] }),
      ),
    ).toEqual([]);
  });

  it("prefers non-empty track_ids and falls back to non-empty track_id", () => {
    expect(
      pendingEditTrackIds(
        pendingEditView({ track_id: "t1", track_ids: ["t1", "t2"] }),
      ),
    ).toEqual(["t1", "t2"]);
    expect(
      pendingEditTrackIds(
        pendingEditView({ track_id: "music", track_ids: undefined }),
      ),
    ).toEqual(["music"]);
  });
});

describe("proposal type guards", () => {
  it("identifies pending proposal ops and non-split timeline ops", () => {
    expect(isPendingProposalOp("add_chapter")).toBe(true);
    expect(isPendingProposalOp("apply_ducking")).toBe(true);
    expect(isPendingProposalOp("set_envelope")).toBe(true);
    expect(isPendingProposalOp("split")).toBe(false);
    expect(isPendingProposalOp("remove")).toBe(false);

    expect(
      isNonSplitTimelineOp({ type: "add_chapter", timebase: "timeline" }),
    ).toBe(true);
    expect(isNonSplitTimelineOp({ type: "split", timebase: "timeline" })).toBe(
      false,
    );
    expect(isNonSplitTimelineOp({ type: "remove", timebase: "source" })).toBe(
      false,
    );
  });
});
