import { describe, expect, it } from "vitest";
import { first } from "../test/at";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import type {
  ClipRow,
  ExactRangeTarget,
  ProjectView,
  Selection,
  TimelineSpan,
} from "../types/project";
import {
  isScriptRange,
  makeRangeTarget,
  markScriptRange,
  rangeIsCurrent,
  rangeTargetsEqual,
  resolveSelectionRange,
  resolveTranscriptLaneTarget,
  TRANSCRIPT_REFRESHING,
} from "./rangeSelection";

const selection: Selection = {
  kind: "transcriptRange",
  trackId: "speaker",
  startWordIndex: 0,
  endWordIndex: 1,
};
function project(clips: ClipRow[]): ProjectView {
  return minimalProject({
    tracks: [
      sampleTrack({ id: "speaker", range_media_seal: "s" }),
      sampleTrack({ id: "destination", range_media_seal: "d" }),
    ],
    clips: {
      tracks: {
        speaker: clips.filter((c) => c.track_id === "speaker"),
        destination: clips.filter((c) => c.track_id === "destination"),
      },
      clip_count: clips.length,
    },
    transcript: {
      utterances: [
        {
          track_id: "speaker",
          speaker: "Speaker",
          start: 1,
          end: 7,
          text: "one two",
          words: [
            { text: "one", start: 1, end: 2, word_index: 0 },
            { text: "two", start: 6, end: 7, word_index: 1 },
          ],
        },
      ],
    },
  });
}
const placement = (
  id: string,
  start: number,
  end: number,
  timeline: number,
  track = "speaker",
) =>
  clipRow({
    id,
    track_id: track,
    origin_track_id: "speaker",
    source_id: null,
    source_start: start,
    source_end: end,
    timeline_start: timeline,
    timeline_end: timeline + end - start,
  });

describe("a zero-duration Script word", () => {
  const pointSelection: Selection = {
    kind: "transcriptRange",
    trackId: "speaker",
    startWordIndex: 0,
    endWordIndex: 0,
  };
  const kept = placement("kept", 2.5, 5.5, 20);

  function pointProject(
    clips: ClipRow[],
    at: number,
    mapped: TimelineSpan | null,
  ): ProjectView {
    const view = project(clips);
    const word = view.transcript?.utterances[0]?.words?.[0];
    if (!word) throw new Error("Missing point fixture word");
    Object.assign(word, {
      start: at,
      end: at,
      mappable: mapped !== null,
      timeline_start: mapped?.start ?? null,
      timeline_end: mapped?.end ?? null,
    });
    return view;
  }

  it.each([
    { at: 4.25, start: 21.75, end: 21.751 },
    { at: 5.5, start: 22.999, end: 23 },
    { at: 2.4995, start: 20, end: 20.0005 },
  ])(
    "paints only the retained placement at source $at",
    ({ at, start, end }) => {
      const view = pointProject([kept], at, { start, end });
      const target = resolveTranscriptLaneTarget(view, pointSelection);

      expect(target?.track_ids).toEqual(["speaker"]);
      expect(target?.intervals).toHaveLength(1);
      expect(target?.intervals[0]?.start).toBeCloseTo(start, 6);
      expect(target?.intervals[0]?.end).toBeCloseTo(end, 6);
      expect(resolveSelectionRange(view, pointSelection).targets).toEqual([]);
    },
  );

  it("leaves removed, moved, repeated, and timing-map points without a paint target", () => {
    const mapped = { start: 21.75, end: 21.751 };
    const views = [
      pointProject([kept], 1, null),
      pointProject([{ ...kept, track_id: "destination" }], 4.25, mapped),
      pointProject([kept, placement("repeat", 2.5, 5.5, 26)], 4.25, {
        start: mapped.start,
        end: 27.751,
      }),
      pointProject([{ ...kept, timing_steps: 1 }], 4.25, mapped),
    ];

    for (const view of views) {
      expect(resolveTranscriptLaneTarget(view, pointSelection)).toBeUndefined();
    }
  });
});

