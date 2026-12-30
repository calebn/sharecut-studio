import { describe, expect, it, vi } from "vitest";
import { clipRow, minimalProject, sampleTrack } from "../../../test/fixtures";
import type {
  CombinedUtterance,
  ProjectView,
  TrackView,
} from "../../../types/project";
import { patchClipTrim } from "../../../utils/ripplePreview";
import { longUtterances } from "./scriptHostFixtures";
import {
  NO_BOUNDARIES,
  NO_PENDING,
  NO_UTTERANCES,
  personOf,
  scriptModelFor,
  scriptModelForInputs,
} from "./scriptHostModel";
import * as scriptModelModule from "./scriptModel";

function projectWithTranscript(): ProjectView {
  const utterances = longUtterances(6);
  return minimalProject({
    tracks: [
      sampleTrack({ id: "mira-voice", speaker: "Mira" }),
      sampleTrack({ id: "tomas-voice", speaker: "Tomas" }),
    ],
    clips: {
      tracks: {
        "mira-voice": [
          clipRow({
            id: "m1",
            track_id: "mira-voice",
            source_start: 0,
            source_end: 10,
            timeline_start: 0,
            timeline_end: 10,
          }),
        ],
        "tomas-voice": [
          clipRow({
            id: "t1",
            track_id: "tomas-voice",
            source_start: 0,
            source_end: 10,
            timeline_start: 0,
            timeline_end: 10,
          }),
        ],
      },
      clip_count: 2,
    },
    transcript: { utterances },
    edit_boundaries: [],
    pending_edits: [],
  });
}

describe("scriptModelFor memoization", () => {
  it("returns the exact same ScriptHostModel when only clips, duration, or history change", () => {
    const base = projectWithTranscript();
    const first = scriptModelFor(base);

    const trimmed = patchClipTrim(base, "m1", "out", 8, "ripple");
    expect(trimmed).not.toBe(base);
    expect(scriptModelFor(trimmed)).toBe(first);

    const relabeledDuration: ProjectView = {
      ...trimmed,
      timeline_duration_sec: 123,
      history: {
        ...trimmed.history,
        cursor: trimmed.history.cursor + 1,
      },
    };
    expect(scriptModelFor(relabeledDuration)).toBe(first);
  });

  it("rebuilds when utterances, boundaries, or pending_edits change reference", () => {
    const base = projectWithTranscript();
    const first = scriptModelFor(base);

    const nextUtterances: CombinedUtterance[] = [
      ...(base.transcript?.utterances ?? []),
    ];
    const withUtterances = {
      ...base,
      transcript: { utterances: nextUtterances },
    };
    const afterUtterances = scriptModelFor(withUtterances);
    expect(afterUtterances).not.toBe(first);

    const withBoundaries = {
      ...base,
      edit_boundaries: [...(base.edit_boundaries ?? [])],
    };
    expect(scriptModelFor(withBoundaries)).not.toBe(first);

    const withPending = {
      ...base,
      pending_edits: [...base.pending_edits],
    };
    expect(scriptModelFor(withPending)).not.toBe(first);
  });

  it("keeps the model when the tracks are copied, muted or faded", () => {
    const base = projectWithTranscript();
    const first = scriptModelFor(base);

    expect(scriptModelFor({ ...base, tracks: [...base.tracks] })).toBe(first);
    const mixed = base.tracks.map((track) => ({
      ...track,
      muted: true,
      gain_db: -6,
    }));
    expect(scriptModelFor({ ...base, tracks: mixed })).toBe(first);
  });

  it("rebuilds with the new name and colour when a speaker, the order or the list changes", () => {
    const base = projectWithTranscript();
    const first = scriptModelFor(base);
    const [mira, tomas] = base.tracks as [TrackView, TrackView];
    const speakersOf = (tracks: TrackView[]) => {
      const built = scriptModelFor({ ...base, tracks });
      expect(built).not.toBe(first);
      return new Map(
        built.model.turns.map((turn) => [turn.speakerId, turn.speaker]),
      );
    };

    const unnamed = longUtterances(6).map((u) => ({ ...u, speaker: "" }));
    const bare = { ...base, transcript: { utterances: unnamed } };
    const renamed = scriptModelFor({
      ...bare,
      tracks: [{ ...mira, speaker: "Maya" }, tomas],
    });
    expect(renamed).not.toBe(scriptModelFor(bare));
    expect(
      renamed.model.turns.find((turn) => turn.speakerId === "mira-voice")
        ?.speaker.name,
    ).toBe("Maya");

    expect(speakersOf([tomas, mira]).get("mira-voice")?.colorIndex).toBe(1);
    const added = sampleTrack({ id: "intro", speaker: "Intro" });
    const shifted = speakersOf([added, mira, tomas]);
    expect(shifted.get("mira-voice")?.colorIndex).toBe(1);
    expect(shifted.get("tomas-voice")?.colorIndex).toBe(2);
  });

  it("keeps only the latest roster's model for the same transcript", () => {
    const base = projectWithTranscript();
    const first = scriptModelFor(base);
    const [mira, tomas] = base.tracks as [TrackView, TrackView];

    const swapped = scriptModelFor({ ...base, tracks: [tomas, mira] });
    expect(swapped).not.toBe(first);

    const back = scriptModelFor(base);
    expect(back).not.toBe(first);
    expect(scriptModelFor(base)).toBe(back);
  });

  it("keeps distinct empty-transcript projects cached without thrashing", () => {
    const alpha = minimalProject({
      project_path: "/tmp/alpha.json",
      tracks: [sampleTrack({ id: "a", speaker: "Alpha" })],
    });
    const beta = minimalProject({
      project_path: "/tmp/beta.json",
      tracks: [sampleTrack({ id: "b", speaker: "Beta" })],
    });

    const alphaModel = scriptModelFor(alpha);
    const betaModel = scriptModelFor(beta);

    expect(scriptModelFor({ ...alpha, timeline_duration_sec: 50 })).toBe(
      alphaModel,
    );
    expect(scriptModelFor({ ...beta, timeline_duration_sec: 60 })).toBe(
      betaModel,
    );
  });

  it("shares one cache between scriptModelForInputs and scriptModelFor without rebuilding", () => {
    const buildSpy = vi.spyOn(scriptModelModule, "buildScriptBase");
    try {
      const base = projectWithTranscript();
      const fromInputs = scriptModelForInputs({
        utterances: base.transcript?.utterances ?? NO_UTTERANCES,
        boundaries: base.edit_boundaries ?? NO_BOUNDARIES,
        pending: base.pending_edits ?? NO_PENDING,
        tracks: base.tracks,
      });

      expect(scriptModelFor(base)).toBe(fromInputs);
      expect(buildSpy).toHaveBeenCalledTimes(1);
    } finally {
      buildSpy.mockRestore();
    }
  });
});

