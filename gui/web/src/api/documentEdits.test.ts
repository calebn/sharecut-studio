import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { parseHistoryEntryId } from "../types/project";

vi.mock("../services/commandQueue", () => ({
  submitQueuedDocumentCommand: vi.fn(async () => ({})),
}));
vi.mock("./documentTransport", () => ({
  postHostDocumentCommand: vi.fn(),
}));
vi.mock("../state/dawStore", () => ({
  useDawStore: { getState: vi.fn(() => ({})) },
}));
vi.mock("./project", () => ({
  loadDocumentState: vi.fn(async () => ({})),
}));
vi.mock("./followHeldRun", () => ({ followHeldRun: vi.fn() }));
vi.mock("../state/debleedRuns", () => ({ holdMixForApproval: vi.fn() }));
vi.mock("../document/applyDocumentUpdate", () => ({
  applyDocumentSnapshot: vi.fn(),
}));

import { applyDocumentSnapshot } from "../document/applyDocumentUpdate";
import { noteDocumentSeq, resetDocumentSeqForTests } from "../document/cursor";
import { submitQueuedDocumentCommand } from "../services/commandQueue";
import { useDawStore } from "../state/dawStore";
import { holdMixForApproval } from "../state/debleedRuns";
import { clipRow } from "../test/fixtures";
import { ApiError } from "../utils/apiError";
import {
  applyDuckingCommand,
  applySuggestedActions,
  approveEdits,
  clipFadeBaseline,
  moveClips,
  previewDucking,
  restoreAppliedEdit,
  setClipAutoReduction,
  setClipFade,
  setClipGain,
  setClipsFade,
  setClipsGain,
  updatePendingEdit,
} from "./documentEdits";
import { rippleDeleteClips } from "./documentSegmentEdits";
import {
  acceptSessionSuggestionCommand,
  selectSessionTakeCommand,
  skipSessionSuggestionCommand,
} from "./documentTrackEdits";
import {
  correctTranscriptPhrase,
  correctTranscriptWord,
  setTranscriptWordAutomatic,
  setTranscriptWordSuppressed,
  setTranscriptWordsIgnored,
} from "./documentTranscriptEdits";
import { postHostDocumentCommand } from "./documentTransport";
import { followHeldRun } from "./followHeldRun";
import { loadDocumentState } from "./project";

beforeEach(() => {
  vi.mocked(submitQueuedDocumentCommand).mockClear();
});

describe("restoreAppliedEdit", () => {
  it("sends the id list and a real run", async () => {
    await restoreAppliedEdit("/tmp/ep", ["alog_1"]);
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "RestoreAppliedEdit",
      { ids: ["alog_1"], dry_run: false },
      undefined,
    );
  });

  it("returns the history entry the restore left", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
      command: { type: "RestoreAppliedEdit" },
      history_head_id: "restore-head",
    });
    await expect(restoreAppliedEdit("/tmp/ep", ["alog_1"])).resolves.toBe(
      "restore-head",
    );
  });

  it("returns no entry when the restore moved no history", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
      command: { type: "RestoreAppliedEdit" },
      history_head_id: null,
    });
    await expect(restoreAppliedEdit("/tmp/ep", ["alog_1"])).resolves.toBeNull();
  });

  it("throws the first conflict message and does not treat it as restored", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
      command: {
        payload: {
          result: {
            status: "conflict",
            conflicts: [{ code: "track_missing", message: "Track gone." }],
          },
        },
      },
    });
    await expect(restoreAppliedEdit("/tmp/ep", ["alog_1"])).rejects.toThrow(
      "Track gone.",
    );
  });

  it("throws a conflict a guest reply carries only at the top level", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
      command: { type: "RestoreAppliedEdit" },
      restore_conflicts: [
        { code: "overlapped_by_later", message: "A later mute overlaps." },
      ],
    });
    await expect(restoreAppliedEdit("/tmp/ep", ["alog_1"])).rejects.toThrow(
      "A later mute overlaps.",
    );
  });
});