describe("a transcript range while the words are refreshing", () => {
  const wordFree = (base: ProjectView): ProjectView => ({
    ...base,
    transcript: {
      utterances: (base.transcript?.utterances ?? []).map(
        ({ words: _words, ...header }) => header,
      ),
    },
    meta: {
      ...base.meta,
      hydration: { ...base.meta.hydration, transcript_words: false },
    },
  });

  it("is refused with a reason that says to try again, never as a range", () => {
    const resolved = resolveSelectionRange(
      wordFree(project([placement("a", 0, 8, 0)])),
      selection,
    );
    expect(resolved).toEqual({
      targets: [],
      reason: TRANSCRIPT_REFRESHING,
      refreshing: true,
    });
  });

  it("resolves as usual once every selected word is in the project", () => {
    const loaded = project([placement("a", 0, 8, 0)]);
    const stillFlagged: ProjectView = {
      ...loaded,
      meta: {
        ...loaded.meta,
        hydration: { ...loaded.meta.hydration, transcript_words: false },
      },
    };
    expect(
      resolveSelectionRange(stillFlagged, selection).targets.map(
        (t) => t.intervals,
      ),
    ).toEqual([[{ start: 1, end: 7 }]]);
  });

  it("keeps the old reason for a project that has all its words", () => {
    const complete = wordFree(project([placement("a", 0, 8, 0)]));
    const resolved = resolveSelectionRange(
      {
        ...complete,
        meta: {
          ...complete.meta,
          hydration: { ...complete.meta.hydration, transcript_words: true },
        },
      },
      selection,
    );
    expect(resolved.reason).toBe("No audible words in this selection");
    expect(resolved.refreshing).toBeUndefined();
  });
});

describe("a long word selection", () => {
  const words = Array.from({ length: 6 }, (_, i) => ({
    text: `w${i}`,
    start: i,
    end: i + 1,
    word_index: i,
  }));
  const spoken = (listings: readonly object[][]) => ({
    ...project([placement("a", 0, 8, 0)]),
    transcript: {
      utterances: listings.map((listed) => ({
        track_id: "speaker",
        speaker: "Speaker",
        start: 0,
        end: 6,
        text: "",
        words: listed as typeof words,
      })),
    },
  });
  const chosen = { ...selection, startWordIndex: 0, endWordIndex: 5 } as const;

  it("reads each word once, however many ask where the selection plays", () => {
    let reads = 0;
    const view = spoken([
      words.map(({ word_index, ...word }) => ({
        ...word,
        get word_index() {
          reads++;
          return word_index;
        },
      })),
    ]);
    const resolved = resolveSelectionRange(view, chosen);
    expect(resolved.targets.map((t) => t.intervals)).toEqual([
      [{ start: 0, end: 6 }],
    ]);
    expect(resolveSelectionRange(view, chosen)).toBe(resolved);
    expect(resolveTranscriptLaneTarget(view, chosen)).toBe(resolved.targets[0]);
    expect(reads).toBe(words.length);
  });

  it("takes the first listing of a word and answers anew when the project changes", () => {
    const again = { ...words[5]!, end: 8 };
    const intervals = (listings: readonly object[][]) =>
      resolveSelectionRange(spoken(listings), chosen).targets[0]?.intervals;
    expect(intervals([words, [again]])).toEqual([{ start: 0, end: 6 }]);
    expect(intervals([[again], words])).toEqual([{ start: 0, end: 8 }]);
    expect(intervals([words.slice(0, 3)])).toEqual([{ start: 0, end: 3 }]);
    expect(intervals([])).toBeUndefined();
  });
});

describe("exact transcript range resolution", () => {
  it("includes the phrase pause", () => {
    const resolved = resolveSelectionRange(
      project([placement("a", 0, 8, 0)]),
      selection,
    );
    expect(resolved.targets.map((t) => t.intervals)).toEqual([
      [{ start: 1, end: 7 }],
    ]);
  });
  it("combines surviving split and rippled fragments into one choice", () => {
    const resolved = resolveSelectionRange(
      project([placement("a", 0, 3, 0), placement("b", 5, 8, 3)]),
      selection,
    );
    expect(resolved.targets.map((t) => t.intervals)).toEqual([
      [{ start: 1, end: 5 }],
    ]);
  });
  it("keeps disjoint moved fragments and uses actual destination lane ids", () => {
    const resolved = resolveSelectionRange(
      project([
        placement("a", 0, 3, 20, "destination"),
        placement("b", 5, 8, 0, "destination"),
      ]),
      selection,
    );
    expect(
      resolved.targets.map((t) => ({
        intervals: t.intervals,
        tracks: t.track_ids,
      })),
    ).toEqual([
      {
        intervals: [
          { start: 0, end: 2 },
          { start: 21, end: 23 },
        ],
        tracks: ["destination"],
      },
    ]);
  });
  it("requires an explicit choice for identical repeated source material", () => {
    const p = project([
      placement("first", 0, 8, 0),
      placement("second", 0, 8, 10),
    ]);
    const resolved = resolveSelectionRange(p, selection);
    expect(resolved.reason).toBe("Choose the audible occurrence");
    expect(resolved.targets.map((t) => t.intervals)).toEqual([
      [{ start: 1, end: 7 }],
      [{ start: 11, end: 17 }],
    ]);
    expect(resolved.targets[1]?.clips.map((c) => c.id)).toEqual(["second"]);
  });
  it("never guesses a pairing for repeated split fragments", () => {
    const resolved = resolveSelectionRange(
      project([
        placement("a", 0, 3, 0),
        placement("b", 5, 8, 3),
        placement("c", 0, 3, 10),
        placement("d", 5, 8, 13),
      ]),
      selection,
    );
    expect(resolved.targets).toEqual([]);
    expect(resolved.reason).toBe(
      "Repeated split fragments cannot be paired safely. Select the intended range in the timeline.",
    );
  });
  it("does not confuse another recording with the selected source", () => {
    const p = project([placement("wrong", 0, 8, 0)]);
    p.clips.tracks.speaker![0]!.source_id = "another";
    expect(resolveSelectionRange(p, selection).targets).toEqual([]);
  });
  it("seals selected geometry and gaps while unrelated lanes may change", () => {
    const p = project([placement("a", 0, 8, 0)]);
    const target = makeRangeTarget(
      p,
      [
        { start: 1, end: 3 },
        { start: 2, end: 9 },
      ],
      ["speaker"],
    )!;
    expect(target.intervals).toEqual([{ start: 1, end: 9 }]);
    expect(rangeIsCurrent(p, target)).toBe(true);
    p.clips.tracks.destination = [placement("other", 0, 8, 0, "destination")];
    expect(rangeIsCurrent(p, target)).toBe(true);
    p.clips.tracks.speaker!.push(placement("inserted", 0, 1, 8));
    expect(rangeIsCurrent(p, target)).toBe(false);
  });
});

