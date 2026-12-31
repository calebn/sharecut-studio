import { render, screen } from "@testing-library/react";
import { createElement } from "react";
import { describe, expect, it, vi } from "vitest";
import type { NeedTarget } from "../../models";
import { at, first } from "../../test/at";
import { pipelineJobSnapshot, sampleTrack } from "../../test/fixtures";
import {
  type ReadyInput,
  readyRows,
  readySummary,
  rowOutcome,
  rowProgress,
} from "./prepareMappers";
import {
  languagePlanOf,
  oneRunSkipSteps,
  planNote,
  type RerunPlan,
  reuseNote,
} from "./preparePlan";
import {
  countSourceFiles,
  prepareSessions,
  sourceTracks,
  transcriptIndex,
} from "./prepareSessions";
import {
  applyCleanup,
  cleanupFromConfig,
  handoffProps,
  isWorking,
  PROCESS_NEW_AUDIO,
  prepareHandoff,
  preparePhase,
  STILL_GETTING_READY,
  vocabularyChips,
  vocabularyFromChips,
} from "./prepareSettings";
import { ReadyList, type ReadyRowId } from "./ReadyList";

const WHISPER_NEED: NeedTarget = {
  id: "whisper",
  variant: "large-v3-turbo",
  label: "Whisper",
  size: "1.6 GB",
};
const ALIGNER_NEED: NeedTarget = {
  id: "word-aligner",
  variant: null,
  label: "Word timing",
  size: "360 MB",
};

function step(name: string, status: string, extra = {}) {
  return { name, status, elapsed_sec: 1, error: null, ...extra };
}

const base: ReadyInput = {
  sourceCount: 3,
  fileCount: 3,
  ingestBusy: false,
  transcribed: false,
  starting: false,
  job: null,
  pendingSuggestions: 0,
  model: null,
  approximateTiming: null,
  keepFixes: null,
};

const sessionBase = {
  transcribed: new Set<string>(),
  mayManage: true,
  ingestBusy: false,
  playingId: null,
  splitting: {},
  splitFailed: {},
  job: null,
};

describe("sourceTracks", () => {
  it("keeps the dialogue tracks, in project order", () => {
    const tracks = [
      sampleTrack({ id: "a" }),
      sampleTrack({ id: "m", role: "music" }),
      sampleTrack({ id: "b" }),
    ];
    expect(sourceTracks(tracks).map((t) => t.id)).toEqual(["a", "b"]);
  });
});

it("counts a replaced lane's recording separately from its former split", () => {
  const sibling = sampleTrack({
    speaker_split_id: "room",
    speaker_audio_sec: 0,
  });
  const otherSibling = sampleTrack({
    speaker_split_id: "room",
    speaker_audio_sec: 5,
  });
  const replacement = sampleTrack({
    speaker_split_id: "room",
    speaker_audio_sec: null,
  });
  expect(countSourceFiles([sibling, otherSibling, replacement])).toBe(2);
});

describe("transcriptIndex", () => {
  it("names the tracks that have words and how many voices each holds", () => {
    const { transcribed, voices } = transcriptIndex([
      { track_id: "a", speaker: "Maya" },
      { track_id: "a", speaker: "Joss" },
      { track_id: "b", speaker: "Anneke" },
    ]);
    expect([...transcribed]).toEqual(["a", "b"]);
    expect(voices.get("a")).toBe(2);
    expect(transcriptIndex(undefined).transcribed.size).toBe(0);
  });

  it("counts a track the server flags or that has words, never dropping one for the other", () => {
    const { transcribed } = transcriptIndex(
      [
        { track_id: "c", speaker: "Noor" },
        { track_id: "e", speaker: "Ines" },
      ],
      [
        sampleTrack({ id: "a", transcribed: true }),
        sampleTrack({ id: "b", transcribed: false }),
        sampleTrack({ id: "c" }),
        sampleTrack({ id: "d" }),
        sampleTrack({ id: "e", transcribed: false }),
      ],
    );
    expect([...transcribed].sort()).toEqual(["a", "c", "e"]);
  });

  it("does not count the words of a file that was replaced", () => {
    const { transcribed } = transcriptIndex(
      [
        { track_id: "a", speaker: "Noor" },
        { track_id: "b", speaker: "Ines" },
      ],
      [
        sampleTrack({ id: "a", transcribed: true, transcript_stale: false }),
        sampleTrack({ id: "b", transcribed: false, transcript_stale: true }),
      ],
    );
    expect([...transcribed]).toEqual(["a"]);
  });
});

const TRANSCRIBE_HALF = {
  step: "transcribe_tracks",
  unit: "tracks",
  current: 1,
  total: 2,
  fraction: 0.5,
  eta_sec: null,
};

describe("prepareSessions", () => {
  const tracks = [
    sampleTrack({ id: "maya", speaker: "Maya", duration_sec: 860 }),
    sampleTrack({ id: "t2", speaker: null, duration_sec: 120 }),
  ];

  it("is empty with no dialogue track", () => {
    expect(
      prepareSessions({
        ...sessionBase,
        tracks: [sampleTrack({ role: "music" })],
      }),
    ).toEqual([]);
  });

  it("groups the sources in one session with its numbers", () => {
    const session = first(prepareSessions({ ...sessionBase, tracks }));
    expect(session).toMatchObject({
      title: "Session 1",
      people: 1,
      takes: 2,
      duration: "14:20",
      targetLocked: true,
      status: "idle",
    });
    expect(session.sources.map((s) => [s.id, s.state, s.name])).toEqual([
      ["maya", "ready", "Maya"],
      ["t2", "needs-name", ""],
    ]);
    expect(session.sources[0]).toMatchObject({
      fileName: "maya.wav",
      audioTime: "14:20 of audio",
    });
  });

  it("offers to merge a speaker's track into another speaker's only", () => {
    const lanes = ["room", "room_ben", "room_crosstalk"].map((id) =>
      sampleTrack({ id, speaker: id, speaker_split_id: "split_1" }),
    );
    const session = first(
      prepareSessions({ ...sessionBase, mayManage: true, tracks: lanes }),
    );
    expect(session.sources.map((source) => source.mergeInto)).toEqual([
      ["room_ben"],
      ["room"],
      ["room", "room_ben"],
    ]);
  });

  it("shows upload and probe states while an import runs", () => {
    const session = first(
      prepareSessions({
        ...sessionBase,
        ingestBusy: true,
        tracks: [
          sampleTrack({ id: "u", media_path: null, duration_sec: null }),
          sampleTrack({ id: "p", duration_sec: null }),
          sampleTrack({ id: "r" }),
        ],
      }),
    );
    expect(session.sources.map((s) => s.state)).toEqual([
      "uploading",
      "probing",
      "needs-name",
    ]);
  });

  it("fails a track that has no audio once the import is over", () => {
    const session = first(
      prepareSessions({
        ...sessionBase,
        tracks: [sampleTrack({ media_path: null }), sampleTrack({ id: "b" })],
      }),
    );
    expect(session.sources[0]).toMatchObject({
      state: "failed",
      cause: "This track has no audio yet.",
    });
  });

  it("offers one-step Split speakers on every unsplit track with audio without guessing count", () => {
    const only = first(
      first(
        prepareSessions({
          ...sessionBase,
          tracks: [sampleTrack({ id: "solo", speaker: "Maya" })],
        }),
      ).sources,
    );
    expect(only).toMatchObject({ state: "ready", canSplit: true });
    const many = first(
      prepareSessions({
        ...sessionBase,
        tracks: [sampleTrack({ id: "a" }), sampleTrack({ id: "b" })],
      }),
    ).sources;
    expect(many.map((s) => s.canSplit)).toEqual([true, true]);
    expect(many.map((s) => s.state)).toEqual(["needs-name", "needs-name"]);
  });

  it("does not offer Split speakers on a lane that is already split", () => {
    const lane = first(
      first(
        prepareSessions({
          ...sessionBase,
          tracks: [sampleTrack({ id: "a", speaker_split_id: "s1" })],
        }),
      ).sources,
    );
    expect(lane.canSplit).toBe(false);
  });

  it("does not offer the split to a guest, or on a lane that is already split", () => {
    const guest = first(
      first(
        prepareSessions({
          ...sessionBase,
          mayManage: false,
          tracks: [sampleTrack()],
        }),
      ).sources,
    );
    expect(guest.canSplit).toBe(false);
    const lane = first(
      first(
        prepareSessions({
          ...sessionBase,
          tracks: [sampleTrack({ speaker_split_id: "s1" })],
        }),
      ).sources,
    );
    expect(lane.canSplit).toBe(false);
  });

  it("follows a split in flight and its failure", () => {
    const tracks2 = [sampleTrack({ id: "a" }), sampleTrack({ id: "b" })];
    const session = first(
      prepareSessions({
        ...sessionBase,
        tracks: tracks2,
        splitting: { a: { detail: "Finding voices", progress: 0.5 } },
        splitFailed: { b: "Could not tell the voices apart." },
        playingId: "b",
      }),
    );
    expect(first(session.sources)).toMatchObject({
      state: "splitting",
      splitDetail: "Finding voices",
      progress: 0.5,
    });
    expect(at(session.sources, 1)).toMatchObject({
      state: "failed",
      cause: "Could not tell the voices apart.",
      playing: true,
    });
  });

  it("reports the job on the session", () => {
    const running = first(
      prepareSessions({
        ...sessionBase,
        tracks,
        job: pipelineJobSnapshot({
          status: "running",
          current: 1,
          total: 4,
          steps: [step("transcribe_tracks", "running")],
          step_progress: TRANSCRIBE_HALF,
        }),
      }),
    );
    expect(running).toMatchObject({ status: "running", progress: 0.5 });
    const failed = first(
      prepareSessions({
        ...sessionBase,
        tracks,
        job: pipelineJobSnapshot({ status: "error" }),
      }),
    );
    expect(failed.status).toBe("failed");
    const done = first(
      prepareSessions({
        ...sessionBase,
        tracks,
        transcribed: new Set(["maya", "t2"]),
      }),
    );
    expect(done.status).toBe("done");
  });

  it("takes the header percent from the transcribe step, not the step counter", () => {
    const session = first(
      prepareSessions({
        ...sessionBase,
        tracks,
        job: pipelineJobSnapshot({
          status: "running",
          current: 3,
          total: 4,
          steps: [step("transcribe_tracks", "running")],
          step_progress: { ...TRANSCRIBE_HALF, fraction: 0.25, current: 1 },
        }),
      }),
    );
    expect(session.progress).toBe(0.25);
  });

  it("shows no percent while the transcribe step reports no figure", () => {
    const session = first(
      prepareSessions({
        ...sessionBase,
        tracks,
        job: pipelineJobSnapshot({
          status: "running",
          current: 1,
          total: 4,
          steps: [step("transcribe_tracks", "running")],
        }),
      }),
    );
    expect(session).toMatchObject({ status: "running" });
    expect(session.progress).toBeUndefined();
  });

  it("says Transcribed once the transcribe row is done while the run goes on", () => {
    const session = first(
      prepareSessions({
        ...sessionBase,
        tracks,
        transcribed: new Set(["maya", "t2"]),
        job: pipelineJobSnapshot({
          status: "running",
          current: 3,
          total: 4,
          steps: [
            step("transcribe_tracks", "ok"),
            step("align_tracks", "running"),
          ],
          step_progress: {
            ...TRANSCRIBE_HALF,
            step: "align_tracks",
            unit: "items",
          },
        }),
      }),
    );
    expect(session.status).toBe("done");
    expect(session.progress).toBeUndefined();
  });

  it("says Transcribed when the row is done before the track flag refreshes", () => {
    const session = first(
      prepareSessions({
        ...sessionBase,
        tracks,
        job: pipelineJobSnapshot({
          status: "running",
          steps: [
            step("transcribe_tracks", "ok"),
            step("align_tracks", "running"),
          ],
        }),
      }),
    );
    expect(session.status).toBe("done");
  });

  it("keeps saying Transcribing, with no percent, before the transcribe step starts", () => {
    const queued = first(
      prepareSessions({
        ...sessionBase,
        tracks,
        job: pipelineJobSnapshot({ status: "queued", steps: [] }),
      }),
    );
    const early = first(
      prepareSessions({
        ...sessionBase,
        tracks,
        job: pipelineJobSnapshot({
          status: "running",
          steps: [step("ingest_tracks", "running")],
        }),
      }),
    );
    for (const session of [queued, early]) {
      expect(session.status).toBe("running");
      expect(session.progress).toBeUndefined();
    }
  });
});