describe("correctTranscriptWord", () => {
  it("sends expected_text when provided", async () => {
    await correctTranscriptWord("/tmp/ep", "host", 3, "Hello", "helo");
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "CorrectTranscriptWord",
      { track_id: "host", word_index: 3, text: "Hello", expected_text: "helo" },
      undefined,
    );
  });

  it("omits expected_text when the argument is omitted", async () => {
    await correctTranscriptWord("/tmp/ep", "host", 3, "Hello");
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "CorrectTranscriptWord",
      { track_id: "host", word_index: 3, text: "Hello" },
      undefined,
    );
  });

  it("omits expected_text when it is null", async () => {
    await correctTranscriptWord("/tmp/ep", "host", 3, "Hello", null);
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "CorrectTranscriptWord",
      { track_id: "host", word_index: 3, text: "Hello" },
      undefined,
    );
  });
});

describe("correctTranscriptPhrase", () => {
  it("sends expected_text when provided", async () => {
    await correctTranscriptPhrase(
      "/tmp/ep",
      "host",
      3,
      5,
      "Hello there",
      "helo thar",
    );
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "CorrectTranscriptPhrase",
      {
        track_id: "host",
        start_word_index: 3,
        end_word_index: 5,
        text: "Hello there",
        expected_text: "helo thar",
      },
      undefined,
    );
  });

  it("omits expected_text when the argument is omitted or null", async () => {
    await correctTranscriptPhrase("/tmp/ep", "host", 3, 5, "Hello there");
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "CorrectTranscriptPhrase",
      {
        track_id: "host",
        start_word_index: 3,
        end_word_index: 5,
        text: "Hello there",
      },
      undefined,
    );

    await correctTranscriptPhrase("/tmp/ep", "host", 3, 5, "Hello there", null);
    expect(submitQueuedDocumentCommand).toHaveBeenLastCalledWith(
      "/tmp/ep",
      "CorrectTranscriptPhrase",
      {
        track_id: "host",
        start_word_index: 3,
        end_word_index: 5,
        text: "Hello there",
      },
      undefined,
    );
  });
});

describe("setTranscriptWordSuppressed", () => {
  it("sends expected_text when provided", async () => {
    await setTranscriptWordSuppressed("/tmp/ep", "host", 3, true, "hello");
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "SetTranscriptWordSuppressed",
      {
        track_id: "host",
        word_index: 3,
        suppressed: true,
        expected_text: "hello",
      },
      undefined,
    );
  });

  it("omits expected_text when the argument is omitted or null", async () => {
    await setTranscriptWordSuppressed("/tmp/ep", "host", 3, true);
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "SetTranscriptWordSuppressed",
      { track_id: "host", word_index: 3, suppressed: true },
      undefined,
    );

    await setTranscriptWordSuppressed("/tmp/ep", "host", 3, true, null);
    expect(submitQueuedDocumentCommand).toHaveBeenLastCalledWith(
      "/tmp/ep",
      "SetTranscriptWordSuppressed",
      { track_id: "host", word_index: 3, suppressed: true },
      undefined,
    );
  });
});

describe("word commands on a multi-take track (#1476)", () => {
  afterEach(() => vi.mocked(useDawStore.getState).mockReturnValue({} as never));

  const lane = (sourceId: string | null) => ({
    project: {
      transcript: {
        utterances: [
          {
            track_id: "host",
            words: [
              {
                word_index: 0,
                timing_target: {
                  track_id: "host",
                  source_id: sourceId,
                  word_index: 0,
                },
              },
            ],
          },
        ],
      },
    },
  });

  it("sends the recording the indexed words belong to", async () => {
    vi.mocked(useDawStore.getState).mockReturnValue(lane("take1") as never);
    await setTranscriptWordSuppressed(
      "/tmp/ep",
      "host",
      0,
      true,
      undefined,
      "take1",
    );
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "SetTranscriptWordSuppressed",
      { track_id: "host", source_id: "take1", word_index: 0, suppressed: true },
      undefined,
    );
  });

  it("omits source_id when the words carry none", async () => {
    vi.mocked(useDawStore.getState).mockReturnValue(lane(null) as never);
    await setTranscriptWordAutomatic("/tmp/ep", "host", 0);
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "SetTranscriptWordAutomatic",
      { track_id: "host", word_index: 0 },
      undefined,
    );
  });
});

