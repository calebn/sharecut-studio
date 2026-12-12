import { describe, expect, it } from "vitest";
import { sampleTrack } from "../../test/fixtures";
import type { ClipRow } from "../../types/project";
import {
  mapSourceSpanToTimeline,
  parseSampleTimeSec,
  parseSpeakerCountInput,
  resolveSplitDraft,
  splittableTracksOf,
  syncSpeakerDraftRows,
} from "./splitSpeakersModel";

describe("parseSpeakerCountInput", () => {
  it("requires an integer from 2 to 8 and leaves empty input unset", () => {
    expect(parseSpeakerCountInput("")).toBeNull();
    expect(parseSpeakerCountInput("1")).toBeNull();
    expect(parseSpeakerCountInput("9")).toBeNull();
    expect(parseSpeakerCountInput("2.5")).toBeNull();
    expect(parseSpeakerCountInput("two")).toBeNull();
    expect(parseSpeakerCountInput("2")).toBe(2);
    expect(parseSpeakerCountInput("8")).toBe(8);
  });
});

describe("parseSampleTimeSec", () => {
  it("parses seconds, mm:ss, and h:mm:ss and rejects malformed inputs", () => {
    expect(parseSampleTimeSec("")).toBeNull();
    expect(parseSampleTimeSec("12")).toBe(12);
    expect(parseSampleTimeSec("12.5")).toBe(12.5);
    expect(parseSampleTimeSec("0:05")).toBe(5);
    expect(parseSampleTimeSec("1:02.5")).toBe(62.5);
    expect(parseSampleTimeSec("1:02:03")).toBe(3723);
    expect(parseSampleTimeSec("-1")).toBeNull();
    expect(parseSampleTimeSec("1:75")).toBeNull();
    expect(parseSampleTimeSec("abc")).toBeNull();
  });
});

describe("resolveSplitDraft", () => {
  it("keeps names and enrollment null when left optional", () => {
    const rows = syncSpeakerDraftRows([], 2);
    expect(resolveSplitDraft(rows, 120)).toEqual({
      names: null,
      enrollment: null,
      rowErrors: {},
      hasError: false,
      hasValidSample: false,
    });
  });

  it("includes explicit names and enrollment when any voice sample or name is entered", () => {
    const resolved = resolveSplitDraft(
      [
        { name: "Ana", sampleFrom: "0:05", sampleTo: "0:10" },
        { name: "", sampleFrom: "", sampleTo: "" },
      ],
      60,
    );
    expect(resolved.hasError).toBe(false);
    expect(resolved.hasValidSample).toBe(true);
    expect(resolved.names).toEqual(["Ana", "Speaker 2"]);
    expect(resolved.enrollment).toEqual({ Ana: [[5, 10]] });
  });

  it("flags incomplete, reversed, out-of-range, and duplicate entries", () => {
    const resolved = resolveSplitDraft(
      [
        { name: "Ana", sampleFrom: "0:05", sampleTo: "" },
        { name: "Ana", sampleFrom: "15", sampleTo: "10" },
        { name: "Cy", sampleFrom: "10", sampleTo: "70" },
      ],
      60,
    );
    expect(resolved.hasError).toBe(true);
    expect(resolved.rowErrors[0]).toMatch(/Enter both From and To/);
    expect(resolved.rowErrors[1]).toMatch(/already named "Ana"/);
    expect(resolved.rowErrors[2]).toMatch(/past the end/);
  });
});

describe("mapSourceSpanToTimeline", () => {
  it("maps a source range onto timeline seconds", () => {
    const clips = [
      {
        id: "c1",
        track_id: "t1",
        source_start: 10,
        source_end: 30,
        timeline_start: 2,
        timeline_end: 22,
      } as ClipRow,
    ];
    expect(mapSourceSpanToTimeline(clips, 15, 20)).toEqual({
      start: 7,
      end: 12,
    });
    expect(mapSourceSpanToTimeline(clips, 31, 35)).toBeNull();
  });
});

describe("splittableTracksOf", () => {
  it("includes all unsplit dialogue tracks with audio for hosts and excludes lanes or guests", () => {
    const tracks = [
      sampleTrack({ id: "t1", role: "dialogue", media_path: "raw/a.wav" }),
      sampleTrack({ id: "t2", role: "dialogue", media_path: "raw/b.wav" }),
      sampleTrack({
        id: "t3",
        role: "dialogue",
        media_path: "raw/c.wav",
        speaker_split_id: "s1",
      }),
      sampleTrack({ id: "m1", role: "music", media_path: "raw/m.wav" }),
    ];
    expect(splittableTracksOf(tracks, true).map((t) => t.id)).toEqual([
      "t1",
      "t2",
    ]);
    expect(splittableTracksOf(tracks, false)).toEqual([]);
  });
});
