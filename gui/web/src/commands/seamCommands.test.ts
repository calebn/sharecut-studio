import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { resetDocumentSeqForTests } from "../document/cursor";
import { GUEST_HISTORY_ONLY, seamById } from "../edit/seam";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { trackEditSave } from "../state/documentSendOrder";
import { inspectKeyOf } from "../state/selection";
import { applyServerSnapshot } from "../test/applyServerSnapshot";
import {
  appliedEditRecord,
  clipRow,
  editBoundaries,
  minimalProject,
  sampleTrack,
} from "../test/fixtures";
import type { AppliedEditRecord, ClipRow, ProjectView } from "../types/project";
import { ApiError } from "../utils/apiError";
import {
  hearAcross,
  ROLL_CONFLICT_MESSAGE,
  replayIfInspected,
  restoreAppliedMute,
  restoreCutWords,
  restoreSeam,
  rollSeam,
  rollSkipMessage,
  setSeamJoin,
} from "./seamCommands";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  setClipJoin: vi.fn(async () => undefined),
  restoreAppliedEdit: vi.fn(async () => undefined),
  loadBoundaryContext: vi.fn(async () => ({ token: "ctx-token" })),
  rollClipJoin: vi.fn(async () => ({ queued: false })),
}));

vi.mock("../state/documentSendOrder", async (importOriginal) => {
  const original =
    await importOriginal<typeof import("../state/documentSendOrder")>();
  return { ...original, trackEditSave: vi.fn(original.trackEditSave) };
});

const playRange = vi.hoisted(() => vi.fn());
vi.mock("../utils/playRange", () => ({ playTimelineRange: playRange }));

const TRACK = "mira-voice";
const PATH = "/tmp/episode";

const L = clipRow({
  id: "L",
  source_start: 0,
  source_end: 4,
  timeline_start: 0,
  timeline_end: 4,
  fade_out_ms: 0,
});
const R = clipRow({
  id: "R",
  source_start: 6.4,
  source_end: 10,
  timeline_start: 4,
  timeline_end: 7.6,
  fade_in_ms: 0,
});

function removal(id: string, from: number, to: number): AppliedEditRecord {
  return appliedEditRecord({
    id,
    operation: "ripple_delete",
    source_start: from,
    source_end: to,
    timeline_start: from,
    timeline_end: to,
    restore: { state: "ready" },
  });
}

function load(right: ClipRow = R, records: AppliedEditRecord[] = []) {
  const lane = [L, right];
  useDawStore.setState({
    project: minimalProject({
      tracks: [sampleTrack({ id: TRACK })],
      clips: { tracks: { [TRACK]: lane }, clip_count: 2 },
      edit_boundaries: editBoundaries(lane),
      applied_edits: { count: records.length, records },
    }),
    projectPath: PATH,
    guestMode: null,
    shareCapabilities: null,
    joinMutationInFlight: false,
    selection: { kind: "track", trackId: TRACK },
    statusAnnouncement: "",
    playheadSec: 0,
  });
  const project = useDawStore.getState().project;
  if (!project) throw new Error("no project");
  const seam = seamById(project, "eb:L:R");
  if (!seam) throw new Error("no seam");
  return seam;
}

beforeEach(() => {
  vi.mocked(api.setClipJoin).mockClear();
  vi.mocked(api.restoreAppliedEdit).mockClear();
  vi.mocked(api.loadBoundaryContext).mockClear();
  vi.mocked(api.rollClipJoin).mockClear();
  vi.mocked(trackEditSave).mockClear();
  playRange.mockClear();
});