describe("rowProgress", () => {
  const running = (over = {}) =>
    pipelineJobSnapshot({
      status: "running",
      steps: [step("transcribe_tracks", "running")],
      step_progress: TRANSCRIBE_HALF,
      ...over,
    });

  it("is null-safe without a job", () => {
    expect(rowProgress(null, "transcribe")).toBeUndefined();
  });

  it("gives the running row the step's own fraction", () => {
    expect(rowProgress(running(), "transcribe")).toEqual({
      value: 0.5,
      detail: "1 of 2 done",
    });
  });

  it("does not read the step counter", () => {
    const job = running({ current: 3, total: 4, step_progress: undefined });
    expect(rowProgress(job, "transcribe")).toBeUndefined();
  });

  it("gives a row whose step is not the reporting step no bar", () => {
    const job = running({
      steps: [step("transcribe_tracks", "running")],
      step_progress: {
        ...TRANSCRIBE_HALF,
        step: "balance_tracks",
      },
    });
    expect(rowProgress(job, "transcribe")).toBeUndefined();
    expect(rowProgress(job, "clean")).toBeUndefined();
  });

  it("gives a row that is not running no bar", () => {
    const job = running({ steps: [step("transcribe_tracks", "ok")] });
    expect(rowProgress(job, "transcribe")).toBeUndefined();
  });

  it("gives no bar for a single-unit total", () => {
    const job = running({
      step_progress: { ...TRANSCRIBE_HALF, current: 0, total: 1, fraction: 0 },
    });
    expect(rowProgress(job, "transcribe")).toBeUndefined();
  });

  it("passes a time left only for a step counted in seconds", () => {
    const tracks = { ...TRANSCRIBE_HALF, eta_sec: 40 };
    expect(
      rowProgress(running({ step_progress: tracks }), "transcribe"),
    ).not.toHaveProperty("etaSec");
  });

  it("passes a time left only when the server gave one", () => {
    const seconds = {
      ...TRANSCRIBE_HALF,
      unit: "seconds",
      current: 30,
      total: 120,
      fraction: 0.25,
    };
    expect(
      rowProgress(
        running({ step_progress: { ...seconds, eta_sec: 92 } }),
        "transcribe",
      ),
    ).toMatchObject({ etaSec: 92 });
    expect(
      rowProgress(running({ step_progress: seconds }), "transcribe"),
    ).not.toHaveProperty("etaSec");
  });

  it("holds the value to 0..1", () => {
    const job = running({
      step_progress: { ...TRANSCRIBE_HALF, fraction: 1.4 },
    });
    expect(rowProgress(job, "transcribe")?.value).toBe(1);
  });
});

describe("rowOutcome", () => {
  it("is null without a job", () => {
    expect(rowOutcome(null, "align")).toBeNull();
  });

  it("reads a row from the steps that belong to it", () => {
    const job = pipelineJobSnapshot({
      status: "running",
      steps: [
        step("ingest_tracks", "ok"),
        step("transcribe_tracks", "ok"),
        step("align_tracks", "running"),
      ],
    });
    expect(rowOutcome(job, "add")?.state).toBe("done");
    expect(rowOutcome(job, "transcribe")?.state).toBe("done");
    expect(rowOutcome(job, "align")?.state).toBe("running");
    expect(rowOutcome(job, "clean")?.state).toBe("queued");
  });

  it("reads the room tone bed as part of Line up tracks while it runs", () => {
    const job = pipelineJobSnapshot({
      status: "running",
      steps: [
        step("ingest_tracks", "ok"),
        step("transcribe_tracks", "ok"),
        step("align_tracks", "ok"),
        step("require_align_accept", "ok"),
        step("extract_room_tone_beds", "running"),
      ],
    });
    expect(rowOutcome(job, "align")?.state).toBe("running");
    expect(rowOutcome(job, "clean")?.state).toBe("queued");
  });

  it("keeps Line up tracks running when the bed is done and the merge runs", () => {
    const job = pipelineJobSnapshot({
      status: "running",
      steps: [
        step("ingest_tracks", "ok"),
        step("transcribe_tracks", "ok"),
        step("align_tracks", "ok"),
        step("require_align_accept", "ok"),
        step("extract_room_tone_beds", "ok"),
        step("merge_transcript", "running"),
      ],
    });
    expect(rowOutcome(job, "align")?.state).toBe("running");
    expect(rowOutcome(job, "clean")?.state).toBe("queued");
  });

  it("keeps Line up tracks running between the bed finishing and the merge starting", () => {
    const job = pipelineJobSnapshot({
      status: "running",
      steps: [
        step("ingest_tracks", "ok"),
        step("transcribe_tracks", "ok"),
        step("align_tracks", "ok"),
        step("require_align_accept", "ok"),
        step("extract_room_tone_beds", "ok"),
      ],
    });
    expect(rowOutcome(job, "align")?.state).toBe("running");
    expect(rowOutcome(job, "clean")?.state).toBe("queued");
  });

  it("keeps Line up tracks running while gate fill runs before merge", () => {
    const job = pipelineJobSnapshot({
      status: "running",
      steps: [
        step("ingest_tracks", "ok"),
        step("transcribe_tracks", "ok"),
        step("align_tracks", "ok"),
        step("require_align_accept", "ok"),
        step("extract_room_tone_beds", "ok"),
        step("fill_gate_holes", "running"),
      ],
    });
    expect(rowOutcome(job, "align")?.state).toBe("running");
    expect(rowOutcome(job, "clean")?.state).toBe("queued");
  });

  it("moves from Line up tracks to Clean once, when clean audio starts", () => {
    const job = pipelineJobSnapshot({
      status: "running",
      steps: [
        step("ingest_tracks", "ok"),
        step("transcribe_tracks", "ok"),
        step("align_tracks", "ok"),
        step("require_align_accept", "ok"),
        step("extract_room_tone_beds", "ok"),
        step("fill_gate_holes", "ok"),
        step("merge_transcript", "ok"),
        step("clean_audio", "running"),
      ],
    });
    expect(rowOutcome(job, "align")?.state).toBe("done");
    expect(rowOutcome(job, "clean")?.state).toBe("running");
  });

  it("reads Clean done when only the bed ran in its group", () => {
    const job = pipelineJobSnapshot({
      status: "ok",
      skip_steps: ["fill_gate_holes", "clean_audio", "compress_tracks"],
      steps: [
        step("ingest_tracks", "ok"),
        step("transcribe_tracks", "ok"),
        step("align_tracks", "ok"),
        step("require_align_accept", "ok"),
        step("extract_room_tone_beds", "ok"),
      ],
    });
    expect(rowOutcome(job, "clean")?.state).toBe("done");
  });

  it("fails the row whose step failed, with the step's error", () => {
    const job = pipelineJobSnapshot({
      status: "error",
      steps: [step("clean_audio", "error", { error: "Out of memory" })],
    });
    expect(rowOutcome(job, "clean")).toEqual({
      state: "failed",
      error: "Out of memory",
    });
  });

  it("fails Clean, not Line up tracks, when the room tone bed fails", () => {
    const job = pipelineJobSnapshot({
      status: "error",
      steps: [
        step("align_tracks", "ok"),
        step("extract_room_tone_beds", "error", { error: "No quiet stretch" }),
      ],
    });
    expect(rowOutcome(job, "clean")).toEqual({
      state: "failed",
      error: "No quiet stretch",
    });
    expect(rowOutcome(job, "align")?.state).toBe("done");
  });

  it("keeps the bed with Clean through a run where Line up tracks is skipped", () => {
    const skip = ["align_tracks", "require_align_accept"];
    const bed = pipelineJobSnapshot({
      status: "running",
      skip_steps: skip,
      steps: [
        step("ingest_tracks", "ok"),
        step("extract_room_tone_beds", "running"),
      ],
    });
    expect(rowOutcome(bed, "align")?.state).not.toBe("running");
    expect(rowOutcome(bed, "clean")?.state).toBe("running");
    const merge = pipelineJobSnapshot({
      status: "running",
      skip_steps: skip,
      steps: [
        step("ingest_tracks", "ok"),
        step("extract_room_tone_beds", "ok"),
        step("merge_transcript", "running"),
      ],
    });
    expect(rowOutcome(merge, "align")?.state).toBe("running");
    expect(rowOutcome(merge, "clean")?.state).toBe("running");
  });

  it("does not mark omitted work done when the job finishes", () => {
    const job = pipelineJobSnapshot({
      status: "ok",
      steps: [step("ingest_tracks", "ok")],
    });
    expect(rowOutcome(job, "suggest")?.state).toBe("queued");
  });

  it("fails the first row that never started when the job stopped early", () => {
    const stopped = pipelineJobSnapshot({
      status: "cancelled",
      steps: [step("ingest_tracks", "ok")],
    });
    expect(rowOutcome(stopped, "transcribe")).toEqual({
      state: "failed",
      error: "Stopped before this step.",
    });
  });
});

describe("the idle Transcribe row", () => {
  const transcribeOf = (over: Partial<ReadyInput>) =>
    readyRows({ ...base, ...over }).find((row) => row.id === "transcribe");
  const ONE =
    "Transcribes your audio, then cleans and levels it. Time depends on this computer.";
  const MANY =
    "Transcribes your audio, then lines up, cleans and levels the tracks. Time depends on this computer.";
  const finishedJob = pipelineJobSnapshot({
    status: "ok",
    steps: [step("transcribe", "ok")],
  });
  const stoppedJob = pipelineJobSnapshot({ status: "paused", steps: [] });

  it.each([
    [1, ONE],
    [2, MANY],
    [3, MANY],
    [5, MANY],
  ])(
    "labels it Prepare audio and says what happens for %i sources",
    (sourceCount, rest) => {
      const enabledSteps = [
        "transcribe_tracks",
        "clean_audio",
        "balance_tracks",
      ];
      if (sourceCount > 1) enabledSteps.push("align_tracks");
      expect(transcribeOf({ sourceCount, enabledSteps })).toMatchObject({
        detail: `Not started. ${rest}`,
        action: { label: "Prepare audio", run: "try-again" },
      });
    },
  );

  it("describes the Advanced selection when alignment is off for multiple sources", () => {
    expect(
      transcribeOf({
        sourceCount: 2,
        enabledSteps: ["transcribe_tracks", "clean_audio", "balance_tracks"],
        job: stoppedJob,
        jobCoversMedia: true,
      })?.detail,
    ).toBe(
      "Not transcribed yet. Runs the steps selected in Advanced. Time depends on this computer.",
    );
  });

  it("never counts tracks", () => {
    for (const sourceCount of [1, 2, 3, 7]) {
      expect(transcribeOf({ sourceCount })?.detail).not.toMatch(
        /\d+ tracks?|both tracks|all \d+/i,
      );
    }
  });

  it("keeps the status words when a job covers the audio but the transcript is missing", () => {
    expect(
      transcribeOf({ sourceCount: 2, job: stoppedJob, jobCoversMedia: true }),
    ).toMatchObject({
      detail: `Not transcribed yet. ${MANY}`,
      action: { label: "Prepare audio", run: "try-again" },
    });
  });

  it("reads Not started when the job does not cover the audio", () => {
    expect(
      transcribeOf({ sourceCount: 2, job: finishedJob, jobCoversMedia: false }),
    ).toMatchObject({ detail: `Not started. ${MANY}` });
    expect(transcribeOf({ sourceCount: 2, job: finishedJob })).toMatchObject({
      detail: `Not started. ${MANY}`,
    });
  });

  it("offers no Start label on any idle row, only Prepare audio on Transcribe", () => {
    for (const sourceCount of [1, 2, 3]) {
      const rows = readyRows({ ...base, sourceCount });
      expect(rows.map((row) => [row.id, row.action?.label])).toEqual([
        ["add", undefined],
        ["transcribe", "Prepare audio"],
        ["align", undefined],
        ["clean", undefined],
        ["suggest", undefined],
      ]);
      const { unmount } = render(
        createElement(ReadyList, { rows, onAction: vi.fn() }),
      );
      expect(
        screen.getByRole("button", { name: "Prepare audio, Transcribe" }),
      ).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /^Start/ })).toBeNull();
      unmount();
    }
  });

  it("makes no promise of time left in any idle state", () => {
    const states: Partial<ReadyInput>[] = [
      {},
      { job: stoppedJob, jobCoversMedia: true },
      { starting: true },
    ];
    for (const over of states) {
      for (const sourceCount of [1, 2, 3]) {
        const detail = transcribeOf({ sourceCount, ...over })?.detail ?? "";
        expect(detail).not.toMatch(/time left|remaining|ETA/i);
      }
    }
  });

  it("shows the measured sound-scan time on Find suggestions when given", () => {
    const rows = readyRows({ ...base, soundScanTime: "about 1 min 10 s" });
    expect(rows.find((row) => row.id === "suggest")?.detail).toContain(
      "about 1 min 10 s",
    );
  });

  it("shows no sound-scan time when it is not given", () => {
    const rows = readyRows({ ...base, soundScanTime: null });
    expect(rows.find((row) => row.id === "suggest")?.detail ?? "").not.toMatch(
      /about \d/,
    );
  });
});