describe("personOf", () => {
  it("resolves speaker names and palette color indices via indexed track lookup", () => {
    const lookup = personOf([
      sampleTrack({ id: "t0", speaker: "Host" }),
      sampleTrack({ id: "t1", speaker: "Guest" }),
      sampleTrack({ id: "t1", speaker: "DuplicateIgnored" }),
    ]);
    expect(lookup("t0", "")).toEqual({ name: "Host", colorIndex: 0 });
    expect(lookup("t1", "")).toEqual({ name: "Guest", colorIndex: 1 });
    expect(lookup("t1", "Override")).toEqual({
      name: "Override",
      colorIndex: 1,
    });
    expect(lookup("missing", "")).toEqual({ name: "missing", colorIndex: 0 });
  });
});

describe("hostBaseOf parity for suppressed, cutAway, unsure, and untimed utterances", () => {
  it("computes texts, silent, unsure, cutAway, and hasWords identically for mixed utterances", () => {
    const utterances: CombinedUtterance[] = [
      {
        track_id: "mira-voice",
        source_id: null,
        speaker: "Mira",
        start: 0,
        end: 1,
        text: "untimed",
        words: [],
      },
      {
        track_id: "mira-voice",
        source_id: "s1",
        speaker: "Mira",
        start: 1,
        end: 3,
        text: "alpha beta gamma",
        suppressed_only: true,
        words: [
          {
            text: "alpha",
            start: 1,
            end: 1.5,
            word_index: 0,
            timeline_start: 1,
            timeline_end: 1.5,
            unsure: true,
            suppressed: true,
          },
          {
            text: "beta",
            start: 1.5,
            end: 2,
            word_index: 1,
            timeline_start: null,
            timeline_end: null,
            mappable: false,
            unsure: true,
            suppressed: true,
          },
        ],
      },
      {
        track_id: "tomas-voice",
        source_id: null,
        speaker: "Tomas",
        start: 3,
        end: 5,
        text: "gamma delta",
        words: [
          {
            text: "gamma",
            start: 3,
            end: 3.5,
            word_index: 0,
            timeline_start: 3,
            timeline_end: 3.5,
            unsure: true,
          },
          {
            text: "delta",
            start: 3.5,
            end: 4,
            word_index: 1,
            timeline_start: null,
            timeline_end: null,
            mappable: false,
            unsure: true,
          },
        ],
      },
    ];
    const host = scriptModelForInputs({
      utterances,
      boundaries: NO_BOUNDARIES,
      pending: NO_PENDING,
      tracks: [
        sampleTrack({ id: "mira-voice", speaker: "Mira" }),
        sampleTrack({ id: "tomas-voice", speaker: "Tomas" }),
      ],
    });
    expect(host.hasWords).toBe(true);
    expect(host.texts).toEqual(["untimed", "alpha", "beta", "gamma", "delta"]);
    expect([...host.silent]).toEqual([1, 2]);
    expect([...host.cutAway]).toEqual(["mira-voice:s1:1", "tomas-voice::1"]);
    expect(host.unsure).toEqual([3]);
  });
});
