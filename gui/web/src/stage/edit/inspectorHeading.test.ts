import { describe, expect, it } from "vitest";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { inspectorHeading, inspectorShortName } from "./inspectorHeading";

const project = minimalProject({
  tracks: [sampleTrack({ id: "host", label: "Mira" })],
  envelopes: [
    {
      track_id: "host",
      parameter: "volume",
      points: [
        { id: "late", time: 5, value: 1 },
        { id: "early", time: 2, value: 1 },
      ],
    },
  ],
});

describe("inspectorHeading for the volume envelope", () => {
  it("names a point by its place along the track", () => {
    expect(
      inspectorHeading(
        { kind: "envelopePoint", trackId: "host", pointId: "late" },
        project,
      ),
    ).toEqual({ icon: "volume-1", name: "Mira point 2" });
  });

  it("names a point that has gone without a number", () => {
    expect(
      inspectorHeading(
        { kind: "envelopePoint", trackId: "host", pointId: "gone" },
        project,
      ).name,
    ).toBe("Mira point");
  });

  it("heads the envelope itself as its track", () => {
    expect(
      inspectorHeading({ kind: "envelope", trackId: "host" }, project).name,
    ).toBe("Mira");
  });
});

describe("inspectorHeading for a track selection", () => {
  it("names one track by its label and marks it with its lane avatar", () => {
    const heading = inspectorHeading(
      { kind: "track", trackId: "host" },
      project,
    );
    expect(heading).toMatchObject({
      icon: "volume-1",
      name: "Mira",
      mark: { name: "Mira", colorIndex: 0 },
    });
    expect(heading.onRename).toBeTypeOf("function");
  });

  it("marks a voice track with its person's colour, the one the Person picker shows", () => {
    const people = minimalProject({
      tracks: [
        sampleTrack({ id: "a", label: "A", speaker: "Mira" }),
        sampleTrack({ id: "b", label: "B", speaker: "Jonas" }),
        sampleTrack({ id: "c", label: "C", speaker: "jonas" }),
        sampleTrack({ id: "d", label: "D", speaker: null }),
        sampleTrack({ id: "m", label: "M", role: "music", speaker: "Mira" }),
      ],
    });
    const colour = (trackId: string) =>
      inspectorHeading({ kind: "track", trackId }, people).mark?.colorIndex;
    expect(colour("c")).toBe(1);
    expect(colour("b")).toBe(1);
    expect(colour("d")).toBe(0);
    expect(colour("m")).toBe(4);
  });

  it("leaves a missing track unmarked and a multi-track selection on the icon", () => {
    expect(
      inspectorHeading({ kind: "track", trackId: "gone" }, project),
    ).toEqual({ icon: "volume-1", name: "gone" });
    expect(
      inspectorHeading(
        { kind: "track", trackId: "host", trackIds: ["host", "guest"] },
        project,
      ),
    ).toEqual({ icon: "volume-1", name: "2 tracks" });
  });

  it("counts a multi-track selection instead of naming one track", () => {
    expect(
      inspectorHeading(
        { kind: "track", trackId: "host", trackIds: ["host", "guest"] },
        project,
      ).name,
    ).toBe("2 tracks");
  });
});

describe("inspectorHeading for a clip", () => {
  it("keeps the range when the selection names another lane than the clip is on", () => {
    const withClip = minimalProject({
      tracks: [sampleTrack({ id: "host", speaker: "Mira" })],
      clips: {
        tracks: {
          host: [
            {
              id: "c1",
              track_id: "host",
              source_start: 0,
              source_end: 2,
              timeline_start: 4,
              timeline_end: 6,
              fade_in_ms: 0,
              fade_out_ms: 0,
              join_in_mode: "fade",
              source_id: null,
              source_duration_sec: null,
              recording_key: null,
            },
          ],
        },
        clip_count: 1,
      },
    });
    expect(
      inspectorHeading({ kind: "clip", id: "c1", trackId: "stale" }, withClip)
        .name,
    ).toBe("Mira · 00:04.000 to 00:06.000");
  });
});

describe("inspectorShortName for the phone dock", () => {
  it("keeps a heading's name, and names a clip by its speaker alone", () => {
    expect(
      inspectorShortName(
        { kind: "envelopePoint", trackId: "host", pointId: "late" },
        project,
      ),
    ).toBe("Mira point 2");
    expect(
      inspectorShortName({ kind: "chapter", id: "A", time: 1 }, project),
    ).toBe("Chapter");
    expect(
      inspectorShortName(
        { kind: "clip", id: "gone", trackId: "host" },
        project,
      ),
    ).toBe("Mira clip");
    expect(
      inspectorHeading(
        { kind: "appliedMute", id: "m1", trackId: "host" },
        project,
      ),
    ).toEqual({ icon: "volume-x", name: "Automatic mute" });
  });
});

describe("inspectorHeading for transcript words", () => {
  const words = minimalProject({
    tracks: [sampleTrack({ id: "host" })],
    transcript: {
      utterances: [
        {
          speaker: "Mira",
          track_id: "host",
          start: 0,
          end: 3,
          text: "uncle was delighted",
          words: ["uncle", "was", "delighted"].map((text, i) => ({
            text,
            start: i,
            end: i + 1,
            word_index: i,
          })),
        },
      ],
    },
  });
  const pick = (startWordIndex: number, endWordIndex: number) =>
    ({
      kind: "transcriptRange",
      trackId: "host",
      startWordIndex,
      endWordIndex,
    }) as const;

  it("names one word by its text and a run by its count and text", () => {
    expect(inspectorHeading(pick(2, 2), words).name).toBe("delighted");
    expect(inspectorHeading(pick(0, 2), words).name).toBe(
      "3 words: uncle was delighted",
    );
  });

  it("names Chinese words as they are written", () => {
    const texts = [..."我们今天聊聊播客吧"];
    const chinese = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      transcript: {
        utterances: [
          {
            speaker: "Mira",
            track_id: "host",
            start: 0,
            end: 9,
            text: texts.join(" "),
            words: texts.map((text, i) => ({
              text,
              start: i,
              end: i + 1,
              word_index: i,
            })),
          },
        ],
      },
    });
    expect(inspectorHeading(pick(0, 8), chinese).name).toBe(
      "9 words: 我们今天聊聊播客…",
    );
  });

  it("cuts a long run after its first eight words", () => {
    const many = Array.from({ length: 12 }, (_, i) => `w${i}`);
    const long = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      transcript: {
        utterances: [
          {
            speaker: "Mira",
            track_id: "host",
            start: 0,
            end: 12,
            text: many.join(" "),
            words: many.map((text, i) => ({
              text,
              start: i,
              end: i + 1,
              word_index: i,
            })),
          },
        ],
      },
    });
    expect(inspectorHeading(pick(0, 11), long).name).toBe(
      "12 words: w0 w1 w2 w3 w4 w5 w6 w7…",
    );
  });

  it("falls back to Word or Words when the text is not there", () => {
    expect(inspectorHeading(pick(9, 9), words).name).toBe("Word");
    expect(inspectorHeading(pick(1, 9), words).name).toBe("Words");
  });

  it("keeps the dock's short name short", () => {
    expect(inspectorShortName(pick(0, 2), words)).toBe("Words");
    expect(inspectorShortName(pick(2, 2), words)).toBe("Word");
  });
});