describe("readyRows", () => {
  it("has no rows without sources", () => {
    expect(readyRows({ ...base, sourceCount: 0 })).toEqual([]);
  });

  it("queues the work after an import and offers Prepare audio when nothing is going", () => {
    const rows = readyRows(base);
    expect(rows.map((r) => [r.id, r.state])).toEqual([
      ["add", "done"],
      ["transcribe", "queued"],
      ["align", "queued"],
      ["clean", "queued"],
      ["suggest", "queued"],
    ]);
    expect(at(rows, 1).action).toEqual({
      label: "Prepare audio",
      run: "try-again",
    });
    expect(
      at(readyRows({ ...base, starting: true }), 1).action,
    ).toBeUndefined();
  });

  it("shows setup waiting without a competing Start action", () => {
    const rows = readyRows({ ...base, waitingForSetup: true });
    expect(rows.find((row) => row.id === "transcribe")).toMatchObject({
      state: "queued",
      detail: "Waiting for setup",
    });
    expect(rows.every((row) => row.action === undefined)).toBe(true);
    expect(
      preparePhase({
        sources: base.sourceCount,
        ingestBusy: false,
        checking: false,
        waitingForSetup: true,
        rows,
      }),
    ).toEqual({ phase: "waiting-for-setup" });
  });

  it("shows the model need, not a bare wait, when setup waits on a missing model", () => {
    const rows = readyRows({
      ...base,
      waitingForSetup: true,
      model: WHISPER_NEED,
    });
    expect(rows.find((row) => row.id === "transcribe")).toMatchObject({
      state: "needs-you",
      model: WHISPER_NEED,
    });
  });

  it("does not call new audio done because an earlier run finished", () => {
    const finished = pipelineJobSnapshot({
      status: "ok",
      steps: [step("transcribe", "ok"), step("analyze", "ok")],
    });
    const rows = readyRows({
      ...base,
      sourceCount: 1,
      job: finished,
      jobCoversMedia: false,
    });
    expect(rows.map((r) => [r.id, r.state])).toEqual([
      ["add", "done"],
      ["transcribe", "queued"],
      ["align", "queued"],
      ["clean", "queued"],
      ["suggest", "queued"],
    ]);
    expect(rows[1]).toMatchObject({
      detail:
        "Not started. Transcribes your audio, then cleans and levels it. Time depends on this computer.",
      action: { label: "Prepare audio", run: "try-again" },
    });
    expect(
      readyRows({ ...base, job: finished, starting: true })[1],
    ).toMatchObject({
      state: "queued",
      detail: "Starts in a moment",
    });
    expect(
      preparePhase({
        sources: 1,
        ingestBusy: false,
        checking: false,
        rows: readyRows({ ...base, job: finished, starting: true }),
      }).phase,
    ).toBe("transcribing");
  });

  it("keeps a finished run done once every source has a transcript", () => {
    const finished = pipelineJobSnapshot({
      status: "ok",
      steps: [
        step("ingest_tracks", "ok"),
        step("transcribe_tracks", "ok"),
        step("align_tracks", "ok"),
        step("require_align_accept", "ok"),
        step("fill_gate_holes", "ok"),
        step("clean_audio", "ok"),
        step("compress_tracks", "ok"),
        step("balance_tracks", "ok"),
        step("analyze_fillers_pauses", "ok"),
        step("apply_sound_actions", "ok"),
      ],
    });
    const rows = readyRows({
      ...base,
      transcribed: true,
      job: finished,
    });
    expect(rows.every((r) => r.state === "done")).toBe(true);
  });

  it("reads done after a finished run when a source has no speech", () => {
    const finished = pipelineJobSnapshot({
      status: "ok",
      steps: [
        step("ingest_tracks", "ok"),
        step("transcribe_tracks", "ok"),
        step("align_tracks", "ok"),
        step("require_align_accept", "ok"),
        step("fill_gate_holes", "ok"),
        step("clean_audio", "ok"),
        step("compress_tracks", "ok"),
        step("balance_tracks", "ok"),
        step("analyze_fillers_pauses", "ok"),
        step("apply_sound_actions", "ok"),
      ],
    });
    const rows = readyRows({
      ...base,
      transcribed: false,
      jobCoversMedia: true,
      job: finished,
    });
    expect(rows.every((r) => r.state === "done")).toBe(true);
    expect(
      preparePhase({ sources: 3, ingestBusy: false, checking: false, rows })
        .phase,
    ).toBe("done");
  });

  describe("covered zero-word transcribe completion", () => {
    const summary = "2 processed, 0 reused, 0 words";
    const completion = (text: string | undefined, extra = {}) =>
      pipelineJobSnapshot({
        status: "ok",
        steps: [step("transcribe_tracks", "ok", { summary: text })],
        ...extra,
      });
    const rowFor = (
      job = completion(summary),
      overrides: Partial<ReadyInput> = {},
    ) =>
      at(
        readyRows({
          ...base,
          sourceCount: 2,
          fileCount: 2,
          transcribed: true,
          jobCoversMedia: true,
          job,
          ...overrides,
        }),
        1,
      );

    it.each([summary, summary + ", 1 timing flags"])(
      "explains a known zero-word result without changing readiness: %s",
      (text) => {
        expect(rowFor(completion(text))).toMatchObject({
          state: "done",
          detail: "No words found in this run",
        });
        expect(rowFor(completion(text)).action).toBeUndefined();
      },
    );

    it.each([
      "1 processed, 1 reused, 24 words",
      "2 processed, 0 reused, 10 words",
      "Checked 0 words",
      "2 processed, 0 reused, 0 words dropped",
      undefined,
    ])(
      "preserves the existing copy for nonzero or unrecognized results: %s",
      (text) => {
        expect(rowFor(completion(text))).toMatchObject({
          state: "done",
          detail: "2 speakers",
        });
      },
    );

    it("does not misread stale, skipped or unfinished jobs", () => {
      expect(
        rowFor(completion(summary), { jobCoversMedia: false }).detail,
      ).toBe("2 speakers");
      expect(
        rowFor(completion(summary), {
          jobCoversMedia: false,
          transcribed: false,
        }).state,
      ).toBe("queued");
      expect(
        rowFor(
          completion(summary, { steps: [], skip_steps: ["transcribe_tracks"] }),
        ).detail,
      ).toBe("Existing transcripts kept");
      expect(
        rowFor(completion(summary, { status: "running" })).detail,
      ).not.toContain("No words found");
      expect(
        rowFor(
          completion(summary, {
            status: "ok",
            steps: [step("transcribe_tracks", "error", { summary })],
          }),
        ).state,
      ).toBe("failed");
    });

    it("keeps reuse information when the run found zero words", () => {
      const reused = completion("0 processed, 2 reused, 0 words", {
        steps: [
          step("transcribe_tracks", "ok", {
            summary: "0 processed, 2 reused, 0 words",
            reuse: { reused: 2, recomputed: 0 },
          }),
        ],
      });
      expect(rowFor(reused)).toMatchObject({
        state: "done",
        detail: "No words found in this run · 0 new · 2 reused",
      });
    });

    it("keeps the word-timing model note and Get action", () => {
      expect(
        rowFor(completion(summary), { approximateTiming: ALIGNER_NEED }),
      ).toMatchObject({
        state: "needs-you",
        detail:
          "No words found in this run. Word timing is approximate, so cuts may clip word edges.",
        model: ALIGNER_NEED,
        modelGetAction: "get-word-timing",
      });
    });
  });

  it("does not read done when audio arrived after the finished run", () => {
    const finished = pipelineJobSnapshot({
      status: "ok",
      steps: [step("transcribe", "ok"), step("analyze", "ok")],
    });
    const rows = readyRows({
      ...base,
      transcribed: false,
      jobCoversMedia: false,
      job: finished,
      startError: "Network down",
    });
    expect(rows[1]).toMatchObject({
      state: "failed",
      action: { label: "Try again", run: "try-again" },
    });
    expect(rows.some((r) => r.state === "done" && r.id !== "add")).toBe(false);
  });

  it("shows a start that failed as a failed row with Try again", () => {
    const finished = pipelineJobSnapshot({
      status: "ok",
      steps: [step("transcribe", "ok"), step("analyze", "ok")],
    });
    const rows = readyRows({
      ...base,
      sourceCount: 1,
      job: finished,
      startError: "Network down",
    });
    expect(rows[1]).toMatchObject({
      state: "failed",
      action: { label: "Try again", run: "try-again" },
    });
    expect(rows.some((r) => r.state === "done" && r.id !== "add")).toBe(false);
    const phase = preparePhase({
      sources: 1,
      ingestBusy: false,
      checking: false,
      rows,
    });
    expect(phase.phase).toBe("failed");
  });

  it("says why a refused run stopped, with Try again", () => {
    const job = pipelineJobSnapshot({
      status: "error",
      error: "refusing to replace edited transcripts in an unattended run",
      error_code: "transcript_overwrite_refused",
      steps: [
        step("transcribe_tracks", "error", {
          error: "refusing to replace edited transcripts in an unattended run",
        }),
      ],
    });
    expect(readyRows({ ...base, job })[1]).toMatchObject({
      state: "failed",
      detail: "The audio changed on a track with hand fixes.",
      action: { label: "Try again", run: "try-again" },
    });
  });

  it("shows the import while files are being added", () => {
    expect(readyRows({ ...base, ingestBusy: true })[0]).toMatchObject({
      state: "running",
      detail: "Adding files",
    });
  });

  it("shows a settled project as done without a job", () => {
    const rows = readyRows({
      ...base,
      transcribed: true,
      pendingSuggestions: 14,
    });
    expect(rows.every((r) => r.state === "done")).toBe(true);
    expect(at(rows, 4).detail).toBe("14 suggestions");
    expect(at(rows, 1).detail).toBe("3 speakers");
  });

  it("says nothing needs lining up for one track", () => {
    const rows = readyRows({ ...base, sourceCount: 1, transcribed: true });
    expect(at(rows, 2).detail).toBe("One track, nothing to line up");
  });

  it("holds the Model need row on Transcribe and keeps the other rows going", () => {
    const rows = readyRows({
      ...base,
      model: WHISPER_NEED,
      job: pipelineJobSnapshot({
        status: "running",
        steps: [step("ingest_tracks", "ok"), step("clean_audio", "running")],
      }),
    });
    expect(at(rows, 1)).toMatchObject({
      state: "needs-you",
      detail: "Waiting for the transcription model",
      model: WHISPER_NEED,
    });
    expect(at(rows, 1).action).toBeUndefined();
    expect(at(rows, 3).state).toBe("running");
  });

  it("asks to keep hand fixes before transcribing again", () => {
    const row = at(
      readyRows({
        ...base,
        transcribed: true,
        keepFixes: { names: ["Maya", "Joss"] },
      }),
      1,
    );
    expect(row).toMatchObject({
      state: "needs-you",
      detail: "You fixed words on Maya, Joss",
      body: { kind: "keep-fixes" },
    });
  });

  it("shows the approximate note as done, with no Model row, when word timing is unsupported", () => {
    const row = at(
      readyRows({
        ...base,
        transcribed: true,
        approximateTiming: ALIGNER_NEED,
        wordTimingUnsupported: true,
      }),
      1,
    );
    expect(row).toMatchObject({
      id: "transcribe",
      state: "done",
      detail: expect.stringMatching(/approximate/),
    });
    expect(row.model).toBeUndefined();
    expect(row.modelGetAction).toBeUndefined();
  });

  it("flags approximate word timing with the Model need row", () => {
    const row = at(
      readyRows({
        ...base,
        transcribed: true,
        approximateTiming: ALIGNER_NEED,
      }),
      1,
    );
    expect(row).toMatchObject({
      state: "needs-you",
      model: ALIGNER_NEED,
    });
    expect(row.action).toBeUndefined();
  });

  it("fails a row with a plain detail and the raw cause behind Details", () => {
    const rows = readyRows({
      ...base,
      job: pipelineJobSnapshot({
        status: "error",
        steps: [
          step("ingest_tracks", "ok"),
          step("transcribe_tracks", "error", {
            error: "transcribe_tracks crashed at /var/tmp/a/b/c.wav",
          }),
        ],
      }),
    });
    expect(at(rows, 1).state).toBe("failed");
    expect(at(rows, 1).action).toEqual({
      label: "Try again",
      run: "try-again",
    });
    expect(at(rows, 1).details).toContain("transcribe_tracks");
    expect(at(rows, 1).detail).not.toContain("/var/tmp");
  });
});