describe("setTranscriptWordAutomatic", () => {
  it("sends expected_text when provided", async () => {
    await setTranscriptWordAutomatic("/tmp/ep", "host", 3, "hello");
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "SetTranscriptWordAutomatic",
      {
        track_id: "host",
        word_index: 3,
        expected_text: "hello",
      },
      undefined,
    );
  });

  it("omits expected_text when the argument is omitted or null", async () => {
    await setTranscriptWordAutomatic("/tmp/ep", "host", 3);
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "SetTranscriptWordAutomatic",
      { track_id: "host", word_index: 3 },
      undefined,
    );

    await setTranscriptWordAutomatic("/tmp/ep", "host", 3, null);
    expect(submitQueuedDocumentCommand).toHaveBeenLastCalledWith(
      "/tmp/ep",
      "SetTranscriptWordAutomatic",
      { track_id: "host", word_index: 3 },
      undefined,
    );
  });
});

describe("setTranscriptWordsIgnored", () => {
  it("sends expected_text when provided", async () => {
    await setTranscriptWordsIgnored(
      "/tmp/ep",
      "host",
      3,
      5,
      true,
      "hello there",
    );
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "SetTranscriptWordsIgnored",
      {
        track_id: "host",
        start_word_index: 3,
        end_word_index: 5,
        ignored: true,
        expected_text: "hello there",
      },
      undefined,
    );
  });

  it("omits expected_text when the argument is omitted or null", async () => {
    await setTranscriptWordsIgnored("/tmp/ep", "host", 3, 5, true);
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "SetTranscriptWordsIgnored",
      {
        track_id: "host",
        start_word_index: 3,
        end_word_index: 5,
        ignored: true,
      },
      undefined,
    );

    await setTranscriptWordsIgnored("/tmp/ep", "host", 3, 5, true, null);
    expect(submitQueuedDocumentCommand).toHaveBeenLastCalledWith(
      "/tmp/ep",
      "SetTranscriptWordsIgnored",
      {
        track_id: "host",
        start_word_index: 3,
        end_word_index: 5,
        ignored: true,
      },
      undefined,
    );
  });
});

describe("transcript correction 409 refresh (#746)", () => {
  beforeEach(() => {
    vi.mocked(loadDocumentState).mockReset();
    vi.mocked(loadDocumentState).mockResolvedValue({});
    vi.mocked(applyDocumentSnapshot).mockClear();
    vi.mocked(useDawStore.getState).mockReturnValue({
      projectPath: "/tmp/ep",
    } as unknown as ReturnType<typeof useDawStore.getState>);
    resetDocumentSeqForTests();
  });

  it.each([
    [
      "correctTranscriptWord",
      () => correctTranscriptWord("/tmp/ep", "host", 0, "Hi", "hello"),
    ],
    [
      "correctTranscriptPhrase",
      () =>
        correctTranscriptPhrase(
          "/tmp/ep",
          "host",
          0,
          1,
          "Hi there",
          "hello there",
        ),
    ],
  ])(
    "%s loads the host's current words into the store before rethrowing a 409",
    async (_name, send) => {
      const conflict = new ApiError("stale", null, 409);
      vi.mocked(submitQueuedDocumentCommand).mockRejectedValueOnce(conflict);
      const patch = { server_seq: 5, patch: { transcript: null } };
      vi.mocked(loadDocumentState).mockResolvedValueOnce(patch);
      await expect(send()).rejects.toBe(conflict);
      expect(loadDocumentState).toHaveBeenCalledWith("/tmp/ep", "full");
      expect(applyDocumentSnapshot).toHaveBeenCalledWith(patch, {
        scope: expect.objectContaining({ path: "/tmp/ep" }),
      });
    },
  );

  it("does not refresh on a non-409 failure", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockRejectedValueOnce(
      new ApiError("boom", null, 500),
    );
    await expect(
      correctTranscriptWord("/tmp/ep", "host", 0, "Hi", "hello"),
    ).rejects.toThrow("boom");
    expect(loadDocumentState).not.toHaveBeenCalled();
  });

  it("still rethrows the 409 when the refresh fails", async () => {
    const conflict = new ApiError("stale", null, 409);
    vi.mocked(submitQueuedDocumentCommand).mockRejectedValueOnce(conflict);
    vi.mocked(loadDocumentState).mockRejectedValueOnce(new Error("offline"));
    await expect(
      correctTranscriptWord("/tmp/ep", "host", 0, "Hi", "hello"),
    ).rejects.toBe(conflict);
    expect(applyDocumentSnapshot).not.toHaveBeenCalled();
  });

  it("does not apply the refresh when another project is open", async () => {
    vi.mocked(useDawStore.getState).mockReturnValue({
      projectPath: "/tmp/other",
    } as unknown as ReturnType<typeof useDawStore.getState>);
    vi.mocked(submitQueuedDocumentCommand).mockRejectedValueOnce(
      new ApiError("stale", null, 409),
    );
    await expect(
      correctTranscriptWord("/tmp/ep", "host", 0, "Hi", "hello"),
    ).rejects.toBeInstanceOf(ApiError);
    expect(applyDocumentSnapshot).not.toHaveBeenCalled();
  });

  it("passes the atomic snapshot at its real head even when a live update races it", async () => {
    const conflict = new ApiError("stale", null, 409);
    vi.mocked(submitQueuedDocumentCommand).mockRejectedValueOnce(conflict);
    const snapshot = { server_seq: 8, patch: { transcript: null } };
    vi.mocked(loadDocumentState).mockImplementationOnce(async () => {
      noteDocumentSeq(7);
      return snapshot;
    });
    await expect(
      correctTranscriptWord("/tmp/ep", "host", 0, "Hi", "hello"),
    ).rejects.toBe(conflict);
    expect(loadDocumentState).toHaveBeenCalledTimes(1);
    expect(applyDocumentSnapshot).toHaveBeenCalledWith(snapshot, {
      scope: expect.objectContaining({ path: "/tmp/ep" }),
    });
  });
});

