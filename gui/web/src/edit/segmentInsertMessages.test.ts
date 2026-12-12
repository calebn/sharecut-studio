import { describe, expect, it } from "vitest";
import { SEGMENT_INSERT_REFUSALS } from "../api/segments";
import { insertPreview, MUSIC_BED, segment } from "../segments/fixtures";
import { ApiError } from "../utils/apiError";
import {
  defaultPlacement,
  INSERT_FAILED,
  insertPreviewLines,
  PLACEMENT_OPTIONS,
  PREVIEW_FAILED,
  segmentInsertAbandonedMessage,
  segmentInsertedAbandonedMessage,
  segmentInsertedMessage,
  segmentInsertMessage,
  segmentInsertQueuedAbandonedMessage,
  segmentPreviewMessage,
} from "./segmentInsertMessages";

describe("segmentInsertMessages", () => {
  it("says a refusal after leaving the episode was not inserted, without recovery text", () => {
    for (const code of SEGMENT_INSERT_REFUSALS) {
      expect(
        segmentInsertAbandonedMessage(
          "Cold open",
          new ApiError("x", code, 409),
        ),
      ).toBe("Cold open was not inserted into the episode you left.");
    }
  });

  it("says a non-refusal failure after leaving may have inserted", () => {
    expect(segmentInsertAbandonedMessage('A "B" & C', new Error("boom"))).toBe(
      'A "B" & C may not have been inserted into the episode you left; check that episode.',
    );
  });

  it("says a success after leaving went into the episode you left", () => {
    expect(segmentInsertedAbandonedMessage("Cold open")).toBe(
      "Cold open was inserted into the episode you left.",
    );
  });

  it("says a queued insert after leaving waits for reconnect on that episode", () => {
    expect(segmentInsertQueuedAbandonedMessage("Cold open")).toBe(
      "Insert of Cold open queued for the episode you left. Reconnect to send it.",
    );
    expect(segmentInsertQueuedAbandonedMessage("Cold open", "Episode 12")).toBe(
      "Insert of Cold open queued for Episode 12. Reconnect to send it.",
    );
  });

  it("names the episode in abandoned insert messages when known", () => {
    expect(
      segmentInsertAbandonedMessage(
        "Cold open",
        new ApiError("x", "segment_hash_mismatch", 409),
        "Episode 12",
      ),
    ).toBe("Cold open was not inserted into Episode 12.");
    expect(
      segmentInsertAbandonedMessage("Cold open", new Error("boom"), "  "),
    ).toBe(
      "Cold open may not have been inserted into the episode you left; check that episode.",
    );
    expect(
      segmentInsertAbandonedMessage(
        "Cold open",
        new Error("boom"),
        "Episode 12",
      ),
    ).toBe(
      "Cold open may not have been inserted into Episode 12; check that episode.",
    );
    expect(segmentInsertedAbandonedMessage("Cold open", "Episode 12")).toBe(
      "Cold open was inserted into Episode 12.",
    );
  });

  it("mentions pending edits in the ripple placement hint", () => {
    expect(PLACEMENT_OPTIONS[0]?.hint).toBe(
      "Later clips, chapters, comments and pending edits shift by the segment's length.",
    );
  });

  it.each([
    ["music", "own_lane"],
    ["intro", "ripple"],
    ["outro", "ripple"],
    ["sfx", "ripple"],
    ["dialogue", "ripple"],
    [undefined, "ripple"],
  ] as const)("defaults a %s segment to %s", (role, expected) => {
    expect(defaultPlacement(segment({ role }))).toBe(expected);
  });

  it("defaults to ripple with no segment picked", () => {
    expect(defaultPlacement(null)).toBe("ripple");
  });

  it("has plain copy for every refusal code on insert and preview", () => {
    for (const code of SEGMENT_INSERT_REFUSALS) {
      const error = new ApiError("raw", code, 400);
      expect(segmentInsertMessage(error)).not.toBe(INSERT_FAILED);
      expect(segmentPreviewMessage(error)).not.toBe(PREVIEW_FAILED);
      expect(segmentInsertMessage(error)).not.toContain("raw");
    }
  });

  it("words the two placement refusals", () => {
    expect(
      segmentInsertMessage(
        new ApiError("x", "segment_placement_unsupported", 400),
      ),
    ).toBe(
      "Dialogue segments cannot have their own lane. Choose Move the rest later.",
    );
    expect(
      segmentPreviewMessage(
        new ApiError("x", "segment_placement_invalid", 400),
      ),
    ).toBe("That placement is not available. Pick a placement again.");
  });

  it("keeps the ripple lines the same by default", () => {
    expect(insertPreviewLines(insertPreview({ at: 5 }))).toEqual([
      "Adds 0:22 at 0:05.",
      "Moves 4 clips later by 0:22.",
      "The episode becomes 10:22 long.",
    ]);
  });

  it("words own lane from the requested placement and the library row", () => {
    const preview = insertPreview({
      at: 5,
      clips_moved: 0,
      tracks_added: ["t"],
    });
    expect(insertPreviewLines(preview, "own_lane", MUSIC_BED)).toEqual([
      "Adds 0:22 at 0:05 on a new track.",
      "Nothing already in the episode moves.",
      "It plays at the level it was saved with over the voices. Ducking is a separate step (podcast edit duck).",
      "The episode becomes 10:22 long.",
    ]);
    const plain = segment({ role: "music", duck_under_dialogue: false });
    expect(insertPreviewLines(preview, "own_lane", plain)[2]).toBe(
      "It plays at the level it was saved with until you run ducking (podcast edit duck), which lowers music under speech.",
    );
    const sfx = segment({ role: "sfx", duck_under_dialogue: false });
    expect(insertPreviewLines(preview, "own_lane", sfx)[2]).toBe(
      "It plays at the level it was saved with. It was not saved to duck under dialogue.",
    );
    expect(insertPreviewLines(preview, "own_lane", null)[2]).toBe(
      "It plays at the level it was saved with. It was not saved to duck under dialogue.",
    );
  });

  it("counts the new tracks for an own-lane segment with several lanes", () => {
    const preview = insertPreview({ at: 5, tracks_added: ["a", "b"] });
    expect(insertPreviewLines(preview, "own_lane", MUSIC_BED)[0]).toBe(
      "Adds 0:22 at 0:05 on 2 new tracks.",
    );
  });

  it("names the placement in the inserted toast", () => {
    const applied = {
      operation: "insert_segment" as const,
      affected_tracks: [],
      clip_count: 1,
      timeline_duration_sec: 10,
      segment_id: "a",
      segment_version: 1,
      at: 0,
      duration_sec: 22,
      tracks: {},
    };
    expect(segmentInsertedMessage("Bed", applied)).toBe(
      "Inserted Bed: 0:22 at 0:00",
    );
    expect(
      segmentInsertedMessage("Bed", { ...applied, placement: "own_lane" }),
    ).toBe("Inserted Bed over the episode: 0:22 at 0:00");
  });

  it.each(["ripple", "own_lane"] as const)(
    "reports the preview and acknowledged chapter for %s using chapter time",
    (placement) => {
      const preview = insertPreview({
        at: 61.9,
        chapter_added: "Preview title",
      });
      expect(insertPreviewLines(preview, placement)).toContain(
        "Adds the chapter Preview title at 1:01.",
      );
      const applied = {
        operation: "insert_segment" as const,
        affected_tracks: [],
        clip_count: 1,
        timeline_duration_sec: 90,
        segment_id: "a",
        segment_version: 1,
        at: 61.9,
        duration_sec: 22,
        tracks: {},
        placement,
        chapter_added: "Actual normalized title",
      };
      expect(segmentInsertedMessage("Bed", applied)).toContain(
        "Added the chapter Actual normalized title at 1:01",
      );
      expect(segmentInsertedMessage("Bed", applied)).not.toContain(
        "Preview title",
      );
      expect(
        segmentInsertedMessage("Bed", { ...applied, chapter_added: "" }),
      ).not.toContain("chapter");
      expect(
        insertPreviewLines({ ...preview, chapter_added: null }, placement).join(
          " ",
        ),
      ).not.toContain("the chapter");
    },
  );

  it("says a skipped chapter before the length line and in the toast", () => {
    const skip = "Ad break gets no chapter. Intro already starts at 0:12";
    const preview = insertPreview({ at: 12, chapter_skipped: skip });
    expect(insertPreviewLines(preview)).toEqual([
      "Adds 0:22 at 0:12.",
      "Moves 4 clips later by 0:22.",
      `${skip}.`,
      "The episode becomes 10:22 long.",
    ]);
    const own = insertPreview({
      at: 12,
      tracks_added: ["t"],
      chapter_skipped: skip,
    });
    expect(insertPreviewLines(own, "own_lane", MUSIC_BED).slice(-2)).toEqual([
      `${skip}.`,
      "The episode becomes 10:22 long.",
    ]);
    expect(insertPreviewLines(insertPreview({ at: 12 }))).not.toContain(
      `${skip}.`,
    );
    const applied = {
      operation: "insert_segment" as const,
      affected_tracks: [],
      clip_count: 1,
      timeline_duration_sec: 10,
      segment_id: "a",
      segment_version: 1,
      at: 12,
      duration_sec: 22,
      tracks: {},
    };
    expect(
      segmentInsertedMessage("Ad break", { ...applied, chapter_skipped: skip }),
    ).toBe(
      "Inserted Ad break: 0:22 at 0:12. Ad break gets no chapter. Intro already starts at 0:12",
    );
    expect(segmentInsertedMessage("Ad break", applied)).toBe(
      "Inserted Ad break: 0:22 at 0:12",
    );
  });
});
