import {
  act,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  cancelPipelineRun,
  followJobToOk,
  JobCancelledError,
  setTrackMetaCommand,
  startSplitSpeakersJob,
} from "../../api";
import {
  executePointerCommand,
  runPointerCommand,
} from "../../commands/pointer";
import { refreshDocumentProject } from "../../document/applyDocumentUpdate";
import { ingestFiles } from "../../ingest/ingestFiles";
import { ModelNeedRow } from "../../models";
import { ModelsContext } from "../../models/useModels";
import { useDawStore } from "../../state/dawStore";
import { SourceCard } from "../../system/SourceCard";
import { at } from "../../test/at";
import {
  minimalProject,
  pipelineJobSnapshot,
  sampleTrack,
} from "../../test/fixtures";
import {
  modelRow,
  modelStatus,
  modelsApi,
  registryRows,
} from "../../test/renderWithModels";
import { parseHistoryEntryId } from "../../types/project";
import { ApiError } from "../../utils/apiError";
import { usePrepareSources } from "./usePrepareSources";

vi.mock("../../api", async (original) => ({
  ...(await original<typeof import("../../api")>()),
  setTrackMetaCommand: vi.fn(),
  startSplitSpeakersJob: vi.fn(),
  followJobToOk: vi.fn(),
  cancelPipelineRun: vi.fn(),
}));
vi.mock("../../commands/pointer", () => ({
  runPointerCommand: vi.fn(),
  executePointerCommand: vi.fn(async () => ({ status: "ok" })),
}));
vi.mock("../../ingest/ingestFiles", () => ({ ingestFiles: vi.fn() }));
vi.mock("../../document/applyDocumentUpdate", async (original) => ({
  ...(await original<typeof import("../../document/applyDocumentUpdate")>()),
  refreshDocumentProject: vi.fn(async () => undefined),
}));

const PATH = "/tmp/p/episode.sharecut";
const MISSING = modelsApi({ status: modelStatus(registryRows()) });
const SPEAKER_IN = modelsApi({
  status: modelStatus(
    registryRows().map((row) =>
      row.id === "speaker-ecapa"
        ? modelRow({ ...row, state: "installed" })
        : row,
    ),
  ),
});
const api = { current: MISSING };
const wrapper = ({ children }: { children: ReactNode }) => (
  <ModelsContext.Provider value={api.current}>
    {children}
  </ModelsContext.Provider>
);

const tracks = [
  sampleTrack({ id: "maya" }),
  sampleTrack({ id: "music", role: "music" }),
  sampleTrack({ id: "joss" }),
];

function setup(
  over: {
    activityJob?: ReturnType<typeof pipelineJobSnapshot> | null;
    canIngest?: boolean;
    mayManage?: boolean;
  } = {},
) {
  return renderHook(
    (props: {
      activityJob: ReturnType<typeof pipelineJobSnapshot> | null;
      isPlaying?: boolean;
      projectPath?: string;
    }) =>
      usePrepareSources({
        projectPath: props.projectPath ?? PATH,
        tracks,
        isPlaying: props.isPlaying ?? false,
        activityJob: props.activityJob,
        canIngest: over.canIngest ?? true,
        mayManage: over.mayManage ?? true,
      }),
    {
      wrapper,
      initialProps: {
        activityJob: over.activityJob ?? null,
        isPlaying: false,
        projectPath: PATH,
      },
    },
  );
}

const RESULT = {
  split_id: "s1",
  lanes: [
    { track_id: "a", name: "Speaker 1", muted_sec: 1 },
    { track_id: "b", name: "Speaker 2", muted_sec: 1 },
  ],
  crosstalk_sec: 0,
  low_confidence_sec: 0,
  review_spans: [],
  history_head_id: "h2",
};

const PREVIEW_RESULT = {
  dry_run: true,
  speakers: ["Speaker 1", "Speaker 2"],
  method: "cluster",
  backend: "stub",
  turns: 2,
  seconds_by_speaker: { "Speaker 1": 4, "Speaker 2": 3 },
  crosstalk_sec: 1,
  low_confidence_sec: 1,
  preview: [{ start_sec: 0, end_sec: 5, speakers: ["Speaker 1"] }],
  turn_details: [
    {
      start_sec: 0,
      end_sec: 4,
      speakers: ["Speaker 1"],
      confidence: 0.9,
      unsure: false,
      overlapping: false,
      timeline_spans: [{ start_s: 0, end_s: 4 }],
    },
    {
      start_sec: 4,
      end_sec: 7,
      speakers: ["Speaker 2", "Speaker 1"],
      confidence: 0.3,
      unsure: true,
      overlapping: true,
      timeline_spans: [{ start_s: 4, end_s: 7 }],
    },
  ],
  voice_clips: [
    {
      speaker: "Speaker 1",
      start_sec: 0,
      end_sec: 4,
      confidence: 0.9,
      timeline_spans: [{ start_s: 0, end_s: 4 }],
    },
    {
      speaker: "Speaker 2",
      start_sec: 4,
      end_sec: 7,
      confidence: 0.3,
      timeline_spans: [{ start_s: 4, end_s: 7 }],
    },
  ],
};

function splitCall(
  trackId: string,
  speakerCount = 2,
  mode: "preview" | "apply" = "apply",
  names: string[] | null = null,
  enrollment: Record<string, Array<[number, number]>> | null = null,
) {
  return { trackId, speakerCount, names, enrollment, mode };
}