describe("setSeamJoin", () => {
  it("sends the mode and length once", async () => {
    const seam = load({ ...R, join_in_mode: "crossfade", fade_in_ms: 60 });
    await setSeamJoin(seam, "crossfade", 120);
    expect(api.setClipJoin).toHaveBeenCalledWith(
      PATH,
      "L",
      "R",
      "crossfade",
      120,
    );
  });

  it("sends a 1 ms crossfade when switching from a zero length", async () => {
    const seam = load();
    await setSeamJoin(seam, "crossfade", null);
    expect(api.setClipJoin).toHaveBeenCalledWith(
      PATH,
      "L",
      "R",
      "crossfade",
      1,
    );
  });

  it("sends no length for a hard edge", async () => {
    const seam = load({ ...R, join_in_mode: "fade", fade_in_ms: 40 });
    await setSeamJoin(seam, "cut", null);
    expect(api.setClipJoin).toHaveBeenCalledWith(PATH, "L", "R", "cut", null);
  });

  it("does nothing when the mode and length already hold", async () => {
    const seam = load();
    expect(await setSeamJoin(seam, "fade", null)).toEqual({
      status: "skipped",
    });
    expect(api.setClipJoin).not.toHaveBeenCalled();
  });

  it("ignores a second call while one is in flight", async () => {
    const seam = load();
    let release: () => void = () => undefined;
    vi.mocked(api.setClipJoin).mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          release = resolve;
        }),
    );
    const first = setSeamJoin(seam, "crossfade", 80);
    expect(await setSeamJoin(seam, "cut", null)).toEqual({ status: "skipped" });
    release();
    await first;
    expect(api.setClipJoin).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().joinMutationInFlight).toBe(false);
  });

  it("refuses a crossfade the join cannot blend", async () => {
    const seam = load({ ...R, join_crossfade_blocked: "no_headroom" });
    expect(await setSeamJoin(seam, "crossfade", 80)).toEqual({
      status: "skipped",
    });
    expect(api.setClipJoin).not.toHaveBeenCalled();
  });

  it("reports a rejected save and says it", async () => {
    const seam = load();
    vi.mocked(api.setClipJoin).mockRejectedValueOnce(
      new Error("No room to blend."),
    );
    expect(await setSeamJoin(seam, "crossfade", 80)).toEqual({
      status: "failed",
      message: "No room to blend.",
    });
    expect(useDawStore.getState().statusAnnouncement).toBe("No room to blend.");
  });
});

describe("rollSeam", () => {
  it("sends the delta with the context token and the snapshot geometry", async () => {
    const seam = load();
    expect(await rollSeam(seam, 12.3)).toEqual({ status: "done" });
    expect(api.loadBoundaryContext).toHaveBeenCalledWith(
      PATH,
      { kind: "roll", left_clip_id: "L", right_clip_id: "R" },
      [
        {
          id: "L",
          source_start: 0,
          source_end: 4,
          timeline_start: 0,
          source_id: L.source_id,
        },
        {
          id: "R",
          source_start: 6.4,
          source_end: 10,
          timeline_start: 4,
          source_id: R.source_id,
        },
      ],
    );
    expect(api.rollClipJoin).toHaveBeenCalledTimes(1);
    const [path, left, right, deltaSec, token] =
      vi.mocked(api.rollClipJoin).mock.calls[0] ?? [];
    expect([path, left, right, token]).toEqual([PATH, "L", "R", "ctx-token"]);
    expect(deltaSec).toBeCloseTo(0.0123, 9);
    expect(trackEditSave).toHaveBeenCalledTimes(1);
  });

  it.each([
    [
      "a guest without edit",
      () => {
        const seam = load();
        useDawStore.setState({
          projectPath: shareProjectKey("tok"),
          shareCapabilities: [],
        });
        return { seam, deltaMs: 5 };
      },
    ],
    [
      "a roll already in flight",
      () => {
        const seam = load();
        useDawStore.setState({ joinMutationInFlight: true });
        return { seam, deltaMs: 5 };
      },
    ],
    [
      "a gap seam",
      () => {
        const seam = load({ ...R, timeline_start: 5, timeline_end: 8.6 });
        return { seam, deltaMs: 5 };
      },
    ],
    ["a delta under 0.05 ms", () => ({ seam: load(), deltaMs: 0.04 })],
  ])("skips %s without a request", async (_name, arrange) => {
    const { seam, deltaMs } = arrange();
    expect(await rollSeam(seam, deltaMs)).toEqual({ status: "skipped" });
    expect(api.loadBoundaryContext).not.toHaveBeenCalled();
    expect(api.rollClipJoin).not.toHaveBeenCalled();
  });

  it("reports a roll the server queued", async () => {
    const seam = load();
    vi.mocked(api.rollClipJoin).mockResolvedValueOnce({ queued: true });
    expect(await rollSeam(seam, 5)).toEqual({ status: "queued" });
  });

  it("fails when the project changed during the context load", async () => {
    const seam = load();
    vi.mocked(api.loadBoundaryContext).mockImplementationOnce(async () => {
      useDawStore.setState({
        projectEpoch: useDawStore.getState().projectEpoch + 1,
      });
      return { token: "ctx-token" } as Awaited<
        ReturnType<typeof api.loadBoundaryContext>
      >;
    });
    expect(await rollSeam(seam, 5)).toEqual({
      status: "failed",
      message: "The project changed during the roll",
    });
    expect(api.rollClipJoin).not.toHaveBeenCalled();
  });

  it.each([
    ["context", () => vi.mocked(api.loadBoundaryContext)],
    ["roll", () => vi.mocked(api.rollClipJoin)],
  ])(
    "maps a %s 409 document_conflict to the conflict message",
    async (_n, mock) => {
      const seam = load();
      mock().mockRejectedValueOnce(
        new ApiError("boundary preview is stale", "document_conflict", 409),
      );
      expect(await rollSeam(seam, 5)).toEqual({
        status: "failed",
        message: "The seam moved before the roll saved. Nothing changed.",
      });
      expect(ROLL_CONFLICT_MESSAGE).toBe(
        "The seam moved before the roll saved. Nothing changed.",
      );
    },
  );

  it("holds the in-flight flag during the save and clears it on done and on failed", async () => {
    const seam = load();
    let release: () => void = () => undefined;
    vi.mocked(api.rollClipJoin).mockImplementationOnce(
      () =>
        new Promise<{ queued: boolean }>((resolve) => {
          release = () => resolve({ queued: false });
        }),
    );
    const pending = rollSeam(seam, 5);
    await vi.waitFor(() =>
      expect(useDawStore.getState().joinMutationInFlight).toBe(true),
    );
    release();
    expect(await pending).toEqual({ status: "done" });
    expect(useDawStore.getState().joinMutationInFlight).toBe(false);

    vi.mocked(api.rollClipJoin).mockRejectedValueOnce(new Error("disk full"));
    expect(await rollSeam(seam, 5)).toEqual({
      status: "failed",
      message: "disk full",
    });
    expect(useDawStore.getState().joinMutationInFlight).toBe(false);
  });

  it.each([Number.NaN, Number.POSITIVE_INFINITY])(
    "skips a non-finite delta (%s) without a request",
    async (deltaMs) => {
      const seam = load();
      expect(await rollSeam(seam, deltaMs)).toEqual({ status: "skipped" });
      expect(api.loadBoundaryContext).not.toHaveBeenCalled();
    },
  );

  it("explains a skip by what stopped it", () => {
    const seam = load();
    expect(rollSkipMessage(seam, 5)).toBeNull();
    useDawStore.setState({ joinMutationInFlight: true });
    expect(rollSkipMessage(seam, 5)).toBe(
      "Another seam save is still running. Try the roll again in a moment.",
    );
    expect(rollSkipMessage(seam, 0.01)).toBeNull();
    useDawStore.setState({ joinMutationInFlight: false });
    load({ ...R, timeline_start: 5, timeline_end: 8.6 });
    expect(rollSkipMessage(seam, 5)).toBe(
      "The clips no longer touch, so the seam cannot roll. Nothing changed.",
    );
  });

  it("never announces a failure itself", async () => {
    const seam = load();
    vi.mocked(api.rollClipJoin).mockRejectedValueOnce(new Error("disk full"));
    await rollSeam(seam, 5);
    expect(useDawStore.getState().statusAnnouncement).toBe("");
  });
});

