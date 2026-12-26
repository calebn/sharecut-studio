import { describe, expect, it } from "vitest";
import type { OverlayEntryResponse } from "../api";
import { sampleTrack } from "../test/fixtures";
import { overlayEntry } from "../test/videoOverlaysFixtures";
import {
  chosenEndText,
  formatPlayheadRange,
  hasControlChars,
  overlayName,
  overlayPhrase,
  overlayPreviewSeekSec,
  peopleOf,
  seedEditDraft,
  takenRowReason,
  validateAddInputs,
  validateEditInputs,
  validateOverlayPlace,
} from "./videoOverlaysDraft";

const saved = (kind: OverlayEntryResponse["kind"]) =>
  overlayEntry({ kind, start_sec: 10.123456, end_sec: 14.98765 });

const form = {
  ref: "ada",
  mediaPath: "",
  startText: "0:10.0",
  endText: "0:14.0",
  rowText: "1",
  sourceStartText: "0:00.0",
};

describe("videoOverlaysDraft", () => {
  it("takes times as minutes and seconds or as plain seconds, and rows from 1", () => {
    const at = (startText: string, endText: string, rowText = "1") =>
      validateAddInputs({
        ...form,
        kind: "lower_third",
        startText,
        endText,
        rowText,
      });
    const half = {
      ok: true,
      startSec: 1843.2,
      endSec: 1850,
      sourceStartSec: 0,
    };
    expect(at("30:43.2", "30:50")).toEqual({ ...half, z: 0 });
    expect(at("1843.2", "1850", "3")).toEqual({ ...half, z: 2 });
    for (const text of ["", "half past", "1:75", "-3"]) {
      expect(at("0:01.0", text)).toEqual({
        ok: false,
        reason: "End needs a time. Type it like 1:30.5, or in seconds.",
      });
    }
    expect(at("0:01.0", "0:05.0", "0")).toEqual({
      ok: false,
      reason: "Row has to be 1 or a higher whole number.",
    });
  });

  it("keeps a saved time to the last digit while its field was left alone", () => {
    const overlay = saved("lower_third");
    const seeded = seedEditDraft(overlay);
    expect(seeded).toMatchObject({
      startText: "0:10.1",
      endText: "0:15.0",
      rowText: "1",
    });
    expect(validateEditInputs(overlay, seeded)).toMatchObject({
      startSec: 10.123456,
      endSec: 14.98765,
    });
    expect(
      validateEditInputs(overlay, { ...seeded, endText: "0:16.0" }),
    ).toMatchObject({ startSec: 10.123456, endSec: 16 });
  });

  it("says when another overlay has the row at that time", () => {
    const list = [
      overlayEntry({ id: "a", start_sec: 10, end_sec: 14, z: 0 }),
      overlayEntry({ id: "b", start_sec: 10, end_sec: 14, z: 1 }),
    ];
    const place = { startSec: 12, endSec: 16, z: 1 };
    expect(takenRowReason(list, place)).toBe(
      "Row 2 already has an overlay from 0:10 to 0:14. Choose another time or row.",
    );
    // A phone shows one row, so it can't offer another.
    expect(takenRowReason(list, place, { phoneSingleRow: true })).toBe(
      "Another overlay is there from 0:10 to 0:14. Choose another time.",
    );
    expect(takenRowReason(list, place, { ownId: "b" })).toBeNull();
    expect(takenRowReason(list, { ...place, startSec: 14 })).toBeNull();
  });

  it("names an overlay by its kind, its person or file, and its times", () => {
    const people = [{ id: "ada", label: "Ann", refs: ["ada", "track-1"] }];
    const at = { start_sec: 10, end_sec: 14 };
    expect(overlayPhrase(overlayEntry({ ...at, ref: "ada" }), people)).toBe(
      "lower third Ann, 0:10 to 0:14",
    );
    const roll = { kind: "broll", media_path: "raw/Beach.mov" } as const;
    expect(
      overlayPhrase(
        overlayEntry({ ...roll, start_sec: 3602.1, end_sec: 3602.4 }),
        people,
      ),
    ).toBe("b-roll Beach.mov, 1:00:02.1 to 1:00:02.4");
  });

  it("detects ASCII control characters without control-regex", () => {
    expect(hasControlChars("speaker-1")).toBe(false);
    expect(hasControlChars("Ada Lovelace")).toBe(false);
    expect(hasControlChars("bad\nid")).toBe(true);
    expect(hasControlChars("bad\rid")).toBe(true);
    expect(hasControlChars("bad\u0000id")).toBe(true);
    expect(hasControlChars("bad\u007fid")).toBe(true);
  });

  it("shares validation rules across add and edit drafts", () => {
    expect(
      validateOverlayPlace({
        kind: "lower_third",
        ref: "   ",
        mediaPath: "",
        startText: "1",
        endText: "5",
        rowText: "1",
        sourceStartText: "0",
      }),
    ).toEqual({ ok: false, reason: "Choose a person." });

    expect(
      validateOverlayPlace({
        kind: "broll",
        ref: "desk",
        mediaPath: "  ",
        startText: "1",
        endText: "5",
        rowText: "1",
        sourceStartText: "0",
      }),
    ).toEqual({ ok: false, reason: "Choose a video." });

    expect(
      validateEditInputs(saved("lower_third"), {
        ref: "bad\u0007speaker",
        mediaPath: "",
        startText: "1",
        endText: "5",
        rowText: "1",
        sourceStartText: "0",
      }),
    ).toEqual({
      ok: false,
      reason: "Choose a person.",
    });

    expect(
      validateEditInputs(saved("still"), {
        ref: "card-1",
        mediaPath: "raw/card.png",
        startText: "-0.5",
        endText: "5",
        rowText: "1",
        sourceStartText: "0",
      }),
    ).toEqual({
      ok: false,
      reason: "Start needs a time. Type it like 1:30.5, or in seconds.",
    });

    expect(
      validateEditInputs(saved("lower_third"), {
        ref: "speaker-1",
        mediaPath: "",
        startText: "6",
        endText: "6",
        rowText: "1",
        sourceStartText: "0",
      }),
    ).toEqual({
      ok: false,
      reason: "The end has to be after the start.",
    });

    expect(
      validateAddInputs({
        kind: "lower_third",
        ref: "speaker-1",
        mediaPath: "",
        startText: "1",
        endText: "5",
        rowText: "1.5",
        sourceStartText: "0",
      }),
    ).toEqual({
      ok: false,
      reason: "Row has to be 1 or a higher whole number.",
    });

    expect(
      validateEditInputs(saved("lower_third"), {
        ref: "  speaker-2 ",
        mediaPath: "",
        startText: "2.5",
        endText: "7.5",
        rowText: "",
        sourceStartText: "0",
      }),
    ).toEqual({
      ok: true,
      startSec: 2.5,
      endSec: 7.5,
      z: 0,
      sourceStartSec: 0,
    });
  });

  it("ends a chosen file where a video ends, and a picture after five seconds", () => {
    expect(chosenEndText("10", 7.96)).toBe("0:17.9");
    expect(chosenEndText("1.25", null)).toBe("0:06.2");
    expect(chosenEndText("", 0.04)).toBe("0:00.1");
    expect(chosenEndText("30:43.2", 2)).toBe("30:45.2");
  });

  it("extracts deduplicated dialogue speaker options and skips non-dialogue roles and invalid IDs", () => {
    const tracks = [
      sampleTrack({
        id: "t-host",
        label: "Ada Lovelace",
        role: "dialogue",
        speaker: "ada",
      }),
      sampleTrack({
        id: "t-host-dup",
        label: "Duplicate Ada",
        role: "dialogue",
        speaker: "ada",
      }),
      sampleTrack({
        id: "t-guest",
        label: "  ",
        role: "dialogue",
        speaker: null,
      }),
      sampleTrack({
        id: "t-intro",
        label: "Show Intro",
        role: "intro",
        speaker: "intro-spk",
      }),
      sampleTrack({
        id: "t-outro",
        label: "Show Outro",
        role: "outro",
        speaker: "outro-spk",
      }),
      sampleTrack({
        id: "t-music",
        label: "Intro Music",
        role: "music",
        speaker: "music",
      }),
      sampleTrack({
        id: "t-sfx",
        label: "Stinger",
        role: "sfx",
        speaker: "sfx",
      }),
      sampleTrack({
        id: "t-bad",
        label: "Broken",
        role: "dialogue",
        speaker: "bad\nid",
      }),
    ];

    expect(peopleOf(tracks)).toEqual([
      {
        id: "ada",
        label: "Ada Lovelace",
        refs: ["ada", "t-host", "t-host-dup"],
      },
      { id: "t-guest", label: "t-guest", refs: ["t-guest"] },
    ]);
    expect(peopleOf(null)).toEqual([]);
  });

  it("formats playhead range using template duration or 4.0s fallback", () => {
    expect(formatPlayheadRange(12.34, 5.5)).toEqual({
      startText: "0:12.3",
      endText: "0:17.8",
    });
    expect(formatPlayheadRange(-3, null)).toEqual({
      startText: "0:00.0",
      endText: "0:04.0",
    });
    expect(formatPlayheadRange(Number.NaN, 0)).toEqual({
      startText: "0:00.0",
      endText: "0:04.0",
    });
    expect(formatPlayheadRange(1.2, 0.01)).toEqual({
      startText: "0:01.2",
      endText: "0:01.3",
    });
  });

  it("computes full-opacity preview seek past fade-in or midpoint for short overlays", () => {
    expect(overlayPreviewSeekSec(2.0, 6.0)).toBe(2.3);
    expect(overlayPreviewSeekSec(0.1, 5.0)).toBe(0.4);
    expect(overlayPreviewSeekSec(1.0, 1.6)).toBe(1.3);
    expect(overlayPreviewSeekSec(1.0, 1.4)).toBe(1.2);
    expect(overlayPreviewSeekSec(10.0, 10.001)).toBe(10.0005);
    expect(overlayPreviewSeekSec(2.0, 6.0, 0)).toBe(2.05);
    expect(overlayPreviewSeekSec(2.0, 6.0, 1.0)).toBe(3.05);
    expect(overlayPreviewSeekSec(-3, 2.0)).toBe(0.3);
    expect(overlayPreviewSeekSec(5.0, 5.0)).toBe(5);
    expect(overlayPreviewSeekSec(5.0, 4.0)).toBe(5);
    expect(overlayPreviewSeekSec(Number.NaN, Number.POSITIVE_INFINITY)).toBe(0);
    expect(overlayPreviewSeekSec(2.0, 6.0, -1)).toBe(2.3);
  });

  it("calls an overlay by its own name, its person's, or its file's", () => {
    const people = [
      { id: "ada", label: "Ada Lovelace", refs: ["ada", "t-host"] },
    ];
    const third = (ref: string, name?: string) =>
      overlayName({ kind: "lower_third", ref, name }, people);
    expect(third("ada")).toBe("Ada Lovelace");
    expect(third("  t-host ")).toBe("Ada Lovelace");
    expect(third("speaker-1")).toBe("Someone not in this episode");
    expect(third("speaker-1", "Grace")).toBe("Grace");
    expect(overlayName({ kind: "broll", ref: "ada" }, people)).toBe("ada");
    expect(
      overlayName(
        {
          kind: "still",
          ref: "beach-day",
          media_path: "raw/overlays/Beach day.png",
        },
        people,
      ),
    ).toBe("Beach day.png");
  });

  it("forces z=0 on a phone", () => {
    expect(
      validateAddInputs(
        {
          kind: "lower_third",
          ref: "ada",
          mediaPath: "",
          startText: "1",
          endText: "5",
          rowText: "3",
          sourceStartText: "0",
        },
        { phoneSingleRow: true },
      ),
    ).toEqual({
      ok: true,
      startSec: 1,
      endSec: 5,
      z: 0,
      sourceStartSec: 0,
    });

    expect(
      validateEditInputs(
        saved("broll"),
        {
          ref: "clip-1",
          mediaPath: "raw/clip.mp4",
          startText: "2",
          endText: "6",
          rowText: "-1",
          sourceStartText: "0",
        },
        { phoneSingleRow: true },
      ),
    ).toEqual({
      ok: true,
      startSec: 2,
      endSec: 6,
      z: 0,
      sourceStartSec: 0,
    });

    // Even invalid bounds still fail on phone
    expect(
      validateAddInputs(
        {
          kind: "lower_third",
          ref: " ",
          mediaPath: "",
          startText: "1",
          endText: "5",
          rowText: "3",
          sourceStartText: "0",
        },
        { phoneSingleRow: true },
      ),
    ).toEqual({ ok: false, reason: "Choose a person." });
  });
});