describe("the running row's bar", () => {
  const job = (over = {}) =>
    pipelineJobSnapshot({
      status: "running",
      steps: [step("transcribe_tracks", "running")],
      step_progress: TRANSCRIBE_HALF,
      ...over,
    });

  it("draws a determinate bar with the count in words", () => {
    const row = at(readyRows({ ...base, sourceCount: 2, job: job() }), 1);
    expect(row).toMatchObject({
      id: "transcribe",
      state: "running",
      progress: 0.5,
      detail: "Listening to 2 tracks, 1 of 2 done",
    });
  });

  it("keeps the spinner and the plain words when the step reports nothing", () => {
    const row = at(
      readyRows({
        ...base,
        sourceCount: 2,
        job: job({ step_progress: undefined }),
      }),
      1,
    );
    expect(row.detail).toBe("Listening to 2 tracks");
    expect(row).not.toHaveProperty("progress");
  });

  it("adds a time left only when the server gave one", () => {
    const seconds = {
      ...TRANSCRIBE_HALF,
      unit: "seconds",
      current: 30,
      total: 120,
      fraction: 0.25,
      eta_sec: 92,
    };
    const row = at(
      readyRows({
        ...base,
        sourceCount: 2,
        job: job({ step_progress: seconds }),
      }),
      1,
    );
    expect(row.detail).toBe("Listening to 2 tracks, about 2 min left");
  });

  it("gives the running clean row no bar for another row's figure", () => {
    const rows = readyRows({
      ...base,
      job: job({
        steps: [
          step("transcribe_tracks", "ok"),
          step("clean_audio", "running"),
        ],
      }),
    });
    expect(rows.find((r) => r.id === "clean")).not.toHaveProperty("progress");
  });
});

describe("readySummary", () => {
  const rows = (states: string[]) =>
    states.map((state, idx) => ({
      id: at(["add", "transcribe", "align", "clean", "suggest"] as const, idx),
      state: state as "done",
      title: at(
        ["Add audio", "Transcribe", "Line up tracks", "Clean", "Find"],
        idx,
      ),
    }));

  it("counts what is done", () => {
    expect(
      readySummary(rows(["done", "done", "running", "queued", "queued"])),
    ).toBe("Getting ready: 2 of 5 done");
  });

  it("names a failure first, a need next, and says when all is done", () => {
    expect(
      readySummary(rows(["done", "failed", "queued", "queued", "queued"])),
    ).toBe("Getting ready: Transcribe failed");
    expect(
      readySummary(rows(["done", "needs-you", "queued", "queued", "queued"])),
    ).toBe("Getting ready: 1 of 5 done, Transcribe needs you");
    expect(
      readySummary(
        rows(["done", "needs-you", "needs-you", "queued", "queued"]),
      ),
    ).toBe("Getting ready: 1 of 5 done, 2 need you");
    expect(readySummary(rows(["done", "done", "done", "done", "done"]))).toBe(
      "Getting ready: all done",
    );
    expect(readySummary([])).toBe("");
  });
});

describe("busy slot", () => {
  it("shows a Run row and a waiting phase, not Not started, while the slot is taken", () => {
    const rows = readyRows({ ...base, waiting: true });
    expect(rows[1]).toMatchObject({
      state: "needs-you",
      action: { label: "Run", run: "try-again" },
    });
    expect(
      preparePhase({
        sources: 3,
        ingestBusy: false,
        checking: false,
        waiting: true,
        rows,
      }).phase,
    ).toBe("waiting");
    expect(isWorking("waiting")).toBe(false);
  });
});

describe("preparePhase", () => {
  const rows = (over: Partial<ReadyInput> = {}) =>
    readyRows({ ...base, ...over });

  it("walks from empty through the import to the work", () => {
    expect(
      preparePhase({
        sources: 0,
        ingestBusy: false,
        checking: false,
        rows: [],
      }),
    ).toEqual({ phase: "empty" });
    expect(
      preparePhase({
        sources: 2,
        ingestBusy: true,
        checking: false,
        rows: rows(),
      }),
    ).toEqual({ phase: "adding" });
    expect(
      preparePhase({
        sources: 2,
        ingestBusy: false,
        checking: true,
        rows: rows(),
      }),
    ).toEqual({ phase: "checking" });
    expect(
      preparePhase({
        sources: 2,
        ingestBusy: false,
        checking: false,
        rows: rows({ job: pipelineJobSnapshot({ status: "running" }) }),
      }),
    ).toEqual({ phase: "transcribing" });
  });

  it("is not-started, not transcribing, when nothing runs and the rows offer Prepare audio", () => {
    const idle = rows();
    expect(idle[1]).toMatchObject({
      state: "queued",
      action: { label: "Prepare audio" },
    });
    const { phase } = preparePhase({
      sources: 2,
      ingestBusy: false,
      checking: false,
      rows: idle,
    });
    expect(phase).toBe("not-started");
    expect(isWorking(phase)).toBe(false);
  });

  it("is needs-model, with the hand-off open, while the run waits for the model", () => {
    const model = WHISPER_NEED;
    const result = preparePhase({
      sources: 2,
      ingestBusy: false,
      checking: false,
      model,
      rows: rows({ model }),
    });
    expect(result.phase).toBe("needs-model");
    expect(
      handoffProps(result.phase, prepareHandoff({ pendingReviewCount: 0 }))
        .disabledReason,
    ).toBe(undefined);
    const row = at(readyRows({ ...base, model }), 1);
    expect(row).toMatchObject({
      state: "needs-you",
      detail: "Waiting for the transcription model",
      model,
    });
    expect(row.action).toBeUndefined();
  });

  it("is done when every row is", () => {
    expect(
      preparePhase({
        sources: 2,
        ingestBusy: false,
        checking: false,
        rows: rows({ transcribed: true }),
      }).phase,
    ).toBe("done");
  });

  it("distinguishes a refused aligner run from a requested re-time", () => {
    const blocked = readyRows({ ...base, model: ALIGNER_NEED })[1];
    const retime = readyRows({
      ...base,
      transcribed: true,
      approximateTiming: ALIGNER_NEED,
    })[1];
    expect(blocked).toMatchObject({ model: ALIGNER_NEED });
    expect(blocked).not.toHaveProperty("modelGetAction");
    expect(retime).toMatchObject({
      model: ALIGNER_NEED,
      modelGetAction: "get-word-timing",
    });
  });

  it("is done, not transcribing, while only word timing waits to be downloaded", () => {
    expect(
      preparePhase({
        sources: 2,
        ingestBusy: false,
        checking: false,
        rows: rows({
          transcribed: true,
          approximateTiming: ALIGNER_NEED,
        }),
      }).phase,
    ).toBe("done");
  });

  it("is failed with the step and its plain cause", () => {
    const failing = rows({
      job: pipelineJobSnapshot({
        status: "error",
        steps: [step("clean_audio", "error", { error: "Out of memory." })],
      }),
    });
    expect(
      preparePhase({
        sources: 2,
        ingestBusy: false,
        checking: false,
        rows: failing,
      }),
    ).toEqual({
      phase: "failed",
      failure: { step: "Cleaning", cause: "Out of memory." },
    });
  });
});

describe("prepareHandoff", () => {
  it("offers Review with the count once decisions wait", () => {
    expect(prepareHandoff({ pendingReviewCount: 14 })).toEqual({
      label: "Review 14 suggestions",
      target: "review",
    });
    expect(prepareHandoff({ pendingReviewCount: 1 }).label).toBe(
      "Review 1 suggestion",
    );
  });

  it("offers Edit when nothing waits", () => {
    expect(prepareHandoff({ pendingReviewCount: 0 })).toEqual({
      label: "Edit",
      target: "edit",
    });
  });
});

describe("handoffProps", () => {
  it("is offered but quiet, with its reason, while work runs", () => {
    for (const phase of ["adding", "checking", "transcribing"] as const) {
      expect(handoffProps(phase, { label: "Edit", target: "edit" })).toEqual({
        label: "Edit",
        stage: "edit",
        disabledReason: STILL_GETTING_READY,
      });
    }
  });

  it("has no reason once the work is over, failed or waiting for the person", () => {
    for (const phase of ["done", "failed", "needs-model", "empty"] as const) {
      expect(handoffProps(phase, { label: "Edit", target: "edit" })).toEqual({
        label: "Edit",
        stage: "edit",
      });
    }
  });

  it.each([
    [{ pendingReviewCount: 0 }, "edit"],
    [{ pendingReviewCount: 3 }, "review"],
    [{ pendingReviewCount: 3, newAudio: true }, "prepare"],
  ] as const)("shows the icon of the stage %j goes to", (input, stage) => {
    expect(handoffProps("done", prepareHandoff(input)).stage).toBe(stage);
  });
});

