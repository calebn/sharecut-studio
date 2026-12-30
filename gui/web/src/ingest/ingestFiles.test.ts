import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { refreshDocumentProject } from "../document/applyDocumentUpdate";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { answerQuestions } from "../test/ask";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { ApiError } from "../utils/apiError";
import { ingestFiles, ingestIntoNewProject } from "./ingestFiles";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    cancelStagedMediaBatch: vi.fn(),
    importMediaBatchCommand: vi.fn(),
    uploadMediaFile: vi.fn(),
  };
});

vi.mock("../document/applyDocumentUpdate", () => ({
  refreshDocumentProject: vi.fn(),
}));

const uploadMock = vi.mocked(api.uploadMediaFile);
const batchCommitMock = vi.mocked(api.importMediaBatchCommand);
const cancelBatchMock = vi.mocked(api.cancelStagedMediaBatch);
const refreshMock = vi.mocked(refreshDocumentProject);

function stagedResponse(
  file: File,
  opts?: api.UploadMediaOptions | ((fraction: number) => void),
  index = 1,
): api.MediaUploadResult {
  const batchId =
    typeof opts === "object" && opts?.batchId ? opts.batchId : "deadbeef0001";
  const itemId = `aabbccdd000${index}`;
  return {
    complete: true,
    upload_id: itemId,
    stage_id: `${batchId}/${itemId}`,
    filename: file.name,
    bytes: file.size,
    duration_sec: 1.5,
  };
}

