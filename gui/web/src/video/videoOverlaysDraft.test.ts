import { describe, expect, it } from "vitest";
import { sampleTrack } from "../test/fixtures";
import {
  extractTrackSpeakerOptions,
  formatPlayheadRange,
  hasControlChars,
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

  it("extracts deduplicated dialogue speaker options and skips music/sfx/invalid IDs", () => {
    const tracks = [
      sampleTrack({
        id: "t-host",
        label: "Ada Lovelace",
        role: "host",
        speaker: "ada",
      }),
      sampleTrack({
        id: "t-host-dup",
        label: "Duplicate Ada",
        role: "guest",
        speaker: "ada",
      }),
      sampleTrack({
        id: "t-guest",
        label: "  ",
        role: "guest",
        speaker: null,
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
        role: "host",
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
});