describe("the clips of a selected range", () => {
  // `_SELECTED` in tests/test_studio_range_target.py: the server fills in every other field.
  it("carry the fields the server compares and seal the others", () => {
    const clip = placement("a", 0, 8, 0);
    clip.gain_db = -3;
    clip.fade_in_curve = "s";
    clip.fade_out_curve = "s";
    clip.auto_reduction = false;
    clip.timing = {
      steps: [],
      method: "bleed_lag",
      drift_ppm: 80,
      micro_fade_ms: 10,
    };
    clip.range_seal = "b1";
    const plain = placement("c", 8, 9, 8);
    const other = { ...placement("B", 9, 10, 9), range_seal: "b2" };
    const p = project([clip, plain, other]);
    const target = makeRangeTarget(p, [{ start: 1, end: 9.5 }], ["speaker"])!;
    expect(target.clips.map(({ id }) => id)).toEqual(["B", "a", "c"]);
    expect(target.media_seals).toEqual({ speaker: "s+b2.b1" });
    expect(rangeIsCurrent(p, target)).toBe(true);
    // As the server saves it.
    const saved = { ...target, media_seals: { speaker: "s" } };
    expect(rangeIsCurrent(p, saved)).toBe(true);
    clip.range_seal = "b3";
    expect(rangeIsCurrent(p, target)).toBe(false);
    expect(Object.keys(target.clips[1]!).sort()).toEqual([
      "fade_in_curve",
      "fade_in_ms",
      "fade_out_curve",
      "fade_out_ms",
      "gain_db",
      "id",
      "join_in_mode",
      "mute_regions",
      "source_end",
      "source_id",
      "source_start",
      "timeline_start",
      "track_id",
    ]);
  });
});