describe("replayIfInspected", () => {
  it("replays an open seam and stays quiet while that seam's A/B comparison plays", () => {
    load();
    useDawStore.setState({
      selection: { kind: "seam", id: "eb:L:R", trackId: TRACK },
      inspectorKey: inspectKeyOf({
        kind: "seam",
        id: "eb:L:R",
        trackId: TRACK,
      }),
      isPlaying: false,
      sourcePreview: null,
    });
    replayIfInspected("eb:L:R");
    expect(playRange).toHaveBeenCalledTimes(1);
    playRange.mockClear();
    useDawStore.getState().beginSourcePreview({
      ownerId: "seam-ab:eb:L:R",
      media: { kind: "rendered", url: "blob:ab" },
      startSec: 0,
      endSec: 3,
    });
    replayIfInspected("eb:L:R");
    expect(playRange).not.toHaveBeenCalled();
  });
});

describe("follow while hearing a seam", () => {
  it("is kept by an automatic replay and ended by hearAcross", () => {
    const seam = load();
    useDawStore.setState({
      followingClientId: "other",
      selection: { kind: "seam", id: "eb:L:R", trackId: TRACK },
      inspectorKey: inspectKeyOf({
        kind: "seam",
        id: "eb:L:R",
        trackId: TRACK,
      }),
      isPlaying: false,
      sourcePreview: null,
    });
    replayIfInspected("eb:L:R");
    expect(playRange).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().followingClientId).toBe("other");
    hearAcross(seam);
    expect(useDawStore.getState().followingClientId).toBeNull();
  });
});