describe("ingestFiles", () => {
  beforeEach(() => {
    uploadMock.mockReset();
    batchCommitMock.mockReset();
    cancelBatchMock.mockReset();
    refreshMock.mockReset();
    cancelBatchMock.mockResolvedValue({
      cancelled: true,
      batch_id: "deadbeef0001",
    });
    batchCommitMock.mockResolvedValue({});
    useDawStore.setState({
      projectPath: "/tmp/test/episode.sharecut",
      project: minimalProject(),
      ingestBusy: false,
      ingestFileCount: 0,
      statusAnnouncement: "",
      feedbackToast: null,
    });
  });

  it("announces the failure, cancels staging, and never commits instead of stalling on 'Importing…'", async () => {
    uploadMock.mockRejectedValue(new Error("unsupported audio format"));
    const file = new File(["not audio"], "corrupt.wav", {
      type: "audio/wav",
    });

    await expect(ingestFiles([file], { kind: "new" })).resolves.toBeUndefined();

    expect(batchCommitMock).not.toHaveBeenCalled();
    expect(cancelBatchMock).toHaveBeenCalledOnce();
    const s = useDawStore.getState();
    expect(s.statusAnnouncement).toBe(
      "Import failed: unsupported audio format",
    );
    expect(s.ingestBusy).toBe(false);
  });

  it("refuses a non-audio file before any upload or commit exists", async () => {
    const file = new File(["hello"], "notes.txt", { type: "text/plain" });

    await ingestFiles([file], { kind: "new" });

    expect(batchCommitMock).not.toHaveBeenCalled();
    expect(uploadMock).not.toHaveBeenCalled();
    expect(cancelBatchMock).not.toHaveBeenCalled();
    expect(refreshMock).not.toHaveBeenCalled();
    const s = useDawStore.getState();
    expect(s.statusAnnouncement).toBe(
      "notes.txt is not an audio file. WAV, MP3, M4A, AAC, FLAC, AIFF, OGG and Opus work.",
    );
    expect(s.ingestBusy).toBe(false);
  });

  it("still imports the audio picked in the same batch as a non-audio file via one ImportMediaBatch", async () => {
    uploadMock.mockImplementation(async (_path, file, opts) =>
      stagedResponse(file, opts),
    );
    batchCommitMock.mockResolvedValue({ history_head_id: "e-good" });
    refreshMock.mockResolvedValue(minimalProject());
    const good = new File(["RIFF...."], "good.wav", { type: "audio/wav" });
    const bad = new File(["hello"], "notes.txt", { type: "text/plain" });

    await ingestFiles([bad, good], { kind: "new" });

    expect(uploadMock).toHaveBeenCalledTimes(1);
    expect(batchCommitMock).toHaveBeenCalledTimes(1);
    const [path, payload, opts] = batchCommitMock.mock.calls[0]!;
    expect(path).toBe("/tmp/test/episode.sharecut");
    expect(payload.items).toEqual([
      expect.objectContaining({
        track_id: "good",
        label: "good",
        replace_existing: false,
      }),
    ]);
    expect(opts?.commandId).toMatch(/^[a-zA-Z0-9_-]{8,}$/);
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      undo: "e-good",
    });
    const line = useDawStore.getState().statusAnnouncement ?? "";
    expect(line).toMatch(/^Added /);
    expect(line).toContain("notes.txt is not an audio file.");
  });

  it("keeps the failure line when a mixed batch's audio file is refused by the server", async () => {
    uploadMock.mockRejectedValue(new Error("unsupported audio format"));
    refreshMock.mockResolvedValue(minimalProject());
    const good = new File(["RIFF...."], "good.wav", { type: "audio/wav" });
    const bad = new File(["hello"], "notes.txt", { type: "text/plain" });

    await ingestFiles([bad, good], { kind: "new" });

    expect(batchCommitMock).not.toHaveBeenCalled();
    expect(cancelBatchMock).toHaveBeenCalledOnce();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Import failed: unsupported audio format — notes.txt is not an audio file. WAV, MP3, M4A, AAC, FLAC, AIFF, OGG and Opus work.",
    );
  });

  it("sends a video to Cameras, where its sound comes in with it", async () => {
    const store = useDawStore.getState();
    store.setProgramSession(emptyProgramSession("/tmp/test/episode.sharecut"));
    const ava = new File(["a"], "Ava.mp4", { type: "video/mp4" });
    const ben = new File(["b"], "Ben.MOV", { type: "" });
    await ingestFiles([ava], { kind: "new" });
    expect(batchCommitMock).not.toHaveBeenCalled();
    const toast = useDawStore.getState().feedbackToast;
    expect(toast?.message).toBe(
      "Ava.mp4 is a video. Add it in Video, Cameras, and its sound comes with it.",
    );
    expect(toast?.action?.label).toBe("Open Cameras");
    void toast?.action?.run();
    expect(useDawStore.getState().programSession).toMatchObject({
      studioOpen: true,
      studioIntent: { tab: "cameras" },
    });

    const notes = new File(["c"], "notes.txt", { type: "text/plain" });
    await ingestFiles([ava, ben, notes], { kind: "new" });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "2 of those files are videos. Add them in Video, Cameras, and their sound comes with them. notes.txt is not an audio file. WAV, MP3, M4A, AAC, FLAC, AIFF, OGG and Opus work.",
    );

    // Without cameras on this computer only its sound file is of use.
    store.setProgramSession(null);
    await ingestFiles([ava], { kind: "new" });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Ava.mp4 is a video, and ShareCut needs the sound file. For a Zoom recording, that's the M4A in the same folder.",
    );
    expect(useDawStore.getState().feedbackToast?.action).toBeNull();
  });

  it("refuses a sound file the host can't take before it uploads anything", async () => {
    const memo = new File(["a"], "memo.amr", { type: "audio/amr" });
    await ingestFiles([memo], { kind: "new" });
    expect(uploadMock).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "memo.amr is a kind of audio file that ShareCut can't open. Save it as WAV, MP3 or M4A, then import that.",
    );
  });

  it("says how many of several non-audio files were refused", async () => {
    const a = new File(["a"], "a.txt", { type: "text/plain" });
    const b = new File(["b"], "b.pdf", { type: "application/pdf" });

    await ingestFiles([a, b], { kind: "new" });

    expect(useDawStore.getState().statusAnnouncement).toBe(
      "2 of those files are not audio. WAV, MP3, M4A, AAC, FLAC, AIFF, OGG and Opus work.",
    );
    expect(batchCommitMock).not.toHaveBeenCalled();
  });

  it("aborts an invalid middle file, cancels staged batch, and never commits partial tracks", async () => {
    let idx = 0;
    uploadMock.mockImplementation(async (_path, file, opts) => {
      idx += 1;
      if (file.name === "corrupt.wav") {
        throw new Error("not a playable audio file");
      }
      return stagedResponse(file, opts, idx);
    });
    refreshMock.mockResolvedValue(minimalProject());

    await ingestFiles(
      [
        new File(["a"], "good1.wav", { type: "audio/wav" }),
        new File(["bad"], "corrupt.wav", { type: "audio/wav" }),
        new File(["c"], "good2.wav", { type: "audio/wav" }),
      ],
      { kind: "new" },
    );

    expect(uploadMock).toHaveBeenCalledTimes(2);
    expect(batchCommitMock).not.toHaveBeenCalled();
    expect(cancelBatchMock).toHaveBeenCalledOnce();
    expect(refreshMock).toHaveBeenCalledWith("/tmp/test/episode.sharecut");
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Import failed: not a playable audio file",
    );
  });

  it("announces non-Error failures without crashing", async () => {
    uploadMock.mockRejectedValue("network gone");
    const file = new File(["not audio"], "corrupt.wav", {
      type: "audio/wav",
    });

    await expect(ingestFiles([file], { kind: "new" })).resolves.toBeUndefined();

    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Import failed: network gone",
    );
  });

  it("announces success with 1-step Undo and clears busy state when the import works", async () => {
    uploadMock.mockImplementation(async (_path, file, opts) =>
      stagedResponse(file, opts),
    );
    batchCommitMock.mockResolvedValue({ history_head_id: "e-new-1" });
    refreshMock.mockResolvedValue(minimalProject());
    const file = new File(["RIFF...."], "good.wav", { type: "audio/wav" });

    await ingestFiles([file], { kind: "new" });

    const s = useDawStore.getState();
    expect(s.statusAnnouncement).toMatch(/^Added good/);
    expect(s.feedbackToast).toMatchObject({ undo: "e-new-1" });
    expect(s.selection).toEqual({ kind: "track", trackId: "good" });
    expect(s.ingestBusy).toBe(false);
  });

  it("says when a file looks cut off, here and for Home", async () => {
    uploadMock.mockImplementation(async (_path, file, opts) => ({
      ...stagedResponse(file, opts),
      duration_sec: 125,
      cut_off:
        file.name === "whole.wav" ? null : { sec: 1440, whole_sec: 3600 },
    }));
    refreshMock.mockResolvedValue(minimalProject());
    const half = new File(["RIFF"], "half.wav");
    const line =
      "half.wav looks cut off: it has 24:00 of 60:00. If you have a whole copy, import that instead.";

    await ingestFiles([half], { kind: "new" });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      `Added half — ${line}`,
    );

    const whole = new File(["RIFF"], "whole.wav");
    expect(await ingestIntoNewProject("/p", [whole, half])).toEqual({
      added: 2,
      fileNotes: line,
    });
    expect(await ingestIntoNewProject("/p", [whole])).toEqual({ added: 1 });
  });

  it("says when a file came in as one side, after what was cut off", async () => {
    uploadMock.mockImplementation(async (_path, file, opts) => ({
      ...stagedResponse(file, opts),
      one_side: file.name !== "half.wav",
      cut_off: file.name === "half.wav" ? { sec: 60, whole_sec: 120 } : null,
    }));
    refreshMock.mockResolvedValue(minimalProject());
    const files = ["half.wav", "ava.wav", "ben.wav"].map(
      (name) => new File(["RIFF"], name),
    );

    await ingestFiles([files[1]!], { kind: "new" });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Added ava — The two sides of ava.wav canceled each other out, so the voice was gone on one speaker. ShareCut kept one side, so it is mono now.",
    );

    expect((await ingestIntoNewProject("/p", files)).fileNotes).toBe(
      "half.wav looks cut off: it has 1:00 of 2:00. If you have a whole copy, import that instead. The two sides of 2 of those files, such as ava.wav, canceled each other out, so the voice was gone on one speaker. ShareCut kept one side, so they are mono now.",
    );
  });

  it("takes its files off the host again when the import is refused, not when the answer is lost", async () => {
    uploadMock.mockImplementation(async (_path, file, opts) =>
      stagedResponse(file, opts),
    );
    refreshMock.mockResolvedValue(minimalProject());
    const file = new File(["RIFF"], "a.wav");
    const cancelled = async (error: Error) => {
      cancelBatchMock.mockClear();
      batchCommitMock.mockRejectedValue(error);
      await ingestFiles([file], { kind: "new" });
      const here = cancelBatchMock.mock.calls.length;
      await ingestIntoNewProject("/p", [file]);
      return [here, cancelBatchMock.mock.calls.length - here];
    };
    expect(await cancelled(new ApiError("full", "x", 507))).toEqual([1, 1]);
    expect(await cancelled(new ApiError("no", "x", 409))).toEqual([1, 1]);
    expect(await cancelled(new ApiError("late", null, 504))).toEqual([0, 0]);
    expect(await cancelled(new TypeError("Failed to fetch"))).toEqual([0, 0]);
  });

  it("preserves unique track selection when importing duplicate filenames on host new-file picker", async () => {
    useDawStore.setState({
      project: minimalProject({
        tracks: [sampleTrack({ id: "take", label: "Take" })],
      }),
    });
    let idx = 0;
    uploadMock.mockImplementation(async (_path, file, opts) =>
      stagedResponse(file, opts, ++idx),
    );
    batchCommitMock.mockResolvedValue({
      history_head_id: "e-dup",
      command: {
        payload: {
          result: { focus_track_id: "take_3", replaced_track_id: null },
        },
      },
    });
    refreshMock.mockResolvedValue(minimalProject());

    await ingestFiles(
      [new File(["a"], "take.wav"), new File(["b"], "take.wav")],
      { kind: "new" },
    );

    const payload = batchCommitMock.mock.calls[0]![1];
    expect(payload.items.map((item) => item.track_id)).toEqual([
      "take_2",
      "take_3",
    ]);
    expect(useDawStore.getState().selection).toEqual({
      kind: "track",
      trackId: "take_3",
    });
  });

  it("cancels during staging via the toast Cancel action without committing", async () => {
    let capturedSignal: AbortSignal | undefined;
    uploadMock.mockImplementation(
      (_path, _file, opts) =>
        new Promise((_resolve, reject) => {
          const signal = typeof opts === "object" ? opts.signal : undefined;
          capturedSignal = signal;
          signal?.addEventListener("abort", () => {
            reject(new DOMException("Upload aborted", "AbortError"));
          });
        }),
    );

    const pending = ingestFiles(
      [new File(["a"], "a.wav"), new File(["b"], "b.wav")],
      { kind: "new" },
    );
    await Promise.resolve();

    const cancelAction = useDawStore.getState().feedbackToast?.action;
    expect(cancelAction?.label).toBe("Cancel");
    await cancelAction?.run();
    await pending;

    expect(capturedSignal?.aborted).toBe(true);
    expect(cancelBatchMock).toHaveBeenCalledOnce();
    expect(batchCommitMock).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toBe("Import cancelled.");
    expect(useDawStore.getState().ingestBusy).toBe(false);
  });

  it("ignores a late Cancel click once ImportMediaBatch commit has started", async () => {
    let releaseCommit!: (value: Record<string, unknown>) => void;
    let savedCancelAction: (() => void | Promise<void>) | undefined;
    uploadMock.mockImplementation(async (_path, file, opts) => {
      savedCancelAction = () =>
        useDawStore.getState().feedbackToast?.action?.run();
      return stagedResponse(file, opts);
    });
    batchCommitMock.mockImplementation(
      () =>
        new Promise((resolve) => {
          releaseCommit = resolve;
        }),
    );
    refreshMock.mockResolvedValue(minimalProject());

    const pending = ingestFiles([new File(["a"], "a.wav")], { kind: "new" });
    await vi.waitFor(() => expect(batchCommitMock).toHaveBeenCalledOnce());

    // Invoking the stale cancel handle after commit started must NOT mark it cancelled
    await savedCancelAction?.();
    releaseCommit({ history_head_id: "e-committed" });
    await pending;

    expect(cancelBatchMock).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toMatch(/^Added a/);
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      undo: "e-committed",
    });
  });

  describe("the import status line and progress", () => {
    beforeEach(() => {
      refreshMock.mockResolvedValue(minimalProject());
    });

    async function importingLines(files: File[]): Promise<string[]> {
      const lines: string[] = [];
      const unsubscribe = useDawStore.subscribe((s) => {
        const line = s.statusAnnouncement ?? "";
        if (line.startsWith("Importing") && lines.at(-1) !== line) {
          lines.push(line);
        }
      });
      let idx = 0;
      uploadMock.mockImplementation(async (_path, file, opts) => {
        if (typeof opts === "object" && opts.onProgress) {
          opts.onProgress(0.5);
          opts.onProgress(1);
        }
        return stagedResponse(file, opts, ++idx);
      });
      try {
        await ingestFiles(files, { kind: "new" });
      } finally {
        unsubscribe();
      }
      return lines;
    }

    it("says '1 file' and reports chunk progress for one file", async () => {
      const lines = await importingLines([new File(["RIFF"], "a.wav")]);
      expect(lines[0]).toBe("Importing 1 file…");
      expect(lines).toContain("Importing 1 file · 50%");
    });

    it("says '2 files' and reports byte-weighted progress across files", async () => {
      const lines = await importingLines([
        new File(["RIFF"], "a.wav"),
        new File(["RIFF"], "b.wav"),
      ]);
      expect(lines[0]).toBe("Importing 2 files…");
      expect(lines).toContain("Importing 2 files · 50%");
    });

    it("keeps the refused-file suffix after the count", async () => {
      const lines = await importingLines([
        new File(["RIFF"], "a.wav"),
        new File(["hello"], "notes.txt", { type: "text/plain" }),
      ]);
      expect(lines[0]).toMatch(/^Importing 1 file… — /);
      expect(lines[0]).toContain("notes.txt is not an audio file.");
    });
  });

  it("stays busy until the last of two overlapping imports settles", async () => {
    let release: () => void = () => undefined;
    uploadMock.mockImplementationOnce(
      (_path, file, opts) =>
        new Promise(
          (resolve) => (release = () => resolve(stagedResponse(file, opts, 1))),
        ),
    );
    uploadMock.mockImplementationOnce(async (_path, file, opts) =>
      stagedResponse(file, opts, 2),
    );
    refreshMock.mockResolvedValue(minimalProject());
    const slow = ingestFiles([new File(["a"], "a.wav")], { kind: "new" });
    await ingestFiles([new File(["b"], "b.wav")], { kind: "new" });
    expect(useDawStore.getState().ingestBusy).toBe(true);
    expect(useDawStore.getState().ingestFileCount).toBe(1);
    release();
    await slow;
    expect(useDawStore.getState().ingestBusy).toBe(false);
    expect(useDawStore.getState().ingestFileCount).toBe(0);
  });

  describe("onto a track that already has audio", () => {
    const file = new File(["RIFF...."], "take2.wav", { type: "audio/wav" });

    beforeEach(() => {
      useDawStore.setState({
        project: minimalProject({
          tracks: [sampleTrack({ id: "guest", label: "Guest" })],
        }),
      });
    });

    it("replaces it without asking via one ImportMediaBatch, and offers Undo for the swap", async () => {
      const { asked } = answerQuestions(true);
      uploadMock.mockImplementation(async (_path, f, opts) =>
        stagedResponse(f, opts),
      );
      refreshMock.mockResolvedValue(minimalProject());
      batchCommitMock.mockResolvedValueOnce({
        history_head_id: "e-swap",
      });
      await ingestFiles([file], { kind: "track", id: "guest" });
      expect(asked).toEqual([]);
      expect(uploadMock).toHaveBeenCalledOnce();
      expect(batchCommitMock).toHaveBeenCalledOnce();
      expect(batchCommitMock.mock.calls[0]![1].items).toEqual([
        expect.objectContaining({
          track_id: "guest",
          replace_existing: true,
        }),
      ]);
      expect(useDawStore.getState().feedbackToast).toMatchObject({
        undo: "e-swap",
      });
      expect(useDawStore.getState().statusAnnouncement).toMatch(
        /^Replaced Guest/,
      );
    });

    it("says which camera has to be synced again, with a way there", async () => {
      uploadMock.mockImplementation(async (_path, f, opts) =>
        stagedResponse(f, opts),
      );
      refreshMock.mockResolvedValue(minimalProject());
      batchCommitMock.mockResolvedValueOnce({
        history_head_id: "e-swap",
        command: {
          payload: {
            result: {
              focus_track_id: "guest",
              tracks: [{ track_id: "guest", cameras_to_sync: ["Wide"] }],
            },
          },
        },
      });
      const patchProgramSession = vi.fn();
      useDawStore.setState({
        programSession: emptyProgramSession("/tmp/test/episode.sharecut"),
        patchProgramSession,
      });
      await ingestFiles([new File(["a"], "other.wav")], {
        kind: "track",
        id: "guest",
      });
      const toast = useDawStore.getState().feedbackToast;
      expect(useDawStore.getState().statusAnnouncement).toMatch(
        /^Replaced Guest.*[^.]\. Wide isn't in sync any more\. Sync it in Video, Cameras\.$/,
      );
      expect(toast).toMatchObject({
        undo: "e-swap",
        action: { label: "Open Cameras" },
      });
      void toast?.action?.run();
      expect(patchProgramSession).toHaveBeenCalledWith(
        expect.objectContaining({
          studioIntent: { tab: "cameras", shotId: null, cameraId: null },
        }),
      );
    });

    it("keeps same-track replacements in drop order when the later upload is ready first", async () => {
      let finishFirst!: (value: api.MediaUploadResult) => void;
      let finishSecond!: (value: api.MediaUploadResult) => void;
      const firstUpload = new Promise<api.MediaUploadResult>((resolve) => {
        finishFirst = resolve;
      });
      const secondUpload = new Promise<api.MediaUploadResult>((resolve) => {
        finishSecond = resolve;
      });
      uploadMock
        .mockImplementationOnce(() => firstUpload)
        .mockImplementationOnce(() => secondUpload);
      const applied: string[] = [];
      batchCommitMock.mockImplementation(async (_path, payload) => {
        const sid = payload.items[0]!.stage_id;
        applied.push(sid);
        return {
          history_head_id: sid.endsWith("0001") ? "e-earlier" : "e-later",
        };
      });
      refreshMock.mockResolvedValue(minimalProject());
      const first = ingestFiles([new File(["a"], "earlier.wav")], {
        kind: "track",
        id: "guest",
      });
      const second = ingestFiles([new File(["b"], "later.wav")], {
        kind: "track",
        id: "guest",
      });
      finishSecond({
        complete: true,
        stage_id: "deadbeef0002/aabbccdd0002",
      });
      await secondUpload;
      await Promise.resolve();
      const appliedBeforeFirstFinished = [...applied];
      const busyWhileWaiting = useDawStore.getState().ingestBusy;
      finishFirst({
        complete: true,
        stage_id: "deadbeef0001/aabbccdd0001",
      });
      await Promise.all([first, second]);
      expect(appliedBeforeFirstFinished).toEqual([]);
      expect(busyWhileWaiting).toBe(true);
      expect(applied).toEqual([
        "deadbeef0001/aabbccdd0001",
        "deadbeef0002/aabbccdd0002",
      ]);
      expect(useDawStore.getState().feedbackToast).toMatchObject({
        undo: "e-later",
      });
      expect(useDawStore.getState().ingestBusy).toBe(false);
    });

    it("waits for the earlier refresh and result before starting the next replacement", async () => {
      let releaseRefresh!: (project: ReturnType<typeof minimalProject>) => void;
      let refreshStarted!: () => void;
      const firstRefreshStarted = new Promise<void>((resolve) => {
        refreshStarted = resolve;
      });
      refreshMock
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              releaseRefresh = resolve;
              refreshStarted();
            }),
        )
        .mockResolvedValue(minimalProject());
      let idx = 0;
      uploadMock.mockImplementation(async (_path, f, opts) =>
        stagedResponse(f, opts, ++idx),
      );
      const events: string[] = [];
      const undoHeads: Array<string | null | undefined> = [];
      const announce = useDawStore.getState().announceStatus;
      useDawStore.setState({
        announceStatus: (message, options) => {
          events.push(message);
          if (options?.undo) undoHeads.push(options.undo);
          announce(message, options);
        },
      });
      batchCommitMock
        .mockResolvedValueOnce({ history_head_id: "e-first" })
        .mockResolvedValueOnce({ history_head_id: "e-second" });

      const first = ingestFiles([new File(["a"], "first.wav")], {
        kind: "track",
        id: "guest",
      });
      const second = ingestFiles([new File(["b"], "second.wav")], {
        kind: "track",
        id: "guest",
      });
      await firstRefreshStarted;
      const uploadsWhileRefreshHeld = uploadMock.mock.calls.length;
      const countWhileRefreshHeld = useDawStore.getState().ingestFileCount;

      releaseRefresh(minimalProject());
      await Promise.all([first, second]);

      expect(uploadsWhileRefreshHeld).toBe(1);
      expect(countWhileRefreshHeld).toBe(2);
      const results = events.filter((message) =>
        message.startsWith("Replaced Guest"),
      );
      expect(results).toHaveLength(2);
      expect(undoHeads).toEqual(["e-first", "e-second"]);
      expect(useDawStore.getState().feedbackToast).toMatchObject({
        undo: "e-second",
      });
      expect(useDawStore.getState().ingestBusy).toBe(false);
    });

    it("uses the media state when each queued replacement starts for Undo", async () => {
      useDawStore.setState({
        project: minimalProject({
          tracks: [
            sampleTrack({ id: "guest", label: "Guest", media_path: null }),
          ],
        }),
      });
      let release!: () => void;
      let started!: () => void;
      const refreshing = new Promise<void>((resolve) => {
        started = resolve;
      });
      refreshMock
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              release = () => {
                const project = minimalProject({
                  tracks: [
                    sampleTrack({
                      id: "guest",
                      label: "Guest",
                      media_path: "media/first.wav",
                    }),
                  ],
                });
                useDawStore.setState({ project });
                resolve(project);
              };
              started();
            }),
        )
        .mockResolvedValue(minimalProject());
      uploadMock.mockImplementation(async (_path, f, opts) =>
        stagedResponse(f, opts),
      );
      batchCommitMock
        .mockResolvedValueOnce({ history_head_id: "e-first" })
        .mockResolvedValueOnce({ history_head_id: "e-second" });
      const first = ingestFiles([new File(["a"], "first.wav")], {
        kind: "track",
        id: "guest",
      });
      const second = ingestFiles([new File(["b"], "second.wav")], {
        kind: "track",
        id: "guest",
      });
      await refreshing;
      release();
      await Promise.all([first, second]);
      expect(useDawStore.getState().statusAnnouncement).toMatch(
        /^Replaced Guest/,
      );
      expect(useDawStore.getState().feedbackToast?.undo).toBe("e-second");
    });

    it("retains replacement Undo when the earlier swap landed but both refreshes failed", async () => {
      useDawStore.setState({
        project: minimalProject({
          tracks: [
            sampleTrack({ id: "guest", label: "Guest", media_path: null }),
          ],
        }),
      });
      uploadMock.mockImplementation(async (_path, f, opts) =>
        stagedResponse(f, opts),
      );
      batchCommitMock
        .mockResolvedValueOnce({ history_head_id: "e-first" })
        .mockResolvedValueOnce({ history_head_id: "e-second" });
      refreshMock
        .mockRejectedValueOnce(new Error("refresh failed"))
        .mockRejectedValueOnce(new Error("recovery failed"))
        .mockResolvedValueOnce(minimalProject());
      await Promise.all([
        ingestFiles([new File(["a"], "first.wav")], {
          kind: "track",
          id: "guest",
        }),
        ingestFiles([new File(["b"], "second.wav")], {
          kind: "track",
          id: "guest",
        }),
      ]);
      expect(useDawStore.getState().feedbackToast?.undo).toBe("e-second");
      expect(useDawStore.getState().statusAnnouncement).toMatch(/^Replaced/);
      expect(useDawStore.getState().ingestBusy).toBe(false);
    });

    it("does not start a queued upload after switching projects", async () => {
      let release!: (project: ReturnType<typeof minimalProject>) => void;
      let started!: () => void;
      const refreshing = new Promise<void>((resolve) => {
        started = resolve;
      });
      refreshMock.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            release = resolve;
            started();
          }),
      );
      uploadMock.mockImplementation(async (_path, f, opts) =>
        stagedResponse(f, opts),
      );
      batchCommitMock.mockResolvedValue({});
      const first = ingestFiles([new File(["a"], "first.wav")], {
        kind: "track",
        id: "guest",
      });
      const second = ingestFiles([new File(["b"], "second.wav")], {
        kind: "track",
        id: "guest",
      });
      await refreshing;
      useDawStore.setState({ projectPath: "/tmp/other/episode.sharecut" });
      release(minimalProject());
      await Promise.all([first, second]);
      expect(uploadMock.mock.calls.map((call) => call[1].name)).toEqual([
        "first.wav",
      ]);
      expect(useDawStore.getState().ingestBusy).toBe(false);
      expect(useDawStore.getState().ingestFileCount).toBe(0);
    });

    it("continues after upload and recovery refresh failures through a third replacement", async () => {
      const announcements: string[] = [];
      const announce = useDawStore.getState().announceStatus;
      useDawStore.setState({
        announceStatus: (message, options) => {
          announcements.push(message);
          announce(message, options);
        },
      });
      uploadMock
        .mockRejectedValueOnce(new Error("first upload failed"))
        .mockImplementationOnce(async (_p, f, opts) =>
          stagedResponse(f, opts, 2),
        )
        .mockImplementationOnce(async (_p, f, opts) =>
          stagedResponse(f, opts, 3),
        );
      refreshMock
        .mockRejectedValueOnce(new Error("recovery refresh failed"))
        .mockResolvedValue(minimalProject());
      batchCommitMock
        .mockResolvedValueOnce({ history_head_id: "e-second" })
        .mockResolvedValueOnce({ history_head_id: "e-third" });

      await Promise.all([
        ingestFiles([new File(["a"], "first.wav")], {
          kind: "track",
          id: "guest",
        }),
        ingestFiles([new File(["b"], "second.wav")], {
          kind: "track",
          id: "guest",
        }),
      ]);
      await ingestFiles([new File(["c"], "third.wav")], {
        kind: "track",
        id: "guest",
      });

      expect(useDawStore.getState().statusAnnouncement).toMatch(
        /^Replaced Guest/,
      );
      expect(announcements).toContain("Import failed: first upload failed");
      expect(batchCommitMock).toHaveBeenCalledTimes(2);
      expect(useDawStore.getState().feedbackToast).toMatchObject({
        undo: "e-third",
      });
      expect(useDawStore.getState().ingestBusy).toBe(false);
      expect(useDawStore.getState().ingestFileCount).toBe(0);
    });

    it("keeps a held target replacement independent from other targets and new imports", async () => {
      let releaseGuest!: (value: api.MediaUploadResult) => void;
      uploadMock.mockImplementation(async (_path, f, opts) => {
        if (f.name === "guest.wav") {
          return new Promise((resolve) => {
            releaseGuest = resolve;
          });
        }
        return stagedResponse(f, opts);
      });
      refreshMock.mockResolvedValue(minimalProject());
      const guest = ingestFiles([new File(["a"], "guest.wav")], {
        kind: "track",
        id: "guest",
      });
      const host = ingestFiles([new File(["b"], "host.wav")], {
        kind: "track",
        id: "host",
      });
      const added = ingestFiles([new File(["c"], "new.wav")], {
        kind: "new",
      });
      await Promise.all([host, added]);
      const guestStillBusy = useDawStore.getState().ingestBusy;
      const countWhileGuestHeld = useDawStore.getState().ingestFileCount;
      releaseGuest({
        complete: true,
        stage_id: "deadbeef0009/aabbccdd0009",
      });
      await guest;

      expect(guestStillBusy).toBe(true);
      expect(countWhileGuestHeld).toBe(1);
      expect(batchCommitMock).toHaveBeenCalledTimes(3);
      expect(useDawStore.getState().ingestBusy).toBe(false);
    });

    it("does not report an old import failure in a newly opened project", async () => {
      uploadMock.mockImplementation(async (_path, f, opts) =>
        stagedResponse(f, opts),
      );
      batchCommitMock.mockResolvedValue({});
      refreshMock.mockImplementationOnce(async () => {
        useDawStore.setState({
          projectPath: "/tmp/other/episode.sharecut",
          statusAnnouncement: "Other project ready",
        });
        throw new Error("project changed");
      });
      await ingestFiles([file], { kind: "track", id: "guest" });
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Other project ready",
      );
      expect(refreshMock).toHaveBeenCalledOnce();
      expect(useDawStore.getState().ingestBusy).toBe(false);
    });

    it("changes nothing and cancels staging when the project switched during the upload", async () => {
      uploadMock.mockImplementation(async (_path, f, opts) => {
        useDawStore.setState({ projectPath: "/tmp/other/episode.sharecut" });
        return stagedResponse(f, opts);
      });
      await ingestFiles([file], { kind: "track", id: "guest" });
      expect(batchCommitMock).not.toHaveBeenCalled();
      expect(cancelBatchMock).toHaveBeenCalledOnce();
      expect(refreshMock).not.toHaveBeenCalled();
    });

    it("commits replacement + extras in ONE ImportMediaBatch and offers 1-step Undo", async () => {
      let idx = 0;
      uploadMock.mockImplementation(async (_path, f, opts) =>
        stagedResponse(f, opts, ++idx),
      );
      refreshMock.mockResolvedValue(minimalProject());
      batchCommitMock.mockResolvedValueOnce({ history_head_id: "e-swap" });
      await ingestFiles([file, new File(["b"], "Extra.wav")], {
        kind: "track",
        id: "guest",
      });
      expect(batchCommitMock).toHaveBeenCalledOnce();
      const items = batchCommitMock.mock.calls[0]![1].items;
      expect(items).toHaveLength(2);
      expect(items[0]).toMatchObject({
        track_id: "guest",
        replace_existing: true,
      });
      expect(items[1]).toMatchObject({
        track_id: "extra",
        label: "Extra",
        replace_existing: false,
      });
      expect(useDawStore.getState().feedbackToast).toMatchObject({
        undo: "e-swap",
      });
      expect(useDawStore.getState().statusAnnouncement).toMatch(
        /^Replaced Guest/,
      );
    });
  });
});