describe("cleanup settings", () => {
  it("defaults to Medium and Podcast", () => {
    expect(cleanupFromConfig(null)).toEqual({
      tight: "medium",
      loudness: "podcast",
    });
    expect(cleanupFromConfig({})).toEqual({
      tight: "medium",
      loudness: "podcast",
    });
  });

  it("reads tighten intensity and the master loudness", () => {
    expect(
      cleanupFromConfig({
        tighten: { intensity: "aggressive" },
        master: { integrated_lufs: -23 },
      }),
    ).toEqual({ tight: "tight", loudness: "broadcast" });
    expect(
      cleanupFromConfig({
        tighten: { intensity: "light" },
        master: { integrated_lufs: -14 },
      }),
    ).toEqual({ tight: "light", loudness: "streaming" });
  });

  it("shows the nearest loudness for a custom target", () => {
    expect(
      cleanupFromConfig({ master: { integrated_lufs: -18 } }).loudness,
    ).toBe("podcast");
    expect(
      cleanupFromConfig({ master: { integrated_lufs: -21 } }).loudness,
    ).toBe("broadcast");
  });

  it("writes Light, Medium, Tight as the existing intensities and the loudness in LUFS", () => {
    const config = { tighten: { intensity: "medium", max_pause_sec: 1.2 } };
    expect(
      applyCleanup(config, { tight: "tight", loudness: "streaming" }),
    ).toEqual({
      tighten: { intensity: "aggressive", max_pause_sec: 1.2 },
      master: { integrated_lufs: -14 },
    });
    expect(
      applyCleanup(config, { tight: "light", loudness: "broadcast" }),
    ).toMatchObject({
      tighten: { intensity: "light" },
      master: { integrated_lufs: -23 },
    });
    expect(config.tighten.intensity).toBe("medium");
  });
});

describe("vocabulary chips", () => {
  const saved = { terms: ["Quetzalcoatlus"], guest_names: ["Okonkwo"] };

  it("shows terms and guest names once each", () => {
    expect(
      vocabularyChips({ terms: ["a", "b"], guest_names: ["b", "c"] }),
    ).toEqual(["a", "b", "c"]);
  });

  it("keeps a guest name a guest name and files a new chip as a term", () => {
    expect(
      vocabularyFromChips(saved, ["Quetzalcoatlus", "Okonkwo", "Hyperion"]),
    ).toEqual({
      terms: ["Quetzalcoatlus", "Hyperion"],
      guest_names: ["Okonkwo"],
    });
  });

  it("drops a removed chip from its list", () => {
    expect(vocabularyFromChips(saved, ["Okonkwo"])).toEqual({
      terms: [],
      guest_names: ["Okonkwo"],
    });
  });
});

const PLAN_SETTINGS = {
  step_names: [
    "transcribe_tracks",
    "align_tracks",
    "require_align_accept",
    "extract_room_tone_beds",
    "fill_gate_holes",
    "clean_audio",
    "compress_tracks",
    "balance_tracks",
    "analyze_fillers_pauses",
    "apply_sound_actions",
  ],
  enabled_steps: [
    "transcribe_tracks",
    "align_tracks",
    "require_align_accept",
    "fill_gate_holes",
    "clean_audio",
    "compress_tracks",
    "balance_tracks",
    "analyze_fillers_pauses",
    "apply_sound_actions",
  ],
  config: { tighten: { enabled: true, apply_non_speech: true } },
};

describe("the plan for audio added after a run", () => {
  const plan = (extra: Partial<RerunPlan> = {}): RerunPlan => ({
    newNames: ["Priya"],
    newFileCount: extra.newNames?.length ?? 1,
    kept: 3,
    settings: PLAN_SETTINGS,
    skipped: new Set(),
    ...extra,
  });
  const rows = (p: RerunPlan | null) =>
    readyRows({ ...base, sourceCount: 4, fileCount: 4, plan: p });

  it("says that audio was replaced, and that its words stay when Transcribe is skipped", () => {
    const said = (names: string[], replaced: number) => {
      const skipped = new Set<ReadyRowId>(["transcribe"]);
      const [add, transcribe, align] = rows(
        plan({ newNames: names, replaced, kept: 4 - names.length, skipped }),
      );
      return [add?.detail, transcribe?.detail, align?.detail];
    };
    expect(said(["Priya"], 1)).toEqual([
      "Priya’s audio was replaced",
      "Skipped this time. Priya keeps the words from the audio before.",
      "All 4 tracks",
    ]);
    expect(said(["Priya", "Joss"], 1).slice(0, 2)).toEqual([
      "Priya and Joss have new audio",
      "Skipped this time. Priya and Joss will have no transcript of the new audio.",
    ]);
    expect(said(["A", "B", "C"], 3).slice(0, 2)).toEqual([
      "3 tracks have new audio",
      "Skipped this time. 3 tracks keep the words from the audio before.",
    ]);
    const three = rows(
      plan({ newNames: ["A", "B", "C"], replaced: 3, kept: 1 }),
    );
    expect(three[1]?.detail).toBe("3 tracks only · 1 kept");
  });

  it("says what each row does and keeps", () => {
    expect(
      rows(plan()).map((r) => [r.id, r.state, r.detail, r.action?.label]),
    ).toEqual([
      ["add", "done", "Priya added, 1 file", undefined],
      ["transcribe", "queued", "Priya only · 3 kept", "Skip"],
      ["align", "queued", "All 4 tracks, Priya joins", "Skip"],
      ["clean", "queued", "All 4 tracks", "Skip"],
      ["suggest", "queued", "Whole episode", "Skip"],
    ]);
  });

  it("names two new people, and counts more", () => {
    const two = rows(plan({ newNames: ["Priya", "Joss"], kept: 2 }));
    expect(at(two, 1).detail).toBe("Priya and Joss only · 2 kept");
    expect(at(two, 2).detail).toBe("All 4 tracks, Priya and Joss join");
    const many = rows(plan({ newNames: ["A", "B", "C"], kept: 1 }));
    expect(at(many, 1).detail).toBe("3 new tracks only · 1 kept");
    expect(planNote(plan({ newNames: ["A", "B", "C"], kept: 1 }))).toBe(
      "3 tracks have new audio. The other track keeps its transcript.",
    );
  });

  describe("when earlier tracks re-transcribe in a new language", () => {
    const restale = (count: number) => ({ count, language: "Spanish" });

    it("does not call them kept", () => {
      const p = plan({ kept: 0, restale: restale(3) });
      expect(at(rows(p), 1).detail).toBe(
        "Priya and 3 earlier tracks · re-transcribing in Spanish",
      );
      expect(at(rows(p), 2).detail).toBe("All 4 tracks, Priya joins");
      expect(planNote(p)).toBe(
        "Priya’s audio is new. The other 3 tracks will be re-transcribed in Spanish.",
      );
    });

    it("uses the singular and names two new people", () => {
      const one = plan({
        newNames: ["Priya", "Joss"],
        kept: 0,
        restale: restale(1),
      });
      expect(at(rows(one), 1).detail).toBe(
        "Priya, Joss and 1 earlier track · re-transcribing in Spanish",
      );
      expect(planNote(plan({ kept: 0, restale: restale(1) }))).toBe(
        "Priya’s audio is new. The other track will be re-transcribed in Spanish.",
      );
    });

    it("keeps the rest as kept", () => {
      const p = plan({ kept: 1, restale: restale(2) });
      expect(at(rows(p), 1).detail).toBe(
        "Priya and 2 earlier tracks · re-transcribing in Spanish · 1 kept",
      );
      expect(planNote(p)).toBe(
        "Priya’s audio is new. 2 of the other 3 tracks will be re-transcribed in Spanish; the rest keep their transcripts.",
      );
    });

    it("says where hand fixes stay", () => {
      expect(
        at(rows(plan({ kept: 1, handFixes: { language: "English" } })), 1)
          .detail,
      ).toBe("Priya only · 1 kept · Hand fixes kept in English");
      expect(
        at(
          rows(
            plan({
              kept: 1,
              restale: restale(1),
              handFixes: { language: "English" },
            }),
          ),
          1,
        ).detail,
      ).toBe(
        "Priya and 1 earlier track · re-transcribing in Spanish · 1 kept · Hand fixes kept in English",
      );
    });
  });

  describe("languagePlanOf", () => {
    const t = (id: string) => ({ track_id: id, name: id, recorded: "en" });
    const sources = new Set(["a", "b", "c", "d"]);
    const fresh = new Set(["d"]);

    it("has nothing to say without a stale track", () => {
      expect(languagePlanOf(null, sources, fresh)).toBeNull();
      expect(
        languagePlanOf(
          { language: "es", stale: [], edited: [] },
          sources,
          fresh,
        ),
      ).toBeNull();
    });

    it("splits re-transcribed from hand-fixed tracks and skips new or unknown ones", () => {
      expect(
        languagePlanOf(
          {
            language: "es",
            stale: [t("a"), t("b"), t("d"), t("gone")],
            edited: [t("b")],
          },
          sources,
          fresh,
        ),
      ).toEqual({ restale: 1, language: "Spanish", handFixes: "English" });
    });
  });

  it("explains the plan in one line", () => {
    expect(planNote(plan())).toBe(
      "Priya’s audio is new. The other 3 tracks keep their transcripts.",
    );
    expect(planNote(plan({ newNames: ["Priya", "Joss"], kept: 2 }))).toBe(
      "Priya and Joss have new audio. The other 2 tracks keep their transcripts.",
    );
  });

  it("reads a skipped row as skipped this time, with Include", () => {
    const skipped = rows(plan({ skipped: new Set(["align"]) }));
    expect(skipped[2]).toMatchObject({
      id: "align",
      state: "queued",
      detail: "Skipped this time. Priya is not lined up with the others.",
      action: { label: "Include", run: "include" },
    });
    expect(at(skipped, 1).action?.run).toBe("skip");
  });

  it("says kept only for Transcribe, the one step that skips finished tracks (#2890 for the rest)", () => {
    const text = rows(plan({ soundScanTime: "about 1 min" })).map(
      (r) => r.detail,
    );
    expect(text.filter((d) => /kept|reused/.test(d ?? ""))).toEqual([
      "Priya only · 3 kept",
    ]);
    expect(planNote(plan())).not.toMatch(/reused/);
  });

  it("names what skipping Transcribe leaves behind, one line under the row", () => {
    const skipped = rows(plan({ skipped: new Set(["transcribe"]) }));
    expect(skipped[1]).toMatchObject({
      state: "queued",
      detail:
        "Skipped this time. Priya will have no transcript or suggestions.",
      action: { label: "Include", run: "include" },
    });
    const two = rows(
      plan({
        newNames: ["Priya", "Joss"],
        kept: 2,
        skipped: new Set(["transcribe"]),
      }),
    );
    expect(at(two, 1).detail).toBe(
      "Skipped this time. Priya and Joss will have no transcript or suggestions.",
    );
  });

  describe("Find suggestions with sound actions", () => {
    const time = "about 1 min 10 s";
    const analysisOff = {
      ...PLAN_SETTINGS,
      config: { tighten: { enabled: false, apply_non_speech: true } },
    };
    const suggest = (p: RerunPlan) => rows(p).find((r) => r.id === "suggest");

    it("never adds a sixth row", () => {
      for (const p of [plan(), plan({ soundScanTime: time })]) {
        expect(rows(p).map((r) => r.id)).toEqual([
          "add",
          "transcribe",
          "align",
          "clean",
          "suggest",
        ]);
      }
    });

    it("keeps the plain copy while sound actions are off", () => {
      expect(suggest(plan())).toMatchObject({
        detail: "Whole episode",
        action: { label: "Skip", run: "skip" },
      });
    });

    it("adds the cost to the whole-episode detail while they are on", () => {
      expect(suggest(plan({ soundScanTime: time }))).toMatchObject({
        title: "Find suggestions",
        detail: "Whole episode · sound actions take about 1 min 10 s",
        action: { label: "Skip", run: "skip" },
      });
    });

    it("says what runs when only sound actions are on", () => {
      expect(
        suggest(plan({ settings: analysisOff, soundScanTime: time })),
      ).toMatchObject({
        detail: "Apply sound actions · Whole episode · about 1 min 10 s",
        action: { label: "Skip", run: "skip" },
      });
    });

    it("is off in Advanced when neither runs", () => {
      const row = suggest(plan({ settings: analysisOff }));
      expect(row?.detail).toBe("Off in Advanced");
      expect(row?.action).toBeUndefined();
    });

    it("names both when both are skipped", () => {
      expect(
        suggest(plan({ soundScanTime: time, skipped: new Set(["suggest"]) }))
          ?.detail,
      ).toBe(
        "Skipped this time. Filler and pause analysis and sound actions are skipped.",
      );
    });

    it("keeps the existing skipped copy while sound actions are off", () => {
      expect(suggest(plan({ skipped: new Set(["suggest"]) }))?.detail).toBe(
        "Skipped this time. Filler and pause analysis is skipped.",
      );
    });

    it("names only sound actions when analysis is off and it is skipped", () => {
      expect(
        suggest(
          plan({
            settings: analysisOff,
            soundScanTime: time,
            skipped: new Set(["suggest"]),
          }),
        )?.detail,
      ).toBe("Skipped this time. Apply sound actions will not run.");
    });
  });

  it("is the usual rows without a plan", () => {
    expect(first(rows(null)).detail).toBe("4 files");
  });

  it("holds the phase, the hand-off and the summary on new audio", () => {
    expect(
      preparePhase({
        sources: 4,
        ingestBusy: false,
        checking: false,
        rows: rows(plan()),
        plan: true,
      }).phase,
    ).toBe("new-audio");
    expect(prepareHandoff({ pendingReviewCount: 14, newAudio: true })).toEqual({
      label: PROCESS_NEW_AUDIO,
      target: "process",
    });
    expect(prepareHandoff({ pendingReviewCount: 14 }).label).toBe(
      "Review 14 suggestions",
    );
    expect(readySummary(rows(plan()), true)).toBe(
      "Getting ready: new audio waiting",
    );
    expect(
      handoffProps("new-audio", {
        label: PROCESS_NEW_AUDIO,
        target: "process",
      }),
    ).toEqual({
      label: "Process new audio",
      stage: "prepare",
    });
  });

  it("marks the new track and the session as new until it is processed", () => {
    const tracks = [
      sampleTrack({ id: "a", speaker: "Maya", duration_sec: 860 }),
      sampleTrack({ id: "p", speaker: "Priya", duration_sec: 851 }),
    ];
    const session = first(
      prepareSessions({
        ...sessionBase,
        tracks,
        transcribed: new Set(["a"]),
        newTrackIds: new Set(["p"]),
      }),
    );
    expect(session.status).toBe("new");
    expect(session.sources.map((s) => s.state)).toEqual(["ready", "new"]);
  });

  it("keeps Needs a name ahead of New", () => {
    const session = first(
      prepareSessions({
        ...sessionBase,
        tracks: [
          sampleTrack({ id: "a", speaker: "Maya" }),
          sampleTrack({ id: "p", speaker: null }),
        ],
        newTrackIds: new Set(["p"]),
      }),
    );
    expect(at(session.sources, 1).state).toBe("needs-name");
  });
});