describe("restoreSeam", () => {
  it("restores every matched record in one call and clears the selection", async () => {
    const seam = load(R, [removal("r1", 4, 5), removal("r2", 5, 6.4)]);
    if (seam.kind !== "cut") throw new Error("expected a cut");
    expect(await restoreSeam(seam)).toEqual({ status: "ok" });
    expect(api.restoreAppliedEdit).toHaveBeenCalledTimes(1);
    expect(api.restoreAppliedEdit).toHaveBeenCalledWith(PATH, ["r1", "r2"]);
    expect(useDawStore.getState().selection).toBeNull();
    expect(useDawStore.getState().statusAnnouncement).toBe("Restored 2.4 s");
  });

  it.each([
    ["no capabilities", null],
    ["comment only", ["comment"]],
  ])("refuses a share guest with %s and sends nothing", async (_name, caps) => {
    const seam = load(R, [removal("r1", 4, 6.4)]);
    if (seam.kind !== "cut") throw new Error("expected a cut");
    useDawStore.setState({
      projectPath: "share:tok",
      shareCapabilities: caps,
    });
    const result = await restoreSeam(seam);
    expect(result.status).toBe("disabled");
    expect(api.restoreAppliedEdit).not.toHaveBeenCalled();
    expect(useDawStore.getState().selection).not.toBeNull();
  });

  it("says why Keep is off without calling the server", async () => {
    const seam = load(R, []);
    if (seam.kind !== "cut") throw new Error("expected a cut");
    expect(await restoreSeam(seam)).toEqual({
      status: "disabled",
      reason: "Undo this in History",
    });
    expect(api.restoreAppliedEdit).not.toHaveBeenCalled();
  });
});