beforeEach(() => {
  api.current = MISSING;
  vi.clearAllMocks();
  useDawStore.setState({ projectPath: PATH, project: null, soloTracks: {} });
  vi.mocked(setTrackMetaCommand).mockResolvedValue({});
  vi.mocked(startSplitSpeakersJob).mockResolvedValue(
    pipelineJobSnapshot({ id: "split-1", kind: "split_speakers" }),
  );
  vi.mocked(followJobToOk).mockResolvedValue(
    pipelineJobSnapshot({
      id: "split-1",
      kind: "split_speakers",
      status: "ok",
      result: RESULT,
    }),
  );
});

describe("names", () => {
  it("shows a typed name at once and saves it a moment after the last key", async () => {
    vi.useFakeTimers();
    try {
      const { result } = setup();
      act(() => result.current.actions.onName("maya", "M"));
      act(() => result.current.actions.onName("maya", "Maya"));
      expect(result.current.names).toEqual({ maya: "Maya" });
      expect(setTrackMetaCommand).not.toHaveBeenCalled();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(700);
      });
      expect(setTrackMetaCommand).toHaveBeenCalledOnce();
      expect(setTrackMetaCommand).toHaveBeenCalledWith(
        PATH,
        "maya",
        { label: "Maya", speaker: "Maya" },
        expect.objectContaining({ label: expect.any(String) }),
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it("saves a name still waiting when Prepare closes", async () => {
    vi.useFakeTimers();
    try {
      const { result, unmount } = setup();
      act(() => result.current.actions.onName("maya", "Maya"));
      expect(setTrackMetaCommand).not.toHaveBeenCalled();
      unmount();
      expect(setTrackMetaCommand).toHaveBeenCalledOnce();
      expect(setTrackMetaCommand).toHaveBeenCalledWith(
        PATH,
        "maya",
        { label: "Maya", speaker: "Maya" },
        expect.objectContaining({ label: expect.any(String) }),
      );
      await vi.advanceTimersByTimeAsync(700);
      expect(setTrackMetaCommand).toHaveBeenCalledOnce();
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not save an empty name", async () => {
    vi.useFakeTimers();
    try {
      const { result } = setup();
      act(() => result.current.actions.onName("maya", "  "));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(700);
      });
      expect(setTrackMetaCommand).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("track commands", () => {
  it("removes and replaces through the track commands, by track", () => {
    const { result } = setup();
    act(() => result.current.actions.onRemove("joss"));
    expect(runPointerCommand).toHaveBeenCalledWith("track.remove", {
      trackId: "joss",
    });
    act(() => result.current.actions.onReplace("joss"));
    expect(runPointerCommand).toHaveBeenCalledWith("media.import", {
      trackId: "joss",
    });
  });

  it("moves a voice past the next voice, over a track that is not one", () => {
    const { result } = setup();
    act(() => result.current.actions.onMove("maya", "down"));
    expect(executePointerCommand).toHaveBeenCalledWith("track.reorder", {
      trackId: "maya",
      index: 2,
    });
  });

  it("moves a dragged voice to the place of the voice it was dropped on", () => {
    const { result } = setup();
    act(() => result.current.actions.onReorder("joss", "maya"));
    expect(executePointerCommand).toHaveBeenCalledWith("track.reorder", {
      trackId: "joss",
      index: 0,
    });
  });

  it("replaces the audio of the card a file was dropped on, by track", () => {
    const { result } = setup();
    const wav = new File(["x"], "take.wav", { type: "audio/wav" });
    act(() => result.current.actions.onDropAudio?.("maya", [wav]));
    expect(ingestFiles).toHaveBeenCalledWith([wav], {
      kind: "track",
      id: "maya",
    });
  });

  it("takes one file on a card; several or none are announced and change nothing", () => {
    vi.mocked(ingestFiles).mockClear();
    const { result } = setup();
    const wav = new File(["x"], "take.wav", { type: "audio/wav" });
    const more = new File(["y"], "more.wav", { type: "audio/wav" });
    const text = new File(["z"], "notes.txt", { type: "text/plain" });
    act(() => result.current.actions.onDropAudio?.("maya", [wav, more]));
    expect(useDawStore.getState().statusAnnouncement).toMatch(
      /^Drop one file on a card/,
    );
    act(() => result.current.actions.onDropAudio?.("maya", [text]));
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Only audio files can replace a track.",
    );
    expect(ingestFiles).not.toHaveBeenCalled();
  });

  it("rejects a mixed audio and non-audio drop before replacing anything", () => {
    const { result } = setup();
    const wav = new File(["x"], "take.wav", { type: "audio/wav" });
    const notes = new File(["notes"], "notes.txt", { type: "text/plain" });
    act(() => result.current.actions.onDropAudio?.("maya", [wav, notes]));
    expect(ingestFiles).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toMatch(
      /^Drop one file on a card/,
    );
  });

  it("offers no card drop when the viewer may not add audio", () => {
    const { result } = setup({ canIngest: false });
    expect(result.current.actions.onDropAudio).toBeUndefined();
  });

  it("opens the split speakers panel for a track on onSplit and defaults Analyze to first splittable track", () => {
    const { result } = setup();
    expect(result.current.splitPanelOpen).toBe(false);
    act(() => result.current.actions.onSplit("joss"));
    expect(result.current.splitPanelOpen).toBe(true);
    expect(result.current.activeSplitTrackId).toBe("joss");
    act(() => result.current.closeSplitPanel());
    expect(result.current.splitPanelOpen).toBe(false);
    act(() => result.current.openSplitPanel());
    expect(result.current.splitPanelOpen).toBe(true);
    expect(result.current.activeSplitTrackId).toBe("maya");
  });
});

describe("hear", () => {
  it("announces a refused preview without changing the solo or transport", () => {
    const announce = vi.fn();
    useDawStore.setState({
      project: minimalProject(),
      soloTracks: { joss: true },
      isPlaying: false,
      playheadSec: 7,
      playUntilSec: null,
      announceStatus: announce,
    });
    const { result } = setup();

    act(() => result.current.actions.onHear("maya"));

    expect(announce).toHaveBeenCalledWith("Import audio to play.", {
      tone: "error",
    });
    expect(useDawStore.getState()).toMatchObject({
      soloTracks: { joss: true },
      isPlaying: false,
      playheadSec: 7,
      playUntilSec: null,
    });
    expect(result.current.playingId).toBeNull();
  });

  it("solos the voice for a moment and puts the solo back when playback stops", () => {
    useDawStore.setState({
      project: minimalProject({ tracks }),
      soloTracks: { joss: true },
      isPlaying: false,
    });
    const { result, rerender } = setup();
    act(() => {
      result.current.actions.onHear("maya");
      rerender({ projectPath: PATH, activityJob: null, isPlaying: true });
    });
    expect(result.current.playingId).toBe("maya");
    expect(useDawStore.getState().soloTracks).toEqual({ maya: true });
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(useDawStore.getState().playUntilSec).toBe(4);
    expect(useDawStore.getState().soloPreview).toBe(true);
    useDawStore.setState({ isPlaying: false });
    rerender({ projectPath: PATH, activityJob: null, isPlaying: false });
    expect(result.current.playingId).toBeNull();
    expect(useDawStore.getState().soloTracks).toEqual({ joss: true });
    expect(useDawStore.getState().soloPreview).toBe(false);
  });

  it("restores the solo from before the Hear and drops the marker when Prepare unmounts mid-Hear", () => {
    useDawStore.setState({
      project: minimalProject({ tracks }),
      soloTracks: { joss: true },
      isPlaying: false,
    });
    const { result, rerender, unmount } = setup();
    act(() => {
      result.current.actions.onHear("maya");
      rerender({ projectPath: PATH, activityJob: null, isPlaying: true });
    });
    expect(useDawStore.getState().soloTracks).toEqual({ maya: true });
    expect(useDawStore.getState().soloPreview).toBe(true);
    unmount();
    expect(useDawStore.getState().soloTracks).toEqual({ joss: true });
    expect(useDawStore.getState().soloPreview).toBe(false);
  });

  it("restores an empty solo when Prepare unmounts mid-Hear with nothing soloed before", () => {
    useDawStore.setState({
      project: minimalProject({ tracks }),
      soloTracks: {},
      isPlaying: false,
    });
    const { result, rerender, unmount } = setup();
    act(() => {
      result.current.actions.onHear("maya");
      rerender({ projectPath: PATH, activityJob: null, isPlaying: true });
    });
    expect(useDawStore.getState().soloTracks).toEqual({ maya: true });
    unmount();
    expect(useDawStore.getState().soloTracks).toEqual({});
  });
});

describe("split", () => {
  it("runs a dry-run preview without refreshing or mutating, storing turns and voice clips", async () => {
    vi.mocked(followJobToOk).mockResolvedValueOnce(
      pipelineJobSnapshot({
        id: "split-1",
        kind: "split_speakers",
        status: "ok",
        result: PREVIEW_RESULT,
      }),
    );
    const { result } = setup();
    await act(async () =>
      result.current.runSplitRequest(
        splitCall("maya", 2, "preview", ["Ana", "Ben"], { Ana: [[1, 3]] }),
      ),
    );
    expect(startSplitSpeakersJob).toHaveBeenCalledWith(PATH, {
      trackId: "maya",
      speakerCount: 2,
      names: ["Ana", "Ben"],
      enrollment: { Ana: [[1, 3]] },
      dryRun: true,
    });
    expect(refreshDocumentProject).not.toHaveBeenCalled();
    expect(result.current.previews.maya?.result.turns).toBe(2);
    expect(result.current.previews.maya?.result.voice_clips).toHaveLength(2);
  });

  it("splits with the chosen voice count, then refreshes and says it with Undo", async () => {
    const announce = vi.fn();
    useDawStore.setState({ announceStatus: announce });
    const { result } = setup();
    await act(async () => result.current.runSplitRequest(splitCall("maya", 3)));
    expect(startSplitSpeakersJob).toHaveBeenCalledWith(PATH, {
      trackId: "maya",
      speakerCount: 3,
      names: null,
      enrollment: null,
      dryRun: false,
    });
    expect(refreshDocumentProject).toHaveBeenCalledWith(PATH);
    expect(announce).toHaveBeenCalledWith(
      expect.stringContaining("Speaker 1"),
      { undo: "h2" },
    );
    expect(result.current.splitting).toEqual({});
    expect(result.current.splitFailed).toEqual({});
  });

  it("drops the toast's Undo at the first key of a voice rename, before the rename is saved", async () => {
    useDawStore.setState({
      announceStatus: useDawStore.getInitialState().announceStatus,
      feedbackToast: null,
    });
    const { result } = setup();
    await act(async () => result.current.runSplitRequest(splitCall("maya")));
    expect(useDawStore.getState().feedbackToast?.undo).toBe("h2");
    act(() => result.current.actions.onName("maya", "M"));
    expect(useDawStore.getState().feedbackToast?.undo).toBeNull();
    expect(setTrackMetaCommand).not.toHaveBeenCalled();
  });

  it("keeps an unrelated toast's Undo while a name is typed but not yet saved", () => {
    vi.useFakeTimers();
    try {
      useDawStore.setState({
        announceStatus: useDawStore.getInitialState().announceStatus,
        feedbackToast: null,
      });
      useDawStore
        .getState()
        .announceStatus("Trimmed Mira", { undo: parseHistoryEntryId("h1") });
      const { result } = setup();
      act(() => result.current.actions.onName("maya", "M"));
      expect(useDawStore.getState().feedbackToast?.undo).toBe("h1");
    } finally {
      vi.useRealTimers();
    }
  });

  it("drops an unrelated toast's Undo once the rename is saved", async () => {
    vi.useFakeTimers();
    try {
      useDawStore.setState({
        announceStatus: useDawStore.getInitialState().announceStatus,
        feedbackToast: null,
      });
      useDawStore
        .getState()
        .announceStatus("Trimmed Mira", { undo: parseHistoryEntryId("h1") });
      const { result } = setup();
      act(() => result.current.actions.onName("maya", "Maya"));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(700);
      });
      expect(setTrackMetaCommand).toHaveBeenCalledOnce();
      expect(useDawStore.getState().feedbackToast?.undo).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps the Undo when the name is cleared and nothing is saved", async () => {
    vi.useFakeTimers();
    try {
      useDawStore.setState({
        announceStatus: useDawStore.getInitialState().announceStatus,
        feedbackToast: null,
      });
      useDawStore
        .getState()
        .announceStatus("Trimmed Mira", { undo: parseHistoryEntryId("h1") });
      const { result } = setup();
      act(() => result.current.actions.onName("maya", "  "));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(700);
      });
      expect(setTrackMetaCommand).not.toHaveBeenCalled();
      expect(useDawStore.getState().feedbackToast?.undo).toBe("h1");
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps the split's Undo when another source is renamed", async () => {
    useDawStore.setState({
      announceStatus: useDawStore.getInitialState().announceStatus,
      feedbackToast: null,
    });
    const { result } = setup();
    await act(async () => result.current.runSplitRequest(splitCall("maya")));
    expect(useDawStore.getState().feedbackToast?.undo).toBe("h2");
    act(() => result.current.actions.onName("joss", "J"));
    expect(useDawStore.getState().feedbackToast?.undo).toBe("h2");
  });

  it("shows the split working while it runs, with its own progress", async () => {
    let finish: (value: unknown) => void = () => undefined;
    vi.mocked(followJobToOk).mockReturnValue(
      new Promise((resolve) => {
        finish = resolve as (value: unknown) => void;
      }) as never,
    );
    const { result, rerender } = setup();
    await act(async () => {
      result.current.runSplitRequest(splitCall("maya"));
    });
    await waitFor(() => expect(result.current.splitting.maya).toBeDefined());
    rerender({
      projectPath: PATH,
      isPlaying: false,
      activityJob: pipelineJobSnapshot({
        id: "split-1",
        kind: "split_speakers",
        current: 2,
        total: 8,
      }),
    });
    expect(result.current.splitting.maya).toEqual({
      mode: "apply",
      detail: "Finding voices · 2 of 8",
      progress: 0.25,
    });
    await act(async () => {
      finish(
        pipelineJobSnapshot({ status: "ok", result: RESULT, id: "split-1" }),
      );
    });
    await waitFor(() => expect(result.current.splitting).toEqual({}));
  });

  it("cancels the job the card started", async () => {
    vi.mocked(followJobToOk).mockReturnValue(new Promise(() => undefined));
    vi.mocked(cancelPipelineRun).mockResolvedValue(pipelineJobSnapshot());
    const { result } = setup();
    await act(async () => {
      result.current.runSplitRequest(splitCall("maya"));
    });
    await waitFor(() => expect(result.current.splitting.maya).toBeDefined());
    act(() => result.current.actions.onCancelSplit("maya"));
    expect(cancelPipelineRun).toHaveBeenCalledWith("split-1");
  });

  it("fails the card with the cause, and Try again splits again", async () => {
    vi.mocked(followJobToOk).mockRejectedValueOnce(new Error("Out of memory"));
    const { result } = setup();
    await act(async () => result.current.runSplitRequest(splitCall("maya")));
    expect(result.current.splitFailed).toEqual({ maya: "Out of memory" });
    await act(async () => result.current.actions.onRetry("maya"));
    expect(startSplitSpeakersJob).toHaveBeenCalledTimes(2);
    expect(result.current.splitFailed).toEqual({});
  });

  it("shows a split failure in plain words, without paths or codes", async () => {
    vi.mocked(followJobToOk).mockRejectedValueOnce(
      new Error("Failed reading /home/maya/proj/audio/take1.wav: bad_header"),
    );
    const { result } = setup();
    await act(async () => result.current.runSplitRequest(splitCall("maya")));
    const shown = result.current.splitFailed.maya;
    expect(shown).toBeDefined();
    expect(shown).not.toContain("/home/maya");
    expect(shown).not.toContain("bad_header");
  });

  const SPEAKER_NEEDED = new ApiError("model needed", "model_needed", 409, {
    id: "speaker-ecapa",
    variant: null,
    label: "Speaker model",
    purpose: "speaker recognition and split",
    size: "~25 MB",
    sizeBytes: null,
    state: "missing",
  });

  it("asks for the speaker model on the card, and splits by itself when it lands", async () => {
    vi.mocked(startSplitSpeakersJob).mockRejectedValueOnce(SPEAKER_NEEDED);
    const { result, rerender } = setup();
    await act(async () => result.current.runSplitRequest(splitCall("maya")));
    expect(result.current.splitNeeds.maya).toMatchObject({
      id: "speaker-ecapa",
    });
    expect(result.current.splitFailed).toEqual({});
    expect(startSplitSpeakersJob).toHaveBeenCalledOnce();
    api.current = SPEAKER_IN;
    rerender({ projectPath: PATH, activityJob: null, isPlaying: false });
    await waitFor(() => expect(startSplitSpeakersJob).toHaveBeenCalledTimes(2));
    expect(result.current.splitNeeds).toEqual({});
  });

  it("says the model is missing instead of looping when it is refused again after it landed", async () => {
    vi.mocked(startSplitSpeakersJob)
      .mockRejectedValueOnce(SPEAKER_NEEDED)
      .mockRejectedValueOnce(SPEAKER_NEEDED);
    const { result, rerender } = setup();
    await act(async () => result.current.runSplitRequest(splitCall("maya")));
    api.current = SPEAKER_IN;
    rerender({ projectPath: PATH, activityJob: null, isPlaying: false });
    await waitFor(() => expect(startSplitSpeakersJob).toHaveBeenCalledTimes(2));
    await waitFor(() =>
      expect(result.current.splitFailed.maya).toBe(
        "Speaker model is not downloaded.",
      ),
    );
    expect(result.current.splitNeeds).toEqual({});
    await act(async () => undefined);
    expect(startSplitSpeakersJob).toHaveBeenCalledTimes(2);
  });
});

describe("split recovery queue", () => {
  const needed = new ApiError("model needed", "model_needed", 409, {
    id: "speaker-ecapa",
    variant: null,
    label: "Speaker model",
    purpose: "speaker recognition and split",
    size: "~25 MB",
    sizeBytes: null,
    state: "missing",
  });

  it("serializes waiting cards and retains each original voice count", async () => {
    const split = vi.mocked(startSplitSpeakersJob);
    split.mockRejectedValueOnce(needed).mockRejectedValueOnce(needed);
    let finish: (value: Awaited<ReturnType<typeof followJobToOk>>) => void =
      () => undefined;
    vi.mocked(followJobToOk).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    const { result, rerender } = setup();
    await act(async () => result.current.runSplitRequest(splitCall("maya", 3)));
    await act(async () => result.current.runSplitRequest(splitCall("joss", 4)));
    api.current = SPEAKER_IN;
    rerender({ projectPath: PATH, activityJob: null, isPlaying: false });
    await waitFor(() => expect(split).toHaveBeenCalledTimes(3));
    expect(split.mock.calls[2]).toEqual([
      PATH,
      {
        trackId: "maya",
        speakerCount: 3,
        names: null,
        enrollment: null,
        dryRun: false,
      },
    ]);
    expect(result.current.splitting.joss).toEqual({
      mode: "apply",
      detail: "Waiting for another split",
    });
    await act(async () =>
      finish(
        pipelineJobSnapshot({
          id: "split-1",
          kind: "split_speakers",
          status: "ok",
          result: RESULT,
        }),
      ),
    );
    await waitFor(() => expect(split).toHaveBeenCalledTimes(4));
    expect(split.mock.calls[3]).toEqual([
      PATH,
      {
        trackId: "joss",
        speakerCount: 4,
        names: null,
        enrollment: null,
        dryRun: false,
      },
    ]);
  });

  it.each(["path", "epoch"] as const)(
    "drops old cards when project %s and model arrival change together",
    async (change) => {
      vi.mocked(startSplitSpeakersJob).mockRejectedValueOnce(needed);
      const { result, rerender } = setup();
      await act(async () => result.current.runSplitRequest(splitCall("maya")));
      await act(async () => {
        const projectPath =
          change === "path" ? "/tmp/other/episode.sharecut" : PATH;
        useDawStore.setState({
          projectPath,
          projectEpoch: useDawStore.getState().projectEpoch + 1,
        });
        api.current = SPEAKER_IN;
        rerender({ activityJob: null, isPlaying: false, projectPath });
      });
      expect(startSplitSpeakersJob).toHaveBeenCalledOnce();
      expect(result.current.splitNeeds).toEqual({});
    },
  );
});

describe("split drain ownership", () => {
  it.each(["path", "epoch"] as const)(
    "retires the old drain without stopping the new drain on a %s change",
    async (change) => {
      const needed = new ApiError("model needed", "model_needed", 409, {
        id: "speaker-ecapa",
        variant: null,
        label: "Speaker model",
        purpose: "speaker recognition and split",
        size: "~25 MB",
        sizeBytes: null,
        state: "missing",
      });
      const split = vi.mocked(startSplitSpeakersJob);
      const follow = vi.mocked(followJobToOk);
      let finishOld: (job: Awaited<ReturnType<typeof followJobToOk>>) => void =
        () => undefined;
      let finishNew: (job: Awaited<ReturnType<typeof followJobToOk>>) => void =
        () => undefined;
      follow.mockReturnValueOnce(
        new Promise((resolve) => {
          finishOld = resolve;
        }),
      );
      follow.mockReturnValueOnce(
        new Promise((resolve) => {
          finishNew = resolve;
        }),
      );
      split.mockRejectedValueOnce(needed);
      const { result, rerender } = setup();
      await act(async () => result.current.runSplitRequest(splitCall("maya")));
      api.current = SPEAKER_IN;
      rerender({ projectPath: PATH, activityJob: null, isPlaying: false });
      await waitFor(() => expect(follow).toHaveBeenCalledTimes(1));
      const path = change === "path" ? "/tmp/new/episode.sharecut" : PATH;
      act(() => {
        useDawStore.setState({
          projectPath: path,
          projectEpoch: useDawStore.getState().projectEpoch + 1,
        });
        api.current = modelsApi({ status: modelStatus(registryRows()) });
        rerender({ projectPath: path, activityJob: null, isPlaying: false });
      });
      split.mockRejectedValueOnce(needed).mockRejectedValueOnce(needed);
      await act(async () =>
        result.current.runSplitRequest(splitCall("maya", 3)),
      );
      await act(async () =>
        result.current.runSplitRequest(splitCall("joss", 4)),
      );
      api.current = modelsApi({
        status: modelStatus(
          registryRows().map((row) =>
            row.id === "speaker-ecapa"
              ? modelRow({ ...row, state: "installed" })
              : row,
          ),
        ),
      });
      rerender({ projectPath: path, activityJob: null, isPlaying: false });
      await waitFor(() => expect(follow).toHaveBeenCalledTimes(2));
      expect(split.mock.calls[4]).toEqual([
        path,
        {
          trackId: "maya",
          speakerCount: 3,
          names: null,
          enrollment: null,
          dryRun: false,
        },
      ]);
      await act(async () =>
        finishOld(
          pipelineJobSnapshot({
            id: "old",
            kind: "split_speakers",
            status: "ok",
            result: RESULT,
          }),
        ),
      );
      expect(result.current.splitting.joss).toEqual({
        mode: "apply",
        detail: "Waiting for another split",
      });
      expect(result.current.splitFailed).toEqual({});
      expect(split).toHaveBeenCalledTimes(5);
      await act(async () =>
        finishNew(
          pipelineJobSnapshot({
            id: "new",
            kind: "split_speakers",
            status: "ok",
            result: RESULT,
          }),
        ),
      );
      await waitFor(() => expect(split).toHaveBeenCalledTimes(6));
      expect(split.mock.calls[5]).toEqual([
        path,
        {
          trackId: "joss",
          speakerCount: 4,
          names: null,
          enrollment: null,
          dryRun: false,
        },
      ]);
      expect(refreshDocumentProject).toHaveBeenCalledWith(path);
      expect(refreshDocumentProject).toHaveBeenCalledTimes(2);
    },
  );
});

describe("split cancellation and failed queue retirement", () => {
  const needed = new ApiError("model needed", "model_needed", 409, {
    id: "speaker-ecapa",
    variant: null,
    label: "Speaker model",
    purpose: "speaker recognition and split",
    size: "~25 MB",
    sizeBytes: null,
    state: "missing",
  });

  it.each(["direct", "model-resumed"] as const)(
    "keeps a %s start busy and cancels the exact late job",
    async (mode) => {
      const split = vi.mocked(startSplitSpeakersJob);
      vi.mocked(cancelPipelineRun).mockResolvedValue(pipelineJobSnapshot());
      if (mode === "model-resumed") split.mockRejectedValueOnce(needed);
      let accept!: (
        job: Awaited<ReturnType<typeof startSplitSpeakersJob>>,
      ) => void;
      split.mockReturnValueOnce(
        new Promise((resolve) => {
          accept = resolve;
        }),
      );
      let finish!: (job: Awaited<ReturnType<typeof followJobToOk>>) => void;
      vi.mocked(followJobToOk).mockReturnValueOnce(
        new Promise((resolve) => {
          finish = resolve;
        }),
      );
      const { result, rerender } = setup();
      await act(async () => {
        result.current.runSplitRequest(splitCall("maya"));
      });
      if (mode === "model-resumed") {
        api.current = SPEAKER_IN;
        rerender({ projectPath: PATH, activityJob: null, isPlaying: false });
        await waitFor(() => expect(split).toHaveBeenCalledTimes(2));
      }
      act(() => result.current.actions.onCancelSplit("maya"));
      expect(result.current.splitting.maya).toEqual({
        mode: "apply",
        detail: "Starting",
      });
      act(() => result.current.runSplitRequest(splitCall("maya")));
      expect(split).toHaveBeenCalledTimes(mode === "direct" ? 1 : 2);
      await act(async () =>
        accept(pipelineJobSnapshot({ id: "late-job", kind: "split_speakers" })),
      );
      expect(cancelPipelineRun).toHaveBeenCalledWith("late-job");
      expect(result.current.splitting.maya).toEqual({
        mode: "apply",
        detail: "Starting",
      });
      await act(async () =>
        finish(
          pipelineJobSnapshot({ id: "late-job", status: "ok", result: RESULT }),
        ),
      );
      expect(result.current.splitting).toEqual({});
      expect(refreshDocumentProject).toHaveBeenCalledWith(PATH);
    },
  );

  it("retires a cancelled queued card without submitting it", async () => {
    const split = vi.mocked(startSplitSpeakersJob);
    split.mockRejectedValueOnce(needed).mockRejectedValueOnce(needed);
    let finish!: (job: Awaited<ReturnType<typeof followJobToOk>>) => void;
    vi.mocked(followJobToOk).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    const { result, rerender } = setup();
    await act(async () => result.current.runSplitRequest(splitCall("maya")));
    await act(async () => result.current.runSplitRequest(splitCall("joss")));
    api.current = SPEAKER_IN;
    rerender({ projectPath: PATH, activityJob: null, isPlaying: false });
    await waitFor(() => expect(split).toHaveBeenCalledTimes(3));
    act(() => result.current.actions.onCancelSplit("joss"));
    expect(result.current.splitting.joss).toBeUndefined();
    await act(async () =>
      finish(
        pipelineJobSnapshot({ id: "split-1", status: "ok", result: RESULT }),
      ),
    );
    expect(split).toHaveBeenCalledTimes(3);
    expect(refreshDocumentProject).toHaveBeenCalledWith(PATH);
  });

  it("does not revive a failed queued request during another recovery and retries its captured count", async () => {
    const split = vi.mocked(startSplitSpeakersJob);
    split.mockRejectedValueOnce(needed).mockRejectedValueOnce(needed);
    vi.mocked(followJobToOk).mockRejectedValueOnce(new Error("Out of memory"));
    const { result, rerender } = setup();
    await act(async () => result.current.runSplitRequest(splitCall("maya")));
    await act(async () => result.current.runSplitRequest(splitCall("joss", 4)));
    api.current = SPEAKER_IN;
    rerender({ projectPath: PATH, activityJob: null, isPlaying: false });
    await waitFor(() =>
      expect(result.current.splitFailed.joss).toBe(
        "Another split did not finish. Try again.",
      ),
    );
    api.current = MISSING;
    rerender({ projectPath: PATH, activityJob: null, isPlaying: false });
    split.mockRejectedValueOnce(needed);
    await act(async () => result.current.runSplitRequest(splitCall("music")));
    api.current = SPEAKER_IN;
    rerender({ projectPath: PATH, activityJob: null, isPlaying: false });
    await waitFor(() => expect(split).toHaveBeenCalledTimes(5));
    expect(at(split.mock.calls, 4)[1].trackId).toBe("music");
    await act(async () => result.current.actions.onRetry("joss"));
    expect(at(split.mock.calls, 5)[1]).toEqual({
      trackId: "joss",
      speakerCount: 4,
      names: null,
      enrollment: null,
      dryRun: false,
    });
  });
});

describe("split operation epoch ownership", () => {
  it("retires an unacknowledged split when its consumer unmounts", async () => {
    let accept!: (
      job: Awaited<ReturnType<typeof startSplitSpeakersJob>>,
    ) => void;
    vi.mocked(startSplitSpeakersJob).mockReturnValueOnce(
      new Promise((resolve) => {
        accept = resolve;
      }),
    );
    const { result, unmount } = setup();
    await act(async () => {
      result.current.runSplitRequest(splitCall("maya"));
    });
    unmount();
    await act(async () =>
      accept(pipelineJobSnapshot({ id: "retired", kind: "split_speakers" })),
    );
    expect(followJobToOk).not.toHaveBeenCalled();
    expect(refreshDocumentProject).not.toHaveBeenCalled();
  });

  it("does not let an old finalizer clear a newer split on the same track", async () => {
    const follow = vi.mocked(followJobToOk);
    let oldFinish!: (job: Awaited<ReturnType<typeof followJobToOk>>) => void;
    let newFinish!: (job: Awaited<ReturnType<typeof followJobToOk>>) => void;
    follow.mockReturnValueOnce(
      new Promise((resolve) => {
        oldFinish = resolve;
      }),
    );
    follow.mockReturnValueOnce(
      new Promise((resolve) => {
        newFinish = resolve;
      }),
    );
    const { result, rerender } = setup();
    await act(async () => {
      result.current.runSplitRequest(splitCall("maya"));
    });
    await waitFor(() => expect(follow).toHaveBeenCalledTimes(1));
    act(() => {
      useDawStore.setState({
        projectEpoch: useDawStore.getState().projectEpoch + 1,
      });
      rerender({ projectPath: PATH, activityJob: null, isPlaying: false });
    });
    await act(async () => {
      result.current.runSplitRequest(splitCall("maya"));
    });
    await waitFor(() => expect(follow).toHaveBeenCalledTimes(2));
    await act(async () =>
      oldFinish(
        pipelineJobSnapshot({ id: "old", status: "ok", result: RESULT }),
      ),
    );
    expect(result.current.splitting.maya).toEqual({
      mode: "apply",
      detail: "Starting",
    });
    await act(async () =>
      newFinish(
        pipelineJobSnapshot({ id: "new", status: "ok", result: RESULT }),
      ),
    );
    expect(result.current.splitting).toEqual({});
    expect(refreshDocumentProject).toHaveBeenCalledWith(PATH);
  });
});

describe("split cancellation on the source card", () => {
  function SplitCard() {
    const source = usePrepareSources({
      projectPath: PATH,
      tracks,
      isPlaying: false,
      activityJob: null,
      canIngest: true,
      mayManage: true,
    });
    return (
      <SourceCard
        index={1}
        name="Maya"
        fileName="maya.wav"
        canSplit={!source.splitting.maya}
        state={source.splitting.maya ? "splitting" : "ready"}
        splitDetail={source.splitting.maya?.detail}
        onName={(name) => source.actions.onName("maya", name)}
        onRemove={() => source.actions.onRemove("maya")}
        onSplit={() => source.runSplitRequest(splitCall("maya"))}
        onCancelSplit={() => source.actions.onCancelSplit("maya")}
      />
    );
  }

  it("keeps the card busy until the late accepted cancellation is terminal", async () => {
    let accept!: (
      job: Awaited<ReturnType<typeof startSplitSpeakersJob>>,
    ) => void;
    let finish!: (job: Awaited<ReturnType<typeof followJobToOk>>) => void;
    vi.mocked(startSplitSpeakersJob).mockReturnValueOnce(
      new Promise((resolve) => {
        accept = resolve;
      }),
    );
    vi.mocked(followJobToOk).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    vi.mocked(cancelPipelineRun).mockResolvedValue(pipelineJobSnapshot());
    render(<SplitCard />, { wrapper });
    await userEvent.click(
      screen.getByRole("button", { name: "Split speakers for Maya" }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Cancel splitting Maya" }),
    );
    expect(
      screen.queryByRole("button", { name: "Split speakers for Maya" }),
    ).toBeNull();
    await act(async () =>
      accept(pipelineJobSnapshot({ id: "late-card", kind: "split_speakers" })),
    );
    expect(cancelPipelineRun).toHaveBeenCalledWith("late-card");
    expect(
      screen.queryByRole("button", { name: "Split speakers for Maya" }),
    ).toBeNull();
    await act(async () =>
      finish(pipelineJobSnapshot({ id: "late-card", status: "cancelled" })),
    );
    expect(
      screen.getByRole("button", { name: "Split speakers for Maya" }),
    ).toBeVisible();
    expect(startSplitSpeakersJob).toHaveBeenCalledTimes(1);
  });

  it("reports a refused cancellation and allows cancelling that running job again", async () => {
    let finish!: (job: Awaited<ReturnType<typeof followJobToOk>>) => void;
    vi.mocked(followJobToOk).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    vi.mocked(cancelPipelineRun)
      .mockRejectedValueOnce(new Error("lost response"))
      .mockResolvedValueOnce(pipelineJobSnapshot());
    render(<SplitCard />, { wrapper });
    await userEvent.click(
      screen.getByRole("button", { name: "Split speakers for Maya" }),
    );
    await waitFor(() => expect(followJobToOk).toHaveBeenCalledTimes(1));
    await userEvent.click(
      screen.getByRole("button", { name: "Cancel splitting Maya" }),
    );
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Could not cancel splitting. Try again.",
      ),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Cancel splitting Maya" }),
    );
    expect(cancelPipelineRun).toHaveBeenCalledTimes(2);
    await act(async () => finish(pipelineJobSnapshot({ status: "cancelled" })));
  });

  it("completes an applied split when a late cancellation arrives with a committed result", async () => {
    const announce = vi.fn();
    useDawStore.setState({ announceStatus: announce });
    let finishReject!: (err: unknown) => void;
    vi.mocked(followJobToOk).mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          finishReject = reject;
        }),
    );
    vi.mocked(cancelPipelineRun).mockResolvedValue(pipelineJobSnapshot());
    const { result } = setup();
    await act(async () => {
      result.current.runSplitRequest(splitCall("maya"));
    });
    await waitFor(() => expect(result.current.splitting.maya).toBeDefined());
    act(() => result.current.actions.onCancelSplit("maya"));
    await act(async () => {
      finishReject(
        new JobCancelledError(
          pipelineJobSnapshot({
            id: "split-1",
            kind: "split_speakers",
            status: "cancelled",
            result: RESULT,
          }),
          "Cancelled after commit",
        ),
      );
    });
    await waitFor(() => expect(result.current.splitting).toEqual({}));
    expect(refreshDocumentProject).toHaveBeenCalledWith(PATH);
    expect(announce).toHaveBeenCalledWith(
      expect.stringContaining("Speaker 1"),
      { undo: "h2" },
    );
  });
});