describe("what a one-run Skip may leave out", () => {
  const all = [
    "ingest_tracks",
    "transcribe_tracks",
    "align_tracks",
    "require_align_accept",
    "merge_transcript",
    "render_dialogue_stems",
    "reconcile_transcript",
    "precorrect_transcript",
    "analyze_fillers_pauses",
    "apply_sound_actions",
    "fill_gate_holes",
    "clean_audio",
    "compress_tracks",
    "balance_tracks",
    "assemble_timeline",
  ];

  it("never omits the steps that build the transcript and the stems", () => {
    const skipped = oneRunSkipSteps(
      { step_names: all, enabled_steps: all },
      new Set(["transcribe", "align", "clean", "suggest"]),
    );
    for (const kept of [
      "merge_transcript",
      "reconcile_transcript",
      "precorrect_transcript",
      "render_dialogue_stems",
      "assemble_timeline",
      "ingest_tracks",
    ]) {
      expect(skipped).not.toContain(kept);
    }
    expect(skipped).toEqual(
      expect.arrayContaining([
        "align_tracks",
        "clean_audio",
        "transcribe_tracks",
      ]),
    );
  });

  it("says plainly what Clean and Suggestions leave undone", () => {
    const text = (id: "clean" | "suggest") =>
      readyRows({
        ...base,
        sourceCount: 4,
        plan: {
          newNames: ["Priya"],
          newFileCount: 1,
          settings: PLAN_SETTINGS,
          kept: 3,
          skipped: new Set([id]),
          soundScanTime: "about 1 min",
        },
      }).find((r) => r.id === id)?.detail;
    expect(text("clean")).toBe(
      "Skipped this time. Priya is not cleaned or levelled.",
    );
    expect(text("suggest")).toBe(
      "Skipped this time. Filler and pause analysis and sound actions are skipped.",
    );
  });

  it("counts only the new files on the Add audio row", () => {
    const add = first(
      readyRows({
        ...base,
        sourceCount: 5,
        plan: {
          newNames: ["Priya", "Joss"],
          newFileCount: 2,
          kept: 3,
          settings: PLAN_SETTINGS,
          skipped: new Set(),
        },
      }),
    );
    expect(add.detail).toBe("Priya and Joss added, 2 files");
  });
});

describe("skipping for one run", () => {
  const cfg = {
    step_names: [
      "ingest_tracks",
      "transcribe_tracks",
      "align_tracks",
      "clean_audio",
      "analyze_fillers_pauses",
      "apply_sound_actions",
    ],
    enabled_steps: [
      "ingest_tracks",
      "transcribe_tracks",
      "align_tracks",
      "clean_audio",
      "analyze_fillers_pauses",
    ],
  };

  it("passes only what the saved switches leave off when nothing is skipped", () => {
    expect(oneRunSkipSteps(cfg, new Set())).toEqual(["apply_sound_actions"]);
  });

  it("adds the steps of a skipped row to the saved ones", () => {
    expect(oneRunSkipSteps(cfg, new Set(["align"]))).toEqual([
      "align_tracks",
      "apply_sound_actions",
    ]);
  });

  it("skips the room tone bed with Clean and keeps it with Line up tracks", () => {
    const withBed = {
      step_names: [...cfg.step_names, "extract_room_tone_beds"],
      enabled_steps: [...cfg.enabled_steps, "extract_room_tone_beds"],
    };
    expect(oneRunSkipSteps(withBed, new Set(["clean"]))).toEqual([
      "clean_audio",
      "apply_sound_actions",
      "extract_room_tone_beds",
    ]);
    expect(oneRunSkipSteps(withBed, new Set(["align"]))).toEqual([
      "align_tracks",
      "apply_sound_actions",
    ]);
  });

  it("skips the analysis and the sound scan together when Find suggestions is skipped", () => {
    const on = {
      ...cfg,
      enabled_steps: [...cfg.enabled_steps, "apply_sound_actions"],
    };
    expect(oneRunSkipSteps(on, new Set(["suggest"]))).toEqual([
      "analyze_fillers_pauses",
      "apply_sound_actions",
    ]);
  });
});

describe("what a run reused", () => {
  const reused = (name: string, reused: number, recomputed: number) =>
    step(name, "ok", { reuse: { reused, recomputed } });

  it("says 1 new · 3 reused on the rows that report it", () => {
    const job = pipelineJobSnapshot({
      status: "ok",
      steps: [
        reused("transcribe_tracks", 3, 1),
        reused("clean_audio", 3, 1),
        step("align_tracks", "ok", { summary: "No moves needed" }),
        step("analyze_fillers_pauses", "ok"),
      ] as never,
    });
    const done = readyRows({
      ...base,
      sourceCount: 4,
      fileCount: 4,
      transcribed: true,
      job,
    });
    expect(done.map((r) => r.detail)).toEqual([
      "4 files",
      "1 new · 3 reused",
      "Partly done: lined up tracks",
      "Partly done: cleaned · 1 new · 3 reused",
      "Find suggestions · None to decide yet",
    ]);
    expect(done.map((r) => r.details)).toEqual([
      undefined,
      undefined,
      "Line up tracks · No moves needed",
      "Clean · 1 new · 3 reused",
      undefined,
    ]);
  });

  it("does not claim reuse the engine did not report", () => {
    const job = pipelineJobSnapshot({
      status: "ok",
      steps: [
        step("transcribe_tracks", "ok"),
        reused("clean_audio", 0, 4),
      ] as never,
    });
    const done = readyRows({ ...base, sourceCount: 4, transcribed: true, job });
    expect(at(done, 1).detail).toBe("4 speakers");
    expect(done[3]).toMatchObject({
      detail: "Partly done: cleaned",
      details: "Clean",
    });
    expect(reuseNote(job)).toBeUndefined();
  });

  it("sums one line for the run, only over the steps that report", () => {
    const job = pipelineJobSnapshot({
      status: "ok",
      elapsed_sec: 72,
      steps: [
        reused("transcribe_tracks", 3, 1),
        reused("align_tracks", 0, 0),
        reused("clean_audio", 3, 1),
        reused("fill_gate_holes", 3, 2),
        step("analyze_fillers_pauses", "ok"),
      ] as never,
    });
    expect(reuseNote(job)).toBe(
      "Done in 1 min 12 s. Reused 9 of 13 reported results.",
    );
  });

  it("names transcripts when no other steps report reuse counts", () => {
    expect(
      reuseNote(
        pipelineJobSnapshot({
          status: "ok",
          elapsed_sec: 45,
          steps: [
            reused("transcribe_tracks", 1, 1),
            step("clean_audio", "ok"),
          ] as never,
        }),
      ),
    ).toBe("Done in 45 s. Reused 1 of 2 transcripts.");
  });

  it("says nothing before the run is done or without a job", () => {
    expect(reuseNote(null)).toBeUndefined();
    expect(
      reuseNote(
        pipelineJobSnapshot({
          status: "running",
          steps: [reused("transcribe_tracks", 3, 1)] as never,
        }),
      ),
    ).toBeUndefined();
  });

  it("spells short and long runs", () => {
    const at = (sec: number) =>
      reuseNote(
        pipelineJobSnapshot({
          status: "ok",
          elapsed_sec: sec,
          steps: [reused("transcribe_tracks", 1, 1)] as never,
        }),
      );
    expect(at(45)).toContain("Done in 45 s.");
    expect(at(120)).toContain("Done in 2 min.");
    expect(at(3720)).toContain("Done in 1 h 2 min.");
  });
});