describe("restoreCutWords", () => {
  const cutWord = (index: number, text: string) => ({
    track_id: TRACK,
    source_id: null,
    word_index: -1 - index,
    text,
    start: 4 + index * 0.1,
    end: 4.1 + index * 0.1,
  });

  function loadWords(records: AppliedEditRecord[]) {
    load(R, records);
    const project = useDawStore.getState().project;
    if (!project) throw new Error("no project");
    useDawStore.setState({
      project: {
        ...project,
        transcript: {
          utterances: [
            {
              track_id: TRACK,
              speaker: "Mira",
              start: 3,
              end: 7,
              text: "a b",
              words: [
                {
                  text: "a",
                  start: 3,
                  end: 3.9,
                  timeline_start: 3,
                  timeline_end: 3.9,
                  word_index: 0,
                },
                {
                  text: "b",
                  start: 6.5,
                  end: 7,
                  timeline_start: 4.1,
                  timeline_end: 4.6,
                  word_index: 1,
                },
              ],
            },
          ],
        },
        edit_boundaries: (project.edit_boundaries ?? []).map((boundary) => ({
          ...boundary,
          cutaway_word_ids: [
            cutWord(1, "um"),
            cutWord(2, "so"),
            cutWord(3, "yeah"),
          ],
        })),
      },
    });
    const selection = {
      kind: "transcriptRange",
      trackId: TRACK,
      startWordIndex: 0,
      endWordIndex: 1,
    } as const;
    useDawStore.setState({ selection });
    return selection;
  }

  it("restores the records of the cut seams in the span as one call, keeps the selection and counts the words that come back", async () => {
    vi.mocked(api.restoreAppliedEdit).mockResolvedValueOnce("h-keep" as never);
    const selection = loadWords([removal("r1", 4, 5), removal("r2", 5, 6.4)]);
    expect(await restoreCutWords(selection)).toEqual({ status: "ok" });
    expect(api.restoreAppliedEdit).toHaveBeenCalledTimes(1);
    expect(api.restoreAppliedEdit).toHaveBeenCalledWith(PATH, ["r1", "r2"]);
    expect(useDawStore.getState().selection).toEqual(selection);
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message: "Kept 3 words",
      undo: "h-keep",
    });
  });

  it("ignores a second Keep while one is in flight", async () => {
    let finish: (head: never) => void = () => undefined;
    vi.mocked(api.restoreAppliedEdit).mockImplementationOnce(
      () => new Promise((resolve) => (finish = resolve)) as never,
    );
    const selection = loadWords([removal("r1", 4, 5), removal("r2", 5, 6.4)]);
    const first = restoreCutWords(selection);
    const second = await restoreCutWords(selection);
    expect(second.status).toBe("disabled");
    expect(api.restoreAppliedEdit).toHaveBeenCalledTimes(1);
    finish("h-keep" as never);
    expect(await first).toEqual({ status: "ok" });
    vi.mocked(api.restoreAppliedEdit).mockResolvedValueOnce("h-2" as never);
    expect(await restoreCutWords(selection)).toEqual({ status: "ok" });
    expect(api.restoreAppliedEdit).toHaveBeenCalledTimes(2);
  });

  describe("the selection after Keep", () => {
    const restored = () => {
      const project = useDawStore.getState().project;
      if (!project) throw new Error("no project");
      const texts = ["a", "um", "so", "yeah", "b"];
      return {
        ...project,
        transcript: {
          utterances: [
            {
              track_id: TRACK,
              speaker: "Mira",
              start: 3,
              end: 8,
              text: texts.join(" "),
              words: texts.map((text, word_index) => ({
                text,
                start: 3 + word_index,
                end: 3.5 + word_index,
                word_index,
              })),
            },
          ],
        },
        edit_boundaries: (project.edit_boundaries ?? []).map((row) => ({
          ...row,
          cutaway_word_ids: [],
        })),
        applied_edits: { count: 0, records: [] },
      };
    };

    it("stretches the selection when the words arrive after the restore replied and the follower cleared it", async () => {
      const selection = loadWords([removal("r1", 4, 6.4)]);
      await restoreCutWords(selection);
      expect(useDawStore.getState().selection).toEqual(selection);
      useDawStore.setState({ project: restored(), selection: null });
      expect(useDawStore.getState().selection).toEqual({
        ...selection,
        startWordIndex: 0,
        endWordIndex: 4,
      });
    });

    it("reselects after a restore whose shell changes only the cuts", async () => {
      const selection = loadWords([removal("r1", 4, 6.4)]);
      const current = useDawStore.getState().project;
      if (!current) throw new Error("no project");
      const full = {
        ...current,
        meta: { ...current.meta, hydration: { transcript_words: true } },
      };
      resetDocumentSeqForTests();
      applyServerSnapshot({ server_seq: 1, project: full });
      useDawStore.setState({ selection });
      const rows = useDawStore.getState().project?.transcript?.utterances;
      await restoreCutWords(selection);
      useDawStore.setState({ selection: null });
      const shell = structuredClone(full);
      for (const row of shell.transcript?.utterances ?? []) delete row.words;
      shell.meta.hydration = { transcript_words: false };
      for (const boundary of shell.edit_boundaries ?? [])
        boundary.cutaway_word_ids = [];
      applyServerSnapshot({ server_seq: 2, project: shell });
      expect(useDawStore.getState().project?.transcript?.utterances).toBe(rows);
      expect(useDawStore.getState().selection).toEqual(selection);
    });

    it("stops waiting once the user selects something else", async () => {
      const selection = loadWords([removal("r1", 4, 6.4)]);
      await restoreCutWords(selection);
      const other = { ...selection, startWordIndex: 1, endWordIndex: 1 };
      useDawStore.setState({ selection: other });
      useDawStore.setState({ project: restored(), selection: null });
      expect(useDawStore.getState().selection).toBeNull();
    });

    it("waits through a replacement whose words are not loaded yet", async () => {
      const selection = loadWords([removal("r1", 4, 6.4)]);
      await restoreCutWords(selection);
      const loaded = restored();
      const pending = {
        ...loaded,
        meta: {
          ...(useDawStore.getState().project?.meta as object),
          hydration: { transcript_words: false },
        },
      } as never;
      useDawStore.setState({ project: pending, selection: null });
      expect(useDawStore.getState().selection).toBeNull();
      useDawStore.setState({ project: loaded });
      expect(useDawStore.getState().selection).toEqual({
        ...selection,
        startWordIndex: 0,
        endWordIndex: 4,
      });
    });

    it("stretches over the words that came back, keeping both endpoints", async () => {
      const selection = loadWords([removal("r1", 4, 6.4)]);
      vi.mocked(api.restoreAppliedEdit).mockImplementationOnce(async () => {
        useDawStore.setState({ project: restored(), selection: null });
        return "h-1" as never;
      });
      await restoreCutWords(selection);
      expect(useDawStore.getState().selection).toEqual({
        ...selection,
        startWordIndex: 0,
        endWordIndex: 4,
      });
    });

    it("leaves the selection alone when the endpoints no longer read the same", async () => {
      const selection = loadWords([removal("r1", 4, 6.4)]);
      vi.mocked(api.restoreAppliedEdit).mockImplementationOnce(async () => {
        const next = restored();
        const words = next.transcript.utterances[0]?.words;
        if (words?.[4]) words[4].text = "changed";
        useDawStore.setState({ project: next, selection: null });
        return "h-1" as never;
      });
      await restoreCutWords(selection);
      expect(useDawStore.getState().selection).toBeNull();
    });
  });

  describe("the selection after Keep when the words shift", () => {
    const wordsOf = (texts: string[]) => ({
      utterances: [
        {
          track_id: TRACK,
          speaker: "Mira",
          start: 3,
          end: 8,
          text: texts.join(" "),
          words: texts.map((text, word_index) => ({
            text,
            start: 3 + word_index,
            end: 3.5 + word_index,
            word_index,
          })),
        },
      ],
    });
    const setWords = (texts: string[]) => {
      const project = useDawStore.getState().project;
      if (!project) throw new Error("no project");
      useDawStore.setState({
        project: { ...project, transcript: wordsOf(texts) },
      });
    };
    const afterRestore = (texts: string[]) => {
      vi.mocked(api.restoreAppliedEdit).mockImplementationOnce(async () => {
        setWords(texts);
        return "h-1" as never;
      });
    };

    it("keeps a reversed selection reversed over the words that came back", async () => {
      const forward = loadWords([removal("r1", 4, 6.4)]);
      const selection = { ...forward, startWordIndex: 1, endWordIndex: 0 };
      useDawStore.setState({ selection });
      afterRestore(["a", "um", "so", "yeah", "b"]);
      await restoreCutWords(selection);
      expect(useDawStore.getState().selection).toEqual({
        ...selection,
        startWordIndex: 4,
        endWordIndex: 0,
      });
    });

    it("keeps the selection as it was when the first word no longer reads the same", async () => {
      const selection = loadWords([removal("r1", 4, 6.4)]);
      afterRestore(["x", "y", "b"]);
      await restoreCutWords(selection);
      expect(useDawStore.getState().selection).toEqual(selection);
    });

    it("keeps the selection as it was when words went away instead of coming back", async () => {
      const selection = loadWords([removal("r1", 4, 6.4)]);
      setWords(["a", "a"]);
      afterRestore(["a"]);
      await restoreCutWords(selection);
      expect(useDawStore.getState().selection).toEqual(selection);
    });

    it("keeps the selection through the restore when nothing shifted", async () => {
      const selection = loadWords([removal("r1", 4, 6.4)]);
      afterRestore(["a", "b"]);
      await restoreCutWords(selection);
      expect(useDawStore.getState().selection).toEqual(selection);
    });

    it("counts a cut word once per source when two sources share an index", async () => {
      const selection = loadWords([removal("r1", 4, 6.4)]);
      const project = useDawStore.getState().project;
      if (!project) throw new Error("no project");
      useDawStore.setState({
        project: {
          ...project,
          edit_boundaries: (project.edit_boundaries ?? []).map((row) => ({
            ...row,
            cutaway_word_ids: [null, "s2"].map((source_id) => ({
              ...cutWord(1, "um"),
              source_id,
            })),
          })),
        },
      });
      await restoreCutWords(selection);
      expect(useDawStore.getState().feedbackToast?.message).toBe(
        "Kept 2 words",
      );
    });
  });

  it("passes the head the save tracker returned to the Undo toast", async () => {
    vi.mocked(api.restoreAppliedEdit).mockResolvedValueOnce("h-api" as never);
    vi.mocked(trackEditSave).mockResolvedValueOnce("h-tracked" as never);
    const selection = loadWords([removal("r1", 4, 6.4)]);
    await restoreCutWords(selection);
    expect(useDawStore.getState().feedbackToast?.undo).toBe("h-tracked");
  });

  it("uses the guest audience for a guest, who cannot put back a history-only cut", async () => {
    const selection = loadWords([
      appliedEditRecord({
        ...removal("r1", 4, 6.4),
        restore: { state: "history_only" },
      }),
    ]);
    useDawStore.setState({
      projectPath: shareProjectKey("tok"),
      guestMode: "editor",
      shareCapabilities: ["edit"],
    });
    const result = await restoreCutWords(selection);
    expect(result).toMatchObject({ status: "disabled" });
    expect((result as { reason: string }).reason).toBe(GUEST_HISTORY_ONLY);
    expect(api.restoreAppliedEdit).not.toHaveBeenCalled();
  });

  describe("across several seams and tracks", () => {
    const A = clipRow({
      id: "A",
      track_id: TRACK,
      source_start: 0,
      source_end: 4,
      timeline_start: 0,
      timeline_end: 4,
    });
    const B = clipRow({
      id: "B",
      track_id: TRACK,
      source_start: 6,
      source_end: 10,
      timeline_start: 4,
      timeline_end: 8,
    });
    const C = clipRow({
      id: "C",
      track_id: TRACK,
      source_start: 12,
      source_end: 14,
      timeline_start: 8,
      timeline_end: 10,
    });
    const word = (trackId: string, n: number, text: string) => ({
      track_id: trackId,
      source_id: null,
      word_index: -1 - n,
      text,
      start: 4 + n * 0.1,
      end: 4.1 + n * 0.1,
    });

    function loadMixed(records: AppliedEditRecord[], extra: ClipRow[] = []) {
      const lane = [A, B, C];
      const tracks: Record<string, ClipRow[]> = { [TRACK]: lane };
      let boundaries = editBoundaries(lane).map((row) => ({
        ...row,
        cutaway_word_ids:
          row.id === "eb:A:B"
            ? [word(TRACK, 1, "um"), word(TRACK, 2, "so")]
            : [word(TRACK, 3, "yeah")],
      }));
      if (extra.length > 0) {
        tracks.jonas = extra;
        boundaries = [
          ...boundaries,
          ...editBoundaries(extra).map((row) => ({
            ...row,
            cutaway_word_ids: [word("jonas", 4, "uh"), word("jonas", 5, "er")],
          })),
        ];
      }
      useDawStore.setState({
        project: minimalProject({
          tracks: [sampleTrack({ id: TRACK }), sampleTrack({ id: "jonas" })],
          clips: { tracks, clip_count: lane.length + extra.length },
          edit_boundaries: boundaries,
          applied_edits: { count: records.length, records },
          transcript: {
            utterances: [
              {
                track_id: TRACK,
                speaker: "Mira",
                start: 3,
                end: 9,
                text: "a b c",
                words: [
                  { text: "a", start: 3, end: 3.9, word_index: 0 },
                  { text: "b", start: 7, end: 7.5, word_index: 1 },
                  { text: "c", start: 12.5, end: 13, word_index: 2 },
                ],
              },
            ],
          },
        }),
        projectPath: PATH,
        guestMode: null,
        shareCapabilities: null,
        statusAnnouncement: "",
      });
      return {
        kind: "transcriptRange",
        trackId: TRACK,
        startWordIndex: 0,
        endWordIndex: 2,
      } as const;
    }

    const historyOnly = (id: string, from: number, to: number) =>
      appliedEditRecord({
        ...removal(id, from, to),
        restore: { state: "history_only" },
      });

    it("sends only the restorable seam and says what stayed cut", async () => {
      vi.mocked(api.restoreAppliedEdit).mockResolvedValueOnce(
        "h-some" as never,
      );
      const selection = loadMixed([
        removal("ready", 4, 6),
        historyOnly("hist", 10, 12),
      ]);
      expect(await restoreCutWords(selection)).toEqual({ status: "ok" });
      expect(api.restoreAppliedEdit).toHaveBeenCalledWith(PATH, ["ready"]);
      expect(useDawStore.getState().feedbackToast).toMatchObject({
        message: "Kept 2 words. 1 cut word can only come back through History.",
        undo: "h-some",
      });
    });

    it.each([
      {
        name: "names the sound when the restored cut only nicked a word",
        index: 0,
        message:
          "Restored 2.0 s. 1 cut word can only come back through History.",
      },
      {
        name: "says a cut stayed that only nicked a word",
        index: 1,
        message:
          "Kept 2 words. Another cut can only come back through History.",
      },
    ])("$name", async ({ index, message }) => {
      const selection = loadMixed([
        removal("ready", 4, 6),
        historyOnly("hist", 10, 12),
      ]);
      const project = useDawStore.getState().project as ProjectView;
      const row = project.edit_boundaries?.[index];
      const word = project.transcript?.utterances?.[0]?.words?.[index];
      if (!row || !word) throw new Error("Missing cut or word");
      const nicked = {
        text: word.text,
        start: row.cutaway_source_start - 1,
        end: row.cutaway_source_start + 0.1,
      };
      Object.assign(word, nicked, { timeline_start: nicked.start });
      row.cutaway_word_ids = [
        { ...nicked, track_id: TRACK, source_id: null, word_index: -1 - index },
      ];
      await restoreCutWords(selection);
      expect(useDawStore.getState().feedbackToast?.message).toBe(message);
    });

    it("tells a guest the leftover cut cannot be put back from there", async () => {
      const selection = loadMixed([
        removal("ready", 4, 6),
        historyOnly("hist", 10, 12),
      ]);
      useDawStore.setState({
        projectPath: shareProjectKey("tok"),
        guestMode: "editor",
        shareCapabilities: ["edit"],
      });
      await restoreCutWords(selection);
      expect(useDawStore.getState().feedbackToast?.message).toBe(
        "Kept 2 words. 1 cut word can't be put back from here.",
      );
    });

    it("counts the words of every track a record covers", async () => {
      const jonasA = clipRow({
        id: "JA",
        track_id: "jonas",
        source_start: 0,
        source_end: 4,
        timeline_start: 0,
        timeline_end: 4,
      });
      const jonasB = clipRow({
        id: "JB",
        track_id: "jonas",
        source_start: 6,
        source_end: 10,
        timeline_start: 4,
        timeline_end: 8,
      });
      const selection = loadMixed(
        [
          appliedEditRecord({
            ...removal("both", 4, 6),
            track_ids: [TRACK, "jonas"],
          }),
          removal("second", 10, 12),
        ],
        [jonasA, jonasB],
      );
      await restoreCutWords(selection);
      expect(useDawStore.getState().feedbackToast?.message).toBe(
        "Kept 5 words on 2 tracks",
      );
    });
  });

  it("passes the undo head for a seam Keep as well", async () => {
    vi.mocked(api.restoreAppliedEdit).mockResolvedValueOnce("h-seam" as never);
    const seam = load(R, [removal("r1", 4, 6.4)]);
    if (seam.kind !== "cut") throw new Error("expected a cut");
    await restoreSeam(seam);
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message: "Restored 2.4 s",
      undo: "h-seam",
    });
  });

  it("says nothing was cut and sends nothing when the span holds no restorable cut", async () => {
    const selection = loadWords([]);
    expect(await restoreCutWords(selection)).toEqual({
      status: "disabled",
      reason: "Nothing was cut here",
    });
    expect(api.restoreAppliedEdit).not.toHaveBeenCalled();
  });

  it("answers a conflict with an error toast and a told refusal", async () => {
    vi.mocked(api.restoreAppliedEdit).mockRejectedValueOnce(
      new Error("A later cut overlaps."),
    );
    const selection = loadWords([removal("r1", 4, 6.4)]);
    expect(await restoreCutWords(selection)).toEqual({
      status: "disabled",
      reason: "A later cut overlaps.",
      told: true,
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "A later cut overlaps.",
    );
    expect(useDawStore.getState().selection).toEqual(selection);
  });

  it("refuses a share link that cannot edit", async () => {
    const selection = loadWords([removal("r1", 4, 6.4)]);
    useDawStore.setState({ projectPath: "share:tok", shareCapabilities: [] });
    const result = await restoreCutWords(selection);
    expect(result.status).toBe("disabled");
    expect(api.restoreAppliedEdit).not.toHaveBeenCalled();
  });
});