const PENDING_BASELINE = {
  track_id: "host",
  type: "remove",
  timebase: "source",
  start: 2,
  end: 8,
};

describe("updatePendingEdit", () => {
  it("persists the complete captured baseline with exact suggestion endpoints", async () => {
    const expected = {
      track_id: "host",
      type: "remove",
      timebase: "source",
      start: 2.00025,
      end: 8.00075,
    };
    await updatePendingEdit(
      "/tmp/p.json",
      "pending/id",
      1.97525,
      8.03525,
      false,
      undefined,
      expected,
    );
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/p.json",
      "UpdatePendingEdit",
      {
        id: "pending/id",
        start: 1.97525,
        end: 8.03525,
        snap: false,
        expected,
      },
      undefined,
    );
  });

  it("sends revise with the overrides and no ids and forwards droppedChapterTitles", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
      ok: true,
      history_head_id: "h-revise",
      command: {
        type: "ApplySuggestedActions",
        payload: {
          result: {
            applied_count: 2,
            lowered_to_leave: 0,
            held: [],
            dropped_chapter_titles: ["Ad"],
            summary: 'Applied 1 leave, 1 cut. Removed chapter: "Ad".',
          },
        },
      },
    });
    const out = await applySuggestedActions(
      "/tmp/p.json",
      null,
      { a: "leave", b: "cut" },
      true,
    );
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/p.json",
      "ApplySuggestedActions",
      { overrides: { a: "leave", b: "cut" }, revise: true },
      undefined,
    );
    expect(out.droppedChapterTitles).toEqual(["Ad"]);
    expect(out.summary).toBe('Applied 1 leave, 1 cut. Removed chapter: "Ad".');
  });

  it("rejects a queued timing result without its durable command identity", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
      queued: true,
    });
    await expect(
      updatePendingEdit(
        "/tmp/p.json",
        "pending/id",
        2,
        8,
        true,
        undefined,
        PENDING_BASELINE,
      ),
    ).rejects.toThrow("missing its identity");
  });

  it("keeps queued timing outcomes explicit and saves accepted suggestion endpoints exactly", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
      queued: true,
      command_id: "timing-queued",
    });
    expect(
      await updatePendingEdit(
        "/tmp/p.json",
        "pending/id",
        1.97525,
        8.03525,
        false,
        undefined,
        PENDING_BASELINE,
      ),
    ).toEqual({ queued: true, commandId: "timing-queued" });
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/p.json",
      "UpdatePendingEdit",
      {
        id: "pending/id",
        start: 1.97525,
        end: 8.03525,
        snap: false,
        expected: PENDING_BASELINE,
      },
      undefined,
    );
    expect(
      await updatePendingEdit(
        "/tmp/p.json",
        "pending/id",
        2,
        8,
        true,
        undefined,
        PENDING_BASELINE,
      ),
    ).toEqual({ queued: false });
  });
});