describe("successful selected work", () => {
  const selected = (
    steps = [
      step("ingest_tracks", "ok"),
      step("clean_audio", "ok", { summary: "highpass on 3 dialogue tracks" }),
    ],
    extra = {},
  ) => pipelineJobSnapshot({ status: "ok", steps, ...extra });
  const rowsFor = (job = selected(), overrides: Partial<ReadyInput> = {}) =>
    readyRows({
      ...base,
      jobCoversMedia: true,
      approximateTiming: ALIGNER_NEED,
      job,
      ...overrides,
    });
  const phaseFor = (rows: ReturnType<typeof readyRows>, extra = {}) =>
    preparePhase({
      sources: 3,
      ingestBusy: false,
      checking: false,
      rows,
      ...extra,
    });

  it("finishes the selected ingest and clean without inventing transcription or alignment", () => {
    const rows = rowsFor();
    expect(rows[1]).toMatchObject({
      state: "queued",
      detail: "Not run this time",
      runDisposition: "omitted",
    });
    expect(at(rows, 1).action).toBeUndefined();
    expect(rows[2]).toMatchObject({
      state: "queued",
      detail: "Not run this time",
      runDisposition: "omitted",
    });
    expect(rows[3]).toMatchObject({
      state: "done",
      detail: "Partly done: cleaned",
      details: "Clean · highpass on 3 dialogue tracks",
    });
    expect(rows[4]).toMatchObject({
      state: "queued",
      detail: "Not run this time",
      runDisposition: "omitted",
    });
    expect(
      rows.some(
        (row) =>
          row.detail?.includes("Transcribed") ||
          row.detail?.includes("Lined up"),
      ),
    ).toBe(false);
    expect(phaseFor(rows).phase).toBe("done");
    expect(readySummary(rows)).toBe("Getting ready: selected work finished");
  });

  it("names only explicit required unperformed skips in partial Details", () => {
    const rows = rowsFor(
      selected(
        [
          step("require_align_accept", "ok", { summary: "locked" }),
          step("fill_gate_holes", "ok", { summary: "filled gaps" }),
          step("clean_audio", "ok", { summary: "cleaned audio" }),
        ],
        {
          skip_steps: [
            "align_tracks",
            "compress_tracks",
            "balance_tracks",
            "extract_room_tone_beds",
            "clean_audio",
            "unrecognized_step",
          ],
        },
      ),
    );
    expect(rows[2]).toMatchObject({
      state: "done",
      detail: "Partly done: checked the lineup",
      details: "Check alignment · locked · Skipped this run: Line up tracks",
      runDisposition: "partial",
    });
    expect(rows[3]).toMatchObject({
      state: "done",
      detail: "Partly done: filled gaps, cleaned",
      details:
        "Fill gate holes · filled gaps · Clean · cleaned audio · Skipped this run: Compress, Balance",
      runDisposition: "partial",
    });
  });

  it("does not claim skips when required timings are simply missing", () => {
    const rows = rowsFor(
      selected([step("clean_audio", "ok", { summary: "cleaned audio" })], {
        skip_steps: [
          "extract_room_tone_beds",
          "unrecognized_step",
          "clean_audio",
        ],
      }),
    );
    expect(rows[3]).toMatchObject({
      state: "done",
      detail: "Partly done: cleaned",
      details: "Clean · cleaned audio",
      runDisposition: "partial",
    });
  });

  it("does not let a successful whole job certify a row whose own work is absent", () => {
    expect(rowOutcome(selected(), "transcribe")?.state).toBe("queued");
    expect(rowOutcome(selected(), "align")?.state).toBe("queued");
  });

  it("reports skipped transcription and alignment despite successful shared steps", () => {
    const job = selected(
      [
        step("merge_transcript", "ok"),
        step("reconcile_transcript", "ok"),
        step("render_dialogue_stems", "ok"),
      ],
      {
        skip_steps: [
          "transcribe_tracks",
          "align_tracks",
          "require_align_accept",
        ],
      },
    );
    const rows = rowsFor(job);
    expect(rows[1]).toMatchObject({
      state: "queued",
      detail: "Skipped this run",
      runDisposition: "omitted",
    });
    expect(at(rows, 1).action).toBeUndefined();
    expect(rows[2]).toMatchObject({
      state: "queued",
      detail: "Skipped this run",
      runDisposition: "omitted",
    });
  });

  it("does not treat assembly as cleaning", () => {
    const rows = rowsFor(
      selected(
        [step("assemble_timeline", "ok", { summary: "stems assembled" })],
        {
          skip_steps: [
            "extract_room_tone_beds",
            "fill_gate_holes",
            "clean_audio",
            "compress_tracks",
            "balance_tracks",
          ],
        },
      ),
    );
    expect(rows[3]).toMatchObject({
      state: "queued",
      detail: "Skipped this run",
      runDisposition: "omitted",
    });
    expect(at(rows, 3).detail).not.toMatch(
      /Noise|volume|balance|stems assembled/,
    );
  });

  it.each([
    [
      "require_align_accept",
      "align",
      "Partly done: checked the lineup",
      "Check alignment · checked existing alignment",
    ],
    [
      "balance_tracks",
      "clean",
      "Partly done: levelled",
      "Balance · checked existing alignment",
    ],
  ] as const)(
    "names only the actual %s operation",
    (name, row, detail, raw) => {
      const result = rowsFor(
        selected([step(name, "ok", { summary: "checked existing alignment" })]),
      ).find((candidate) => candidate.id === row);
      expect(result).toMatchObject({ state: "done", detail, details: raw });
    },
  );

  it("keeps actual sound action success when suggestion analysis did not run", () => {
    const rows = rowsFor(
      selected(
        [step("apply_sound_actions", "ok", { summary: "3 sounds lowered" })],
        { skip_steps: ["analyze_fillers_pauses"] },
      ),
    );
    expect(rows[4]).toMatchObject({
      state: "done",
      detail: "Apply sound actions · 3 sounds lowered",
    });
  });

  it.each([
    [true, "Apply sound actions · No sounds matched the selected actions"],
    [false, "4 suggestions · No sounds matched the selected actions"],
  ])(
    "explains an empty sound action result (sound only: %s)",
    (soundOnly, detail) => {
      const sound = step("apply_sound_actions", "ok", {
        summary: "no non-speech sounds to act on",
      });
      const rows = rowsFor(
        selected(
          soundOnly
            ? [sound]
            : [
                step("analyze_fillers_pauses", "ok", {
                  summary: "4 suggestions",
                }),
                sound,
              ],
          { skip_steps: soundOnly ? ["analyze_fillers_pauses"] : [] },
        ),
      );
      expect(rows[4]).toMatchObject({ state: "done", detail });
    },
  );

  it.each([
    [
      "apply_sound_actions",
      "no non-speech sounds to act on today",
      "Apply sound actions · no non-speech sounds to act on today",
    ],
    [
      "analyze_fillers_pauses",
      "no non-speech sounds to act on",
      "Find suggestions · no non-speech sounds to act on",
    ],
  ])(
    "does not rewrite another result or operation (%s)",
    (name, summary, detail) => {
      const rows = rowsFor(selected([step(name, "ok", { summary })]));
      expect(rows[4]).toMatchObject({ state: "done", detail });
    },
  );

  it("keeps actual sound action failure when suggestion analysis was omitted", () => {
    const rows = rowsFor(
      selected(
        [
          step("apply_sound_actions", "error", {
            error: "Sound action failed.",
          }),
        ],
        { status: "error", skip_steps: ["analyze_fillers_pauses"] },
      ),
    );
    expect(rows[4]).toMatchObject({
      state: "failed",
      action: { run: "try-again" },
    });
    expect(phaseFor(rows).phase).toBe("failed");
  });

  it("preserves failures in shared prerequisites ahead of terminal omission", () => {
    const rows = rowsFor(
      selected([
        step("reconcile_transcript", "error", {
          error: "Could not reconcile.",
        }),
      ]),
    );
    expect(rows[2]).toMatchObject({
      state: "failed",
      action: { run: "try-again" },
    });
    expect(phaseFor(rows).phase).toBe("failed");
  });

  it("trusts reported successful work over contradictory skip metadata", () => {
    const rows = rowsFor(
      selected([step("transcribe_tracks", "ok")], {
        skip_steps: ["transcribe_tracks"],
      }),
      { approximateTiming: null },
    );
    expect(rows[1]).toMatchObject({ state: "done", detail: "3 speakers" });
  });

  it("recognizes real transcription even when it produced no utterance", () => {
    const rows = rowsFor(selected([step("transcribe_tracks", "ok")]), {
      transcribed: false,
      approximateTiming: null,
    });
    expect(rows[1]).toMatchObject({ state: "done", detail: "3 speakers" });
    expect(phaseFor(rows).phase).toBe("done");
  });

  it("preserves current prior transcripts without claiming they were transcribed again", () => {
    const rows = rowsFor(selected(), {
      transcribed: true,
      approximateTiming: null,
    });
    expect(rows[1]).toMatchObject({
      state: "done",
      detail: "Existing transcripts kept",
    });
    expect(phaseFor(rows).phase).toBe("done");
  });

  it("preserves word timing guidance for current prior transcripts", () => {
    const rows = rowsFor(selected(), { transcribed: true });
    expect(rows[1]).toMatchObject({
      state: "needs-you",
      detail:
        "Existing transcripts kept. Word timing is approximate, so cuts may clip word edges.",
      model: ALIGNER_NEED,
    });
  });

  it("does not mark a live shared-only run terminal", () => {
    const rows = rowsFor(
      selected(
        [
          step("ingest_tracks", "ok"),
          step("merge_transcript", "ok"),
          step("assemble_timeline", "ok"),
        ],
        {
          status: "running",
          skip_steps: [
            "transcribe_tracks",
            "align_tracks",
            "require_align_accept",
            "fill_gate_holes",
            "clean_audio",
            "compress_tracks",
            "balance_tracks",
            "analyze_fillers_pauses",
            "apply_sound_actions",
          ],
        },
      ),
    );
    expect(rows.some((row) => "runDisposition" in row)).toBe(false);
    expect(phaseFor(rows).phase).toBe("transcribing");
  });

  it.each(["error", "cancelled"])(
    "keeps %s jobs outside successful selected completion",
    (status) => {
      const rows = rowsFor(selected([step("ingest_tracks", "ok")], { status }));
      expect(rows.some((row) => "runDisposition" in row)).toBe(false);
      expect(phaseFor(rows).phase).toBe("failed");
    },
  );

  it("keeps stale successful selected work from certifying changed audio", () => {
    const rows = rowsFor(selected(), { jobCoversMedia: false });
    expect(rows[1]).toMatchObject({
      state: "queued",
      action: { label: "Prepare audio" },
    });
    expect(rows.some((row) => "runDisposition" in row)).toBe(false);
    expect(phaseFor(rows).phase).toBe("not-started");
  });

  it.each([
    [
      {
        model: WHISPER_NEED,
      },
      "needs-model",
    ],
    [{ waiting: true }, "waiting"],
    [{ startError: "Network down" }, "failed"],
    [{ keepFixes: { names: ["Maya"] } }, "keep-fixes"],
  ] as const)("preserves pending request priority %s", (override, expected) => {
    const rows = rowsFor(selected(), override);
    expect(phaseFor(rows, override).phase).toBe(expected);
    expect(rows[1]).not.toMatchObject({ runDisposition: "omitted" });
  });

  it("keeps excluded own work neutral while shared work progresses", () => {
    const rows = rowsFor(
      selected(
        [
          step("ingest_tracks", "ok"),
          step("merge_transcript", "ok"),
          step("reconcile_transcript", "ok"),
          step("assemble_timeline", "running"),
        ],
        {
          status: "running",
          skip_steps: [
            "transcribe_tracks",
            "align_tracks",
            "require_align_accept",
            "fill_gate_holes",
            "clean_audio",
            "compress_tracks",
            "balance_tracks",
            "analyze_fillers_pauses",
            "apply_sound_actions",
          ],
        },
      ),
    );
    expect(rows[1]).toMatchObject({
      state: "queued",
      detail: "Skipped this run",
    });
    expect(at(rows, 1).action).toBeUndefined();
    expect(rows[2]).toMatchObject({
      state: "queued",
      detail: "Skipped this run",
    });
    expect(at(rows, 3).state).toBe("running");
    expect(rows.some((row) => "runDisposition" in row)).toBe(false);
    expect(phaseFor(rows).phase).toBe("transcribing");
  });

  it("keeps actual live work and shared failures ahead of skip metadata", () => {
    const skipped = [
      "transcribe_tracks",
      "align_tracks",
      "require_align_accept",
    ];
    const active = rowsFor(
      selected(
        [step("transcribe_tracks", "ok"), step("clean_audio", "running")],
        { status: "running", skip_steps: skipped },
      ),
      { approximateTiming: null },
    );
    expect(active[1]).toMatchObject({ state: "done", detail: "3 speakers" });
    const shared = rowsFor(
      selected([step("reconcile_transcript", "running")], {
        status: "running",
        skip_steps: skipped,
      }),
    );
    expect(at(shared, 2).state).toBe("running");
    const failed = rowsFor(
      selected(
        [
          step("reconcile_transcript", "error", {
            error: "Could not reconcile.",
          }),
        ],
        { status: "running", skip_steps: skipped },
      ),
    );
    expect(at(failed, 2).state).toBe("failed");
    expect(phaseFor(failed).phase).toBe("failed");
  });

  it("distinguishes selected completion when every group did only its selected subset", () => {
    const rows = rowsFor(
      selected([
        step("transcribe_tracks", "ok"),
        step("align_tracks", "ok"),
        step("clean_audio", "ok"),
        step("analyze_fillers_pauses", "ok"),
      ]),
      { approximateTiming: null },
    );
    expect(rows.every((row) => row.state === "done")).toBe(true);
    expect(rows[2]).toMatchObject({
      detail: "Partly done: lined up tracks",
      details: "Line up tracks",
      runDisposition: "partial",
    });
    expect(rows[3]).toMatchObject({
      detail: "Partly done: cleaned",
      details: "Clean",
      runDisposition: "partial",
    });
    expect(readySummary(rows)).toBe("Getting ready: selected work finished");
    expect(phaseFor(rows).phase).toBe("done");
  });

  it("keeps the engine's bed summary out of the Clean detail", () => {
    const rows = rowsFor(
      selected([
        step("extract_room_tone_beds", "ok", {
          summary: "2 beds extracted (a 3.1 s, b 2.0 s); 0 kept; 0 absent",
        }),
        step("fill_gate_holes", "ok", { summary: "4 holes filled" }),
        step("clean_audio", "ok"),
        step("compress_tracks", "ok"),
        step("balance_tracks", "ok"),
        step("assemble_timeline", "ok"),
      ]),
      { approximateTiming: null },
    );
    expect(at(rows, 3).detail).toBe("Cleaned and levelled all 3 tracks");
    expect(at(rows, 3).details).toBe("4 holes filled");
  });

  it("does not count a no-op bed as Clean work", () => {
    const rows = rowsFor(
      selected([
        step("extract_room_tone_beds", "ok", {
          summary: "skipped (room_tone.extract_bed=false)",
        }),
        step("fill_gate_holes", "ok", { summary: "0 holes" }),
        step("clean_audio", "ok"),
        step("compress_tracks", "ok"),
        step("balance_tracks", "ok"),
        step("assemble_timeline", "ok"),
      ]),
      { approximateTiming: null },
    );
    expect(at(rows, 3).runDisposition).not.toBe("partial");
    expect(at(rows, 3).detail).not.toContain("skipped (");
  });

  it("reads a full Clean run as complete when the optional bed did not run", () => {
    const rows = rowsFor(
      selected([
        step("fill_gate_holes", "ok"),
        step("clean_audio", "ok"),
        step("compress_tracks", "ok"),
        step("balance_tracks", "ok"),
        step("assemble_timeline", "ok"),
      ]),
      { approximateTiming: null },
    );
    expect(at(rows, 3).runDisposition).not.toBe("partial");
  });

  it.each(["error", "cancelled"])(
    "does not infer skipped work from later steps after a selected run is %s",
    (status) => {
      const rows = rowsFor(
        selected(
          [
            step("ingest_tracks", "ok"),
            step("merge_transcript", "ok"),
            step("reconcile_transcript", "ok"),
            step("assemble_timeline", "ok"),
          ],
          {
            status,
            error: status === "error" ? "Selected processing stopped." : null,
            skip_steps: [
              "transcribe_tracks",
              "align_tracks",
              "require_align_accept",
              "fill_gate_holes",
              "clean_audio",
              "compress_tracks",
              "balance_tracks",
              "analyze_fillers_pauses",
              "apply_sound_actions",
            ],
          },
        ),
      );
      for (const row of [rows[1]!, rows[2]!]) {
        expect(row.state).toBe("queued");
        expect(row.detail).toBe("Skipped this run");
        expect(row.action).toBeUndefined();
        expect(row.detail).not.toMatch(/Transcribed|Lined up|Word timing/);
      }
      expect(rows.some((row) => "runDisposition" in row)).toBe(false);
      const stoppedRun = {
        status: status as "error" | "cancelled",
        error: status === "error" ? "Selected processing stopped." : null,
      };
      expect(phaseFor(rows, { stoppedRun })).toMatchObject({
        phase: "failed",
        failure: {
          step: "Processing",
          cause:
            status === "error"
              ? "Selected processing stopped."
              : "The run was stopped.",
        },
      });
      expect(readySummary(rows, false, stoppedRun)).toBe(
        status === "error"
          ? "Getting ready: processing failed"
          : "Getting ready: processing stopped",
      );
      expect(phaseFor(rows, { stoppedRun, plan: true }).phase).toBe(
        "new-audio",
      );
      expect(readySummary(rows, true, stoppedRun)).toBe(
        "Getting ready: new audio waiting",
      );
    },
  );

  it.each(["error", "cancelled"])(
    "keeps actual ASR and shared errors ahead of omission metadata after %s",
    (status) => {
      const rows = rowsFor(
        selected(
          [
            step("transcribe_tracks", "ok"),
            step("reconcile_transcript", "error", {
              error: "Shared reconciliation failed.",
            }),
          ],
          {
            status,
            skip_steps: [
              "transcribe_tracks",
              "align_tracks",
              "require_align_accept",
            ],
          },
        ),
        { approximateTiming: null },
      );
      expect(rows[1]).toMatchObject({ state: "done", detail: "3 speakers" });
      expect(rows[2]).toMatchObject({
        state: "failed",
        detail: "Shared reconciliation failed.",
      });
      expect(phaseFor(rows)).toMatchObject({
        phase: "failed",
        failure: { cause: "Shared reconciliation failed." },
      });
    },
  );

  it("keeps the actual cleaning failure while ASR was deliberately omitted", () => {
    const job = selected(
      [step("clean_audio", "error", { error: "Cleaning failed." })],
      {
        status: "error",
        error: "Job-level fallback.",
        skip_steps: [
          "transcribe_tracks",
          "align_tracks",
          "require_align_accept",
        ],
      },
    );
    const rows = rowsFor(job);
    expect(rows[1]).toMatchObject({
      state: "queued",
      detail: "Skipped this run",
    });
    expect(rows[3]).toMatchObject({
      state: "failed",
      detail: "Cleaning failed.",
    });
    const stoppedRun = { status: "error" as const, error: job.error };
    expect(phaseFor(rows, { stoppedRun })).toMatchObject({
      phase: "failed",
      failure: { cause: "Cleaning failed." },
    });
    expect(readySummary(rows, false, stoppedRun)).toBe(
      "Getting ready: Clean and level failed",
    );
    const transcribed = rowsFor(
      { ...job, steps: [step("transcribe_tracks", "ok"), ...job.steps] },
      { approximateTiming: null },
    );
    expect(transcribed[1]).toMatchObject({
      state: "done",
      detail: "3 speakers",
    });
    expect(phaseFor(transcribed, { stoppedRun }).phase).toBe("failed");
  });
});