describe("hearAcross", () => {
  it("plays two seconds either side of the join", () => {
    const seam = load();
    useDawStore.setState({ playheadSec: 0 });
    hearAcross(seam);
    expect(playRange).toHaveBeenCalledWith(
      expect.objectContaining({ start: 2, end: 6, padSec: 0 }),
    );
  });

  it("starts at zero when the join is near the start", () => {
    const early = clipRow({ id: "L", source_end: 1, timeline_end: 1 });
    useDawStore.setState({
      project: minimalProject({
        tracks: [sampleTrack({ id: TRACK })],
        clips: {
          tracks: { [TRACK]: [early, { ...R, timeline_start: 1 }] },
          clip_count: 2,
        },
        edit_boundaries: editBoundaries([early, { ...R, timeline_start: 1 }]),
      }),
    });
    const project = useDawStore.getState().project;
    if (!project) throw new Error("no project");
    const seam = seamById(project, "eb:L:R");
    if (!seam) throw new Error("no seam");
    hearAcross(seam);
    expect(playRange).toHaveBeenLastCalledWith(
      expect.objectContaining({ start: 0, end: 3 }),
    );
  });
});

describe("restoreAppliedMute", () => {
  it("restores a ready automatic mute, clears selection, and announces", async () => {
    const mute = appliedEditRecord({
      id: "m1",
      operation: "approve_edits",
      track_ids: [TRACK],
      source_start: 1,
      source_end: 2.5,
      timeline_start: 1,
      timeline_end: 2.5,
      params: { mute: true },
      restore: { state: "ready" },
    });
    load(R, [mute]);
    useDawStore.setState({
      selection: { kind: "appliedMute", id: "m1", trackId: TRACK },
    });
    expect(await restoreAppliedMute("m1")).toEqual({ status: "ok" });
    expect(api.restoreAppliedEdit).toHaveBeenCalledExactlyOnceWith(PATH, [
      "m1",
    ]);
    expect(useDawStore.getState().selection).toBeNull();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Restored 1.5 s mute",
    );
  });

  it("refuses blocked and history_only mutes without calling the server", async () => {
    const blocked = appliedEditRecord({
      id: "m-blocked",
      operation: "approve_edits",
      track_ids: [TRACK],
      params: { mute: true },
      restore: {
        state: "blocked",
        code: "overlapped_by_later",
        message: "Blocked by later edit",
        blocked_by: ["e2"],
      },
    });
    load(R, [blocked]);
    expect(await restoreAppliedMute("m-blocked")).toEqual({
      status: "disabled",
      reason: "Blocked by later edit",
    });
    expect(api.restoreAppliedEdit).not.toHaveBeenCalled();

    const hist = appliedEditRecord({
      id: "m-hist",
      operation: "approve_edits",
      track_ids: [TRACK],
      params: { mute: true },
      restore: { state: "history_only" },
    });
    load(R, [hist]);
    expect(await restoreAppliedMute("m-hist")).toEqual({
      status: "disabled",
      reason: "Undo this in History",
    });
    expect(api.restoreAppliedEdit).not.toHaveBeenCalled();
  });
});