describe("moveClips reply history", () => {
  const clips = [{ clip_id: "c1", timeline_start: 4, track_id: "host" }];
  it.each([
    ["own entry", { history_head_id: "move-own" }, "move-own"],
    ["queued", { queued: true, command_id: "queued-move" }, null],
    ["unchanged", { history_head_id: null }, null],
    ["absent", {}, null],
    ["malformed", { history_head_id: 42 }, null],
    ["empty", { history_head_id: "" }, null],
  ])("returns the eligible id for %s", async (_label, reply, expected) => {
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce(reply);
    const head = parseHistoryEntryId("seen-head");
    expect(await moveClips("/tmp/ep", clips, head)).toBe(expected);
    expect(submitQueuedDocumentCommand).toHaveBeenLastCalledWith(
      "/tmp/ep",
      "MoveClips",
      { clips, times_head_id: "seen-head" },
      undefined,
    );
  });
  it("does not reuse an entry on an idempotent retry", async () => {
    vi.mocked(submitQueuedDocumentCommand)
      .mockResolvedValueOnce({ history_head_id: "move-first" })
      .mockResolvedValueOnce({ command_id: "retry", idempotent: true });
    expect(await moveClips("/tmp/ep", clips, null)).toBe("move-first");
    expect(await moveClips("/tmp/ep", clips, null)).toBeNull();
  });
});

describe("clipFadeBaseline", () => {
  it("carries all four fade fields, a missing curve reading linear", () => {
    expect(
      clipFadeBaseline(clipRow({ fade_in_ms: 5, fade_out_ms: 7 })),
    ).toEqual({
      fade_in_ms: 5,
      fade_out_ms: 7,
      fade_in_curve: "linear",
      fade_out_curve: "linear",
    });
    expect(
      clipFadeBaseline(
        clipRow({ fade_in_curve: "s", fade_out_curve: "equal_power" }),
      ),
    ).toMatchObject({ fade_in_curve: "s", fade_out_curve: "equal_power" });
  });
});

describe("setClipFade curves", () => {
  it("adds a curve to the payload only when one is given", async () => {
    const expected = clipFadeBaseline(clipRow({ fade_out_curve: "s" }));
    await expect(setClipFade("/tmp/ep", "c1", 5, 6, expected)).resolves.toEqual(
      {
        queued: false,
        undo: null,
      },
    );
    expect(submitQueuedDocumentCommand).toHaveBeenLastCalledWith(
      "/tmp/ep",
      "SetClipFade",
      { clip_id: "c1", fade_in_ms: 5, fade_out_ms: 6, expected },
      undefined,
    );
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
      history_head_id: "fade",
    });
    await expect(
      setClipFade("/tmp/ep", "c1", 5, 6, expected, {
        fade_in_curve: "equal_power",
      }),
    ).resolves.toEqual({ queued: false, undo: "fade" });
    expect(submitQueuedDocumentCommand).toHaveBeenLastCalledWith(
      "/tmp/ep",
      "SetClipFade",
      {
        clip_id: "c1",
        fade_in_ms: 5,
        fade_out_ms: 6,
        fade_in_curve: "equal_power",
        expected,
      },
      undefined,
    );
  });
});

describe("setClipsFade", () => {
  it("sends every clip's target with its baseline and returns the entry", async () => {
    const expected = { fade_in_ms: 1, fade_out_ms: 2 };
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
      history_head_id: "fades",
    });
    expect(
      await setClipsFade("/tmp/ep", [
        { clip_id: "c1", fade_in_ms: 5, fade_out_ms: 2, expected },
      ]),
    ).toBe("fades");
    expect(submitQueuedDocumentCommand).toHaveBeenLastCalledWith(
      "/tmp/ep",
      "SetClipsFade",
      { fades: [{ clip_id: "c1", fade_in_ms: 5, fade_out_ms: 2, expected }] },
      undefined,
    );
  });
});