describe("a finished row speaks plainly and keeps the engine text behind Details", () => {
  const finished = (steps: unknown[], extra = {}) =>
    pipelineJobSnapshot({ status: "ok", steps: steps as never, ...extra });
  const align = (job: ReturnType<typeof finished>, sourceCount: number) =>
    readyRows({ ...base, sourceCount, transcribed: true, job }).find(
      (row) => row.id === "align",
    );
  const clean = (job: ReturnType<typeof finished>, sourceCount: number) =>
    readyRows({ ...base, sourceCount, transcribed: true, job }).find(
      (row) => row.id === "clean",
    );
  const rawAlign = "2 clips; all near identity (ref=host)";
  const rawClean = "host -20 LUFS (+6.4 dB, ungated)";
  const fullAlign = [
    step("align_tracks", "ok", { summary: rawAlign }),
    step("require_align_accept", "ok", { summary: "locked" }),
  ];
  const fullClean = [
    step("fill_gate_holes", "ok", { summary: "filled 2 holes" }),
    step("clean_audio", "ok", { summary: "highpass on 2 dialogue tracks" }),
    step("compress_tracks", "ok", { summary: "2 compressed" }),
    step("balance_tracks", "ok", { summary: rawClean }),
  ];

  it("lines up with a sentence sized to the tracks and keeps the raw join", () => {
    const job = finished(fullAlign);
    expect(align(job, 2)).toMatchObject({
      state: "done",
      detail: "Both tracks lined up",
      details: `${rawAlign} · locked`,
    });
    expect(align(job, 4)?.detail).toBe("All 4 tracks lined up");
    expect(align(finished(fullAlign), 1)?.detail).toBe(
      "One track, nothing to line up",
    );
  });

  it("cleans with a sentence and keeps the raw join", () => {
    const job = finished(fullClean);
    expect(clean(job, 2)).toMatchObject({
      state: "done",
      detail: "Cleaned and levelled both tracks",
      details:
        "filled 2 holes · highpass on 2 dialogue tracks · 2 compressed · " +
        rawClean,
    });
    expect(clean(job, 3)?.detail).toBe("Cleaned and levelled all 3 tracks");
    expect(clean(job, 1)?.detail).toBe("Cleaned and levelled the track");
  });

  it("has no details when the engine said nothing", () => {
    const job = finished([
      step("align_tracks", "ok"),
      step("require_align_accept", "ok"),
    ]);
    const row = align(job, 2);
    expect(row?.detail).toBe("Both tracks lined up");
    expect(row?.details).toBeUndefined();
  });

  it("appends the reuse count to a partial row", () => {
    const job = finished([
      step("clean_audio", "ok", {
        summary: "highpass on 3 dialogue tracks",
        reuse: { reused: 3, recomputed: 1 },
      }),
      step("balance_tracks", "ok", { summary: rawClean }),
    ]);
    expect(clean(job, 4)).toMatchObject({
      detail: "Partly done: cleaned, levelled · 1 new · 3 reused",
      runDisposition: "partial",
    });
  });

  it("speaks plainly while a later step still runs, raw text behind Details", () => {
    const job = pipelineJobSnapshot({
      status: "running",
      steps: [
        step("align_tracks", "ok", { summary: rawAlign }),
        step("require_align_accept", "ok", { summary: "locked" }),
        step("clean_audio", "running"),
      ] as never,
    });
    const rows = readyRows({ ...base, sourceCount: 2, transcribed: true, job });
    expect(rows.find((r) => r.id === "align")).toMatchObject({
      state: "done",
      detail: "Both tracks lined up",
      details: rawAlign,
    });
  });

  it("speaks plainly with no job at all", () => {
    const rows = readyRows({ ...base, sourceCount: 3, transcribed: true });
    expect(rows.find((r) => r.id === "align")).toMatchObject({
      detail: "All 3 tracks lined up",
    });
    expect(rows.find((r) => r.id === "clean")?.detail).toBe(
      "Cleaned and levelled all 3 tracks",
    );
  });
});

describe("an assistant's run that failed (#3125)", () => {
  const agentJob = (steps: ReturnType<typeof step>[] = []) =>
    pipelineJobSnapshot({
      status: "error",
      agent_run: true,
      error: "Transcript refine is required",
      steps,
    });
  const rows = (job: ReturnType<typeof agentJob>) =>
    readyRows({ ...base, transcribed: true, job });

  it("marks no row failed when it failed its start check", () => {
    const job = agentJob();
    expect(rows(job)).toEqual(readyRows({ ...base, transcribed: true }));
    expect(
      prepareSessions({
        ...sessionBase,
        tracks: [sampleTrack({ id: "a" })],
        job,
      })[0]?.status,
    ).not.toBe("failed");
  });

  it("offers no retry for the row whose step failed, and blames no other", () => {
    const failed = rows(
      agentJob([step("clean_audio", "error", { error: "disk full" })]),
    ).filter((row) => row.state === "failed");
    expect(failed.map((row) => [row.id, row.action])).toEqual([
      ["clean", undefined],
    ]);
    const { failure } = preparePhase({
      sources: 3,
      ingestBusy: false,
      checking: false,
      model: null,
      waiting: false,
      waitingForSetup: false,
      plan: false,
      rows: failed,
    });
    expect(failure?.retry).toBe(false);
  });

  it("blames no row when a step outside the rows failed", () => {
    const failed = rows(
      agentJob([
        step("assemble_timeline", "ok"),
        step("export_deliverables", "error", { error: "File exists" }),
      ]),
    ).filter((row) => row.state === "failed");
    expect(failed).toEqual([]);
  });
});