describe("ingestIntoNewProject", () => {
  const PATH = "/ws/new/episode.sharecut";

  beforeEach(() => {
    uploadMock.mockReset();
    batchCommitMock.mockReset();
    cancelBatchMock.mockReset();
    batchCommitMock.mockResolvedValue({});
    cancelBatchMock.mockResolvedValue({
      cancelled: true,
      batch_id: "deadbeef0001",
    });
    let idx = 0;
    uploadMock.mockImplementation(async (_path, file, opts) =>
      stagedResponse(file, opts, ++idx),
    );
  });

  it("stages all files and commits ONE ImportMediaBatch for a project the store has not opened", async () => {
    useDawStore.setState({ projectPath: "", project: null });
    const files = [new File(["a"], "Rosa.wav"), new File(["b"], "Maya.wav")];
    const result = await ingestIntoNewProject(PATH, files);
    expect(result).toEqual({ added: 2 });
    expect(uploadMock).toHaveBeenCalledTimes(2);
    expect(batchCommitMock).toHaveBeenCalledOnce();
    const [path, payload, opts] = batchCommitMock.mock.calls[0]!;
    expect(path).toBe(PATH);
    expect(opts?.commandId).toMatch(/^[a-zA-Z0-9_-]{8,}$/);
    expect(payload.items).toEqual([
      expect.objectContaining({
        track_id: "rosa",
        label: "Rosa",
        replace_existing: false,
      }),
      expect.objectContaining({
        track_id: "maya",
        label: "Maya",
        replace_existing: false,
      }),
    ]);
  });

  it("numbers two files with the same name apart inside the batch", async () => {
    await ingestIntoNewProject(PATH, [
      new File(["a"], "take.wav"),
      new File(["b"], "take.wav"),
    ]);
    expect(
      batchCommitMock.mock.calls[0]![1].items.map((item) => item.track_id),
    ).toEqual(["take", "take_2"]);
  });

  it("cancels staging on invalid middle file and commits zero tracks", async () => {
    let idx = 0;
    uploadMock.mockImplementation(async (_path, file, opts) => {
      if (file.name === "b.wav") throw new Error("Disk full.");
      return stagedResponse(file, opts, ++idx);
    });
    const result = await ingestIntoNewProject(PATH, [
      new File(["a"], "a.wav"),
      new File(["b"], "b.wav"),
      new File(["c"], "c.wav"),
    ]);
    expect(result.added).toBe(0);
    expect(result.failed).toEqual(new Error("Disk full."));
    expect(batchCommitMock).not.toHaveBeenCalled();
    expect(cancelBatchMock).toHaveBeenCalledOnce();
  });

  it("cancels staging cleanly when AbortSignal fires before commit", async () => {
    const controller = new AbortController();
    uploadMock.mockImplementation(
      (_path, _file, opts) =>
        new Promise((_resolve, reject) => {
          const signal = typeof opts === "object" ? opts.signal : undefined;
          signal?.addEventListener("abort", () => {
            reject(new DOMException("Upload aborted", "AbortError"));
          });
        }),
    );
    const pending = ingestIntoNewProject(PATH, [new File(["a"], "a.wav")], {
      signal: controller.signal,
    });
    controller.abort();
    const result = await pending;
    expect(result).toEqual({ added: 0, cancelled: true });
    expect(batchCommitMock).not.toHaveBeenCalled();
    expect(cancelBatchMock).toHaveBeenCalledOnce();
  });

  it("reports every file added when none fails", async () => {
    const result = await ingestIntoNewProject(PATH, [new File(["a"], "a.wav")]);
    expect(result).toEqual({ added: 1 });
  });
});