describe("setClipGain", () => {
  it("sends the target with a copy of its baseline and returns the entry", async () => {
    const expected = { gain_db: -3 };
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
      history_head_id: "gain",
    });
    expect(await setClipGain("/tmp/ep", "c1", 4.5, expected)).toBe("gain");
    expected.gain_db = 0;
    expect(submitQueuedDocumentCommand).toHaveBeenLastCalledWith(
      "/tmp/ep",
      "SetClipGain",
      { clip_id: "c1", gain_db: 4.5, expected: { gain_db: -3 } },
      undefined,
    );
  });
});

describe("setClipAutoReduction", () => {
  it("sends the target flag with a copy of its baseline and returns the entry", async () => {
    const expected = { auto_reduction: true };
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
      history_head_id: "auto-red",
    });
    expect(await setClipAutoReduction("/tmp/ep", "c1", false, expected)).toBe(
      "auto-red",
    );
    expected.auto_reduction = false;
    expect(submitQueuedDocumentCommand).toHaveBeenLastCalledWith(
      "/tmp/ep",
      "SetClipAutoReduction",
      {
        clip_id: "c1",
        auto_reduction: false,
        expected: { auto_reduction: true },
      },
      undefined,
    );
  });
});

describe("setClipsGain", () => {
  it("sends every clip's absolute target with its baseline in one command", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
      history_head_id: "gains",
    });
    expect(
      await setClipsGain("/tmp/ep", [
        { clip_id: "c1", gain_db: 2, expected: { gain_db: 0 } },
        { clip_id: "c2", gain_db: 2, expected: { gain_db: -1 } },
      ]),
    ).toBe("gains");
    expect(submitQueuedDocumentCommand).toHaveBeenLastCalledWith(
      "/tmp/ep",
      "SetClipsGain",
      {
        gains: [
          { clip_id: "c1", gain_db: 2, expected: { gain_db: 0 } },
          { clip_id: "c2", gain_db: 2, expected: { gain_db: -1 } },
        ],
      },
      undefined,
    );
  });
});

describe("approveEdits", () => {
  it("tells the queue only when the caller shows the Waive form", async () => {
    vi.mocked(submitQueuedDocumentCommand)
      .mockResolvedValueOnce({ queued: true })
      .mockResolvedValueOnce({ queued: true });
    await approveEdits("/tmp/ep", ["e1"]);
    expect(submitQueuedDocumentCommand).toHaveBeenLastCalledWith(
      "/tmp/ep",
      "ApproveEdits",
      { ids: ["e1"] },
      undefined,
    );
    await approveEdits("/tmp/ep", ["e1"], false, true);
    expect(submitQueuedDocumentCommand).toHaveBeenLastCalledWith(
      "/tmp/ep",
      "ApproveEdits",
      { ids: ["e1"] },
      { refineRecoveryInline: true },
    );
  });

  it("sends skip_unsure only when asked", async () => {
    vi.mocked(submitQueuedDocumentCommand)
      .mockResolvedValueOnce({ queued: true })
      .mockResolvedValueOnce({ queued: true });
    await approveEdits("/tmp/ep", ["e1", "e2"], true, true, {
      skipUnsure: true,
    });
    expect(submitQueuedDocumentCommand).toHaveBeenLastCalledWith(
      "/tmp/ep",
      "ApproveEdits",
      { ids: ["e1", "e2"], hold_blocked: true, skip_unsure: true },
      { refineRecoveryInline: true },
    );
    await approveEdits("/tmp/ep", ["e1"], true, true, undefined);
    expect(submitQueuedDocumentCommand).toHaveBeenLastCalledWith(
      "/tmp/ep",
      "ApproveEdits",
      { ids: ["e1"], hold_blocked: true },
      { refineRecoveryInline: true },
    );
  });
});

describe("session suggestion commands", () => {
  it("accepts with no take and no override by default", async () => {
    await acceptSessionSuggestionCommand("/tmp/ep", "ss-1");
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "AcceptSessionSuggestion",
      { suggestion_id: "ss-1", override_audio_checks: false },
      undefined,
    );
  });

  it("sends the chosen take and the override when given", async () => {
    await acceptSessionSuggestionCommand("/tmp/ep", "ss-1", {
      takeIndex: 0,
      overrideAudioChecks: true,
    });
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "AcceptSessionSuggestion",
      { suggestion_id: "ss-1", take_index: 0, override_audio_checks: true },
      undefined,
    );
  });

  it("skips and selects a take", async () => {
    await skipSessionSuggestionCommand("/tmp/ep", "ss-1");
    await selectSessionTakeCommand("/tmp/ep", "ss-1", 2);
    expect(submitQueuedDocumentCommand).toHaveBeenNthCalledWith(
      1,
      "/tmp/ep",
      "SkipSessionSuggestion",
      { suggestion_id: "ss-1" },
      undefined,
    );
    expect(submitQueuedDocumentCommand).toHaveBeenNthCalledWith(
      2,
      "/tmp/ep",
      "SelectSessionTake",
      { suggestion_id: "ss-1", take_index: 2 },
      undefined,
    );
  });
});