describe("failed split queue on project reopen", () => {
  it("retires the failed card and its old retry action on a new epoch", async () => {
    const needed = new ApiError("model needed", "model_needed", 409, {
      id: "speaker-ecapa",
      variant: null,
      label: "Speaker model",
      purpose: "speaker recognition and split",
      size: "~25 MB",
      sizeBytes: null,
      state: "missing",
    });
    vi.mocked(startSplitSpeakersJob)
      .mockRejectedValueOnce(needed)
      .mockRejectedValueOnce(needed);
    vi.mocked(followJobToOk).mockRejectedValueOnce(new Error("Out of memory"));
    function Cards() {
      const source = usePrepareSources({
        projectPath: PATH,
        tracks,
        isPlaying: false,
        activityJob: null,
        canIngest: true,
        mayManage: true,
      });
      return (
        <>
          {tracks.map((track, index) => {
            const failed = source.splitFailed[track.id];
            const need = source.splitNeeds[track.id];
            const progress = source.splitting[track.id];
            return (
              <SourceCard
                key={track.id}
                index={index + 1}
                name={track.id}
                fileName={`${track.id}.wav`}
                canSplit={!progress && !failed && !need}
                state={
                  failed || need ? "failed" : progress ? "splitting" : "ready"
                }
                cause={failed}
                splitDetail={progress?.detail}
                modelAsk={need ? <ModelNeedRow model={need} /> : undefined}
                onName={(name) => source.actions.onName(track.id, name)}
                onRemove={() => source.actions.onRemove(track.id)}
                onSplit={() => source.runSplitRequest(splitCall(track.id))}
                onRetry={() => source.actions.onRetry(track.id)}
              />
            );
          })}
        </>
      );
    }
    const { rerender } = render(<Cards />, { wrapper });
    await userEvent.click(
      screen.getByRole("button", { name: "Split speakers for maya" }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Split speakers for joss" }),
    );
    api.current = SPEAKER_IN;
    rerender(<Cards />);
    expect(
      await screen.findByText("Another split did not finish. Try again."),
    ).toBeVisible();
    expect(startSplitSpeakersJob).toHaveBeenCalledTimes(3);
    act(() =>
      useDawStore.setState({
        projectEpoch: useDawStore.getState().projectEpoch + 1,
      }),
    );
    expect(
      screen.queryByText("Another split did not finish. Try again."),
    ).toBeNull();
    expect(
      screen.getByRole("button", { name: "Split speakers for joss" }),
    ).toBeVisible();
    expect(startSplitSpeakersJob).toHaveBeenCalledTimes(3);
  });
});
