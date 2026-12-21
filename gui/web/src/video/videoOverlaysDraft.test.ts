import { describe, expect, it } from "vitest";
import { sampleTrack } from "../test/fixtures";
import { overlayEntry } from "../test/videoOverlaysFixtures";
import {
  buildOverlayPatchOptions,
  extractTrackSpeakerOptions,
  formatPlayheadRange,
  hasControlChars,
  overlayPreviewSeekSec,
  resolveOverlayRefLabel,
  validateAddInputs,
  validateEditInputs,
  validateOverlayTimeAndZ,
} from "./videoOverlaysDraft";

describe("videoOverlaysDraft", () => {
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
      validateOverlayTimeAndZ({
        kind: "lower_third",
        ref: "   ",
        startText: "1",
        endText: "5",
        zText: "0",
      }),
    ).toEqual({ ok: false, reason: "Enter a speaker ID." });

    expect(
      validateOverlayTimeAndZ({
        kind: "broll",
        ref: "   ",
        startText: "1",
        endText: "5",
        zText: "0",
      }),
    ).toEqual({ ok: false, reason: "Enter a media ID." });

    expect(
      validateEditInputs("lower_third", {
        ref: "bad\u0007speaker",
        startText: "1",
        endText: "5",
        zText: "0",
      }),
    ).toEqual({
      ok: false,
      reason: "Target ID cannot contain control characters.",
    });

    expect(
      validateEditInputs("still", {
        ref: "card-1",
        startText: "-0.5",
        endText: "5",
        zText: "0",
      }),
    ).toEqual({
      ok: false,
      reason: "Overlay start time must be zero or greater.",
    });

    expect(
      validateEditInputs("lower_third", {
        ref: "speaker-1",
        startText: "6",
        endText: "6",
        zText: "0",
      }),
    ).toEqual({
      ok: false,
      reason: "Overlay end time must be after start time.",
    });

    expect(
      validateAddInputs({
        kind: "lower_third",
        ref: "speaker-1",
        startText: "1",
        endText: "5",
        zText: "1.5",
      }),
    ).toEqual({
      ok: false,
      reason: "Overlay row must be zero or greater.",
    });

    expect(
      validateEditInputs("lower_third", {
        ref: "  speaker-2 ",
        startText: "2.5",
        endText: "7.5",
        zText: "",
      }),
    ).toEqual({
      ok: true,
      ref: "speaker-2",
      startSec: 2.5,
      endSec: 7.5,
      z: 0,
    });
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

    expect(extractTrackSpeakerOptions(tracks)).toEqual([
      { id: "ada", label: "Ada Lovelace" },
      { id: "t-guest", label: "t-guest" },
    ]);
    expect(extractTrackSpeakerOptions(null)).toEqual([]);
  });

  it("formats playhead range using template duration or 4.0s fallback", () => {
    expect(formatPlayheadRange(12.34, 5.5)).toEqual({
      startText: "12.3",
      endText: "17.8",
    });
    expect(formatPlayheadRange(-3, null)).toEqual({
      startText: "0.0",
      endText: "4.0",
    });
    expect(formatPlayheadRange(Number.NaN, 0)).toEqual({
      startText: "0.0",
      endText: "4.0",
    });
    expect(formatPlayheadRange(1.2, 0.01)).toEqual({
      startText: "1.2",
      endText: "1.3",
    });
  });

  it("builds PATCH options with moveToSec on duration-preserving moves and omits unchanged fields", () => {
    const broll = overlayEntry({
      id: "ov-broll",
      kind: "broll",
      ref: "desk-broll",
      start_sec: 10,
      end_sec: 14,
      z: 1,
    });

    // Duration-preserving earlier shift + z change -> moveToSec, no startSec/endSec, no unchanged ref.
    const moved = buildOverlayPatchOptions({
      projectPath: "/ep.sharecut",
      overlay: broll,
      ref: "desk-broll",
      startSec: 5,
      endSec: 9,
      z: 2,
      aspect: "16:9",
    });
    expect(moved).toEqual({
      projectPath: "/ep.sharecut",
      overlayId: "ov-broll",
      moveToSec: 5,
      z: 2,
      aspect: "16:9",
      signal: undefined,
    });
    expect("startSec" in moved).toBe(false);
    expect("endSec" in moved).toBe(false);
    expect("ref" in moved).toBe(false);

    // Same timing, only z changed -> omits timing fields too.
    const zOnly = buildOverlayPatchOptions({
      projectPath: "/ep.sharecut",
      overlay: broll,
      ref: "desk-broll",
      startSec: 10,
      endSec: 14,
      z: 3,
      aspect: "9:16",
    });
    expect(zOnly).toEqual({
      projectPath: "/ep.sharecut",
      overlayId: "ov-broll",
      z: 3,
      aspect: "9:16",
      signal: undefined,
    });

    // Duration & ref changed -> sends startSec, endSec, and new ref.
    const resized = buildOverlayPatchOptions({
      projectPath: "/ep.sharecut",
      overlay: broll,
      ref: "wide-broll",
      startSec: 10,
      endSec: 16,
      z: 1,
      aspect: "16:9",
    });
    expect(resized).toEqual({
      projectPath: "/ep.sharecut",
      overlayId: "ov-broll",
      startSec: 10,
      endSec: 16,
      z: 1,
      ref: "wide-broll",
      aspect: "16:9",
      signal: undefined,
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

  it("resolves lower_third speaker labels and falls back for unmatched, blank, broll, or still refs", () => {
    const speakers = [
      { id: "ada", label: "Ada Lovelace" },
      { id: "blank", label: "   " },
    ];
    expect(
      resolveOverlayRefLabel({ kind: "lower_third", ref: "ada" }, speakers),
    ).toBe("Ada Lovelace");
    expect(
      resolveOverlayRefLabel({ kind: "lower_third", ref: "  ada " }, speakers),
    ).toBe("Ada Lovelace");
    expect(
      resolveOverlayRefLabel({ kind: "lower_third", ref: "unknown" }, speakers),
    ).toBe("unknown");
    expect(
      resolveOverlayRefLabel({ kind: "lower_third", ref: "blank" }, speakers),
    ).toBe("blank");
    expect(
      resolveOverlayRefLabel({ kind: "lower_third", ref: "   " }, speakers),
    ).toBe("   ");
    expect(
      resolveOverlayRefLabel({ kind: "lower_third", ref: "ada" }, []),
    ).toBe("ada");
    expect(
      resolveOverlayRefLabel({ kind: "broll", ref: "ada" }, speakers),
    ).toBe("ada");
    expect(
      resolveOverlayRefLabel({ kind: "still", ref: "ada" }, speakers),
    ).toBe("ada");
  });

  it("forces z=0 and forwards phoneSingleRow in validation and PATCH builder on phone", () => {
    expect(
      validateAddInputs(
        {
          kind: "lower_third",
          ref: "ada",
          startText: "1",
          endText: "5",
          zText: "2",
        },
        { phoneSingleRow: true },
      ),
    ).toEqual({ ok: true, ref: "ada", startSec: 1, endSec: 5, z: 0 });

    expect(
      validateEditInputs(
        "broll",
        {
          ref: "clip-1",
          startText: "2",
          endText: "6",
          zText: "-1",
        },
        { phoneSingleRow: true },
      ),
    ).toEqual({ ok: true, ref: "clip-1", startSec: 2, endSec: 6, z: 0 });

    // Even invalid bounds still fail on phone
    expect(
      validateAddInputs(
        {
          kind: "lower_third",
          ref: " ",
          startText: "1",
          endText: "5",
          zText: "2",
        },
        { phoneSingleRow: true },
      ),
    ).toEqual({ ok: false, reason: "Enter a speaker ID." });

    const higherRow = overlayEntry({
      id: "ov-high",
      kind: "broll",
      ref: "desk-broll",
      start_sec: 10,
      end_sec: 14,
      z: 2,
    });
    expect(
      buildOverlayPatchOptions({
        projectPath: "/ep.sharecut",
        overlay: higherRow,
        ref: "desk-broll",
        startSec: 10,
        endSec: 14,
        z: 2,
        aspect: "9:16",
        phoneSingleRow: true,
      }),
    ).toEqual({
      projectPath: "/ep.sharecut",
      overlayId: "ov-high",
      z: 0,
      phoneSingleRow: true,
      aspect: "9:16",
      signal: undefined,
    });
  });
});