const DUCK_RESULT = {
  plan_token: "tok",
  depth_db: -18,
  dialogue_track_ids: ["host"],
  tracks: [
    {
      track_id: "m1",
      changed: true,
      regions: 3,
      points: 12,
      replaced_generated: 2,
      coarsened: true,
    },
    { track_id: "m2", changed: false },
    { nope: true },
  ],
};

describe("previewDucking", () => {
  beforeEach(() => {
    vi.mocked(postHostDocumentCommand).mockReset();
  });

  it("sends a dry run straight to the host, with no queue and no sequence", async () => {
    vi.mocked(postHostDocumentCommand).mockResolvedValue({
      ok: true,
      data: { command: { payload: { dry_run: true, result: DUCK_RESULT } } },
    });
    const plan = await previewDucking("/tmp/ep");
    const [path, body] = vi.mocked(postHostDocumentCommand).mock.calls[0] ?? [];
    expect(path).toBe("/tmp/ep");
    expect(body).toMatchObject({ type: "ApplyDucking" });
    expect(body?.payload).toEqual({ dry_run: true, include_points: false });
    expect(body).not.toHaveProperty("client_seq");
    expect(typeof body?.client_id).toBe("string");
    expect(typeof body?.command_id).toBe("string");
    expect(submitQueuedDocumentCommand).not.toHaveBeenCalled();
    expect(plan).toEqual({
      planToken: "tok",
      depthDb: -18,
      tracks: [
        {
          trackId: "m1",
          changed: true,
          replacedEarlierDips: 2,
          simplified: true,
        },
        {
          trackId: "m2",
          changed: false,
          replacedEarlierDips: 0,
          simplified: false,
        },
      ],
    });
  });

  it("throws the host's refusal with its code", async () => {
    const failure = new ApiError("No music", "ducking_no_targets", 400);
    vi.mocked(postHostDocumentCommand).mockResolvedValue({
      ok: false,
      status: 400,
      failure,
    });
    await expect(previewDucking("/tmp/ep")).rejects.toBe(failure);
  });

  it("refuses a reply with no plan", async () => {
    vi.mocked(postHostDocumentCommand).mockResolvedValue({
      ok: true,
      data: {},
    });
    await expect(previewDucking("/tmp/ep")).rejects.toThrow(
      "The ducking reply is missing its plan.",
    );
  });
});

describe("applyDuckingCommand", () => {
  it("sends the plan token it was given and reads the entry the host left", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
      history_head_id: "hist_9",
      command: { payload: { result: { ...DUCK_RESULT, applied: true } } },
    });
    const outcome = await applyDuckingCommand("/tmp/ep", "tok");
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "ApplyDucking",
      { expected_plan_token: "tok" },
      undefined,
    );
    expect(outcome).toMatchObject({
      applied: true,
      queued: false,
      historyHead: "hist_9",
      planToken: "tok",
    });
  });

  it("sends an empty payload without a token, and reads a no-op as not applied", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
      history_head_id: null,
      command: { payload: { result: { ...DUCK_RESULT, applied: false } } },
    });
    const outcome = await applyDuckingCommand("/tmp/ep");
    expect(submitQueuedDocumentCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "ApplyDucking",
      {},
      undefined,
    );
    expect(outcome).toMatchObject({ applied: false, historyHead: null });
  });

  it("reports a queued send without a plan or an entry to undo", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
      queued: true,
    });
    expect(await applyDuckingCommand("/tmp/ep", "tok")).toEqual({
      planToken: "tok",
      depthDb: 0,
      tracks: [],
      applied: false,
      historyHead: null,
      queued: true,
    });
  });
});