describe("exact range wire seals", () => {
  function fixture() {
    const first = placement("a", 0, 8, 10);
    first.mute_regions = [{ start_s: 1.2, end_s: 1.4 }];
    first.gain_db = -3;
    first.fade_out_curve = "s";
    const p = project([first, placement("b", 0, 8, 10, "destination")]);
    const target = makeRangeTarget(
      p,
      [
        { start: 11, end: 12 },
        { start: 14, end: 15 },
      ],
      ["speaker", "destination"],
    )!;
    const wire: ExactRangeTarget = JSON.parse(
      JSON.stringify({
        media_seals: { destination: "d", speaker: "s" },
        clips: target.clips.map((clip) => ({
          id: clip.id,
          track_id: clip.track_id,
          source_start: clip.source_start,
          source_end: clip.source_end,
          timeline_start: clip.timeline_start,
          source_id: clip.source_id,
          fade_in_ms: clip.fade_in_ms,
          fade_out_ms: clip.fade_out_ms,
          fade_in_curve: clip.fade_in_curve,
          fade_out_curve: clip.fade_out_curve,
          gain_db: clip.gain_db,
          join_in_mode: clip.join_in_mode,
          mute_regions: clip.mute_regions.map(({ start_s, end_s }) => ({
            end_s,
            start_s,
          })),
        })),
        track_ids: target.track_ids,
        intervals: target.intervals.map(({ start, end }) => ({ end, start })),
        kind: target.kind,
      }),
    );
    return { p, target, wire };
  }

  it("carries a clip's gain and fade curves in the target, and leaves out the defaults", () => {
    const { target } = fixture();
    expect(target.clips[0]).toMatchObject({ gain_db: -3, fade_out_curve: "s" });
    expect(JSON.parse(JSON.stringify(target.clips[1]))).not.toHaveProperty(
      "gain_db",
    );
    expect(JSON.parse(JSON.stringify(target.clips[1]))).not.toHaveProperty(
      "fade_out_curve",
    );
  });

  it("reads a missing gain or curve as 0 dB and linear", () => {
    const { p, wire } = fixture();
    const explicit = {
      ...wire,
      clips: wire.clips.map((clip, index) =>
        index
          ? { ...clip, gain_db: 0, fade_in_curve: "linear" as const }
          : clip,
      ),
    };
    expect(rangeIsCurrent(p, explicit)).toBe(true);
  });

  it("accepts the saved server-shaped target despite object key order", () => {
    const { p, target, wire } = fixture();
    expect(JSON.stringify(wire)).not.toEqual(JSON.stringify(target));
    expect(rangeIsCurrent(JSON.parse(JSON.stringify(p)), wire)).toBe(true);
  });

  it.each([
    ["id", "changed"],
    ["track_id", "destination"],
    ["source_id", "new-recording"],
    ["source_start", 0.1],
    ["source_end", 7.9],
    ["timeline_start", 10.1],
    ["fade_in_ms", 20],
    ["fade_out_ms", 20],
    ["fade_in_curve", "s"],
    ["fade_out_curve", "equal_power"],
    ["gain_db", -4],
    ["join_in_mode", "cut"],
    ["mute_regions", [{ start_s: 1.2, end_s: 1.5 }]],
  ])("rejects changed sealed clip field %s", (field, value) => {
    const { p, wire } = fixture();
    const changed = {
      ...wire,
      clips: wire.clips.map((clip, index) =>
        index ? clip : { ...clip, [field as string]: value },
      ),
    };
    expect(rangeIsCurrent(p, changed)).toBe(false);
  });

  it("keeps media seal values and array ordering meaningful", () => {
    const { p, wire } = fixture();
    expect(
      rangeIsCurrent(p, {
        ...wire,
        media_seals: { ...wire.media_seals, speaker: "changed" },
      }),
    ).toBe(false);
    expect(
      rangeIsCurrent(p, {
        ...wire,
        media_seals: { ...wire.media_seals, extra: "seal" },
      }),
    ).toBe(false);
    expect(
      rangeIsCurrent(p, { ...wire, intervals: [...wire.intervals].reverse() }),
    ).toBe(false);
    expect(rangeIsCurrent(p, { ...wire, track_ids: ["speaker"] })).toBe(false);
    expect(
      rangeIsCurrent(p, { ...wire, clips: [...wire.clips].reverse() }),
    ).toBe(false);
    expect(
      rangeTargetsEqual(wire, { ...wire, intervals: [first(wire.intervals)] }),
    ).toBe(false);
    expect(
      rangeTargetsEqual(wire, {
        ...wire,
        track_ids: [...wire.track_ids].reverse(),
      }),
    ).toBe(false);
    expect(
      rangeTargetsEqual(wire, {
        ...wire,
        intervals: [...wire.intervals].reverse(),
      }),
    ).toBe(false);
    const changed = {
      ...p,
      tracks: p.tracks.map((track) =>
        track.id === "destination"
          ? { ...track, range_media_seal: "replacement" }
          : track,
      ),
    };
    expect(rangeIsCurrent(changed, wire)).toBe(false);
  });
});

describe("a stored timeline range while the words are refreshing", () => {
  const base = project([placement("a", 0, 8, 0)]);
  const stored = makeRangeTarget(base, [{ start: 1, end: 7 }], ["speaker"])!;
  const wordFree: ProjectView = {
    ...base,
    meta: {
      ...base.meta,
      hydration: { ...base.meta.hydration, transcript_words: false },
    },
  };
  const made = (): Selection => ({ kind: "range", target: stored });

  it("is refused when it was made from Script words, until the words are back", () => {
    const range = made();
    markScriptRange(range, "share:guest");
    expect(resolveSelectionRange(wordFree, range)).toEqual({
      targets: [],
      reason: TRANSCRIPT_REFRESHING,
      refreshing: true,
    });
    expect(resolveSelectionRange(base, range).targets).toEqual([stored]);
  });

  it("does not wait on the host's own computer, where the words are their own", () => {
    const range = made();
    markScriptRange(range, "/shows/ep-1");
    expect(isScriptRange(range)).toBe(true);
    expect(resolveSelectionRange(wordFree, range).targets).toEqual([stored]);
  });

  it("resolves as before when it was drawn on the timeline, whoever draws it", () => {
    expect(resolveSelectionRange(wordFree, made()).targets).toEqual([stored]);
  });

  it("belongs to the one object marked, not to an equal copy", () => {
    const range = made();
    markScriptRange(range, "share:guest");
    expect(isScriptRange({ kind: "range", target: stored })).toBe(false);
    expect(isScriptRange(null)).toBe(false);
  });
});