describe("ripple clip chapter receipt", () => {
  const fresh = () => ({
    ok: true,
    type: "Applied",
    history_head_id: "h1",
    command: {
      type: "DeleteClip",
      payload: {
        result: {
          operation: "ripple_delete_clips",
          mode: "ripple",
          dropped_chapter_titles: ["A, B", "A, B", ""],
        },
      },
    },
  });
  it("returns the fresh applied receipt with its own Undo", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce(fresh());
    expect(await rippleDeleteClips("/ep", ["c"])).toEqual({
      undo: "h1",
      droppedChapterTitles: ["A, B", "A, B", ""],
    });
  });
  it.each([
    { queued: true },
    { idempotent: true },
    { dry_run: true },
    { ok: false },
    { type: "Proposed" },
    { history_head_id: null },
    { needs_confirmation: true },
    { unchanged: true },
    {
      command: {
        type: "Other",
        payload: {
          result: {
            operation: "ripple_delete_clips",
            mode: "ripple",
            dropped_chapter_titles: ["A"],
          },
        },
      },
    },
    {
      command: {
        type: "DeleteClip",
        payload: {
          result: {
            operation: "ripple_delete_clips",
            mode: "ripple",
            status: "unchanged",
            dropped_chapter_titles: ["A"],
          },
        },
      },
    },
    {
      command: {
        type: "DeleteClip",
        payload: {
          result: {
            operation: "ripple_delete_clips",
            mode: "ripple",
            needs_confirmation: {},
            dropped_chapter_titles: ["A"],
          },
        },
      },
    },
    { command: { type: "DeleteClip", payload: {} } },
    {
      command: {
        type: "DeleteClip",
        payload: {
          result: {
            operation: "ripple_delete_clips",
            mode: "ripple",
            dropped_chapter_titles: [],
          },
        },
      },
    },
    {
      command: {
        type: "DeleteClip",
        payload: {
          result: {
            operation: "ripple_delete_clips",
            mode: "ripple",
            dropped_chapter_titles: ["A", 1],
          },
        },
      },
    },
    {
      command: {
        type: "DeleteClip",
        payload: {
          result: {
            operation: "ripple_delete_clips",
            mode: "gap",
            dropped_chapter_titles: ["A"],
          },
        },
      },
    },
  ])(
    "does not report an unconfirmed or malformed receipt %#",
    async (override) => {
      vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce({
        ...fresh(),
        ...override,
      });
      const result = await rippleDeleteClips("/ep", ["c"]);
      expect(result.droppedChapterTitles).toEqual([]);
      expect(result.undo).toBe(override.history_head_id === null ? null : "h1");
    },
  );
});

describe("approving a held de-bleed", () => {
  const release = vi.fn();
  afterEach(() => vi.clearAllMocks());
  const reply = (code: string) => ({
    review_result: {
      count: 0,
      held: [{ id: "cmd_1", label: "Remove bleed", reason: "r", code }],
    },
  });

  beforeEach(() => {
    vi.mocked(holdMixForApproval).mockReturnValue(release);
    vi.mocked(useDawStore.getState).mockReturnValue({
      project: {
        pending_edits: [{ id: "cmd_1", command_type: "DebleedTracks" }],
      },
    } as never);
  });

  it("holds the mix rebuild until the started job is shown", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce(
      reply("running"),
    );
    vi.mocked(followHeldRun).mockImplementationOnce(async () => {
      expect(release).not.toHaveBeenCalled();
    });
    await approveEdits("/tmp/ep", ["cmd_1"]);
    expect(followHeldRun).toHaveBeenCalledWith("/tmp/ep", ["cmd_1"]);
    expect(release).toHaveBeenCalledTimes(1);
  });

  it("releases the hold when the approval fails", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockRejectedValueOnce(
      new Error("offline"),
    );
    await expect(approveEdits("/tmp/ep", ["cmd_1"])).rejects.toThrow("offline");
    expect(release).toHaveBeenCalledTimes(1);
  });

  it("follows no job when the server refused to start one", async () => {
    vi.mocked(submitQueuedDocumentCommand).mockResolvedValueOnce(
      reply("job_slot_busy"),
    );
    await approveEdits("/tmp/ep", ["cmd_1"]);
    expect(followHeldRun).not.toHaveBeenCalled();
  });
});
