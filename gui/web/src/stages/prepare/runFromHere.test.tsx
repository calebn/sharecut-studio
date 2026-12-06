import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { loadTranscriptVocabulary, startPipelineRun } from "../../api";
import { ModelsContext } from "../../models/useModels";
import { useDawStore } from "../../state/dawStore";
import { first } from "../../test/at";
import {
  minimalProject,
  pipelineJobSnapshot,
  sampleTrack,
} from "../../test/fixtures";
import { pipelineConfig } from "../../test/pipelineConfigFixture";
import {
  modelRow,
  modelStatus,
  modelsApi,
  registryRows,
} from "../../test/renderWithModels";
import { usePrepareModel } from "./usePrepareModel";

vi.mock("../../api", async (o) => ({
  ...(await o<typeof import("../../api")>()),
  startPipelineRun: vi.fn(),
  loadTranscriptVocabulary: vi.fn(),
}));
vi.mock("../../hooks/usePipelineWorkingSet", () => ({
  usePipelineWorkingSet: () => ({
    cfg: pipelineConfig(),
    loadError: null,
    saveError: null,
    saving: false,
    reload: vi.fn(),
    update: vi.fn(async () => true),
    fetchFresh: vi.fn(async () => pipelineConfig()),
  }),
}));
const start = vi.mocked(startPipelineRun);
const api = modelsApi({
  status: modelStatus(
    registryRows().map((r) =>
      r.id === "whisper" ? modelRow({ ...r, state: "installed" }) : r,
    ),
  ),
});
const wrapper = ({ children }: { children: ReactNode }) => (
  <ModelsContext.Provider value={api}>{children}</ModelsContext.Provider>
);
const P = "/tmp/test/episode.sharecut";
const utt = (id: string) =>
  ({
    track_id: id,
    speaker: id,
    start_sec: 0,
    end_sec: 1,
    text: "hi",
  }) as never;
const proj = (tracks: ReturnType<typeof sampleTrack>[], spoken: string[]) =>
  minimalProject({
    tracks,
    transcript: { utterances: spoken.map(utt) } as never,
  });
beforeEach(() => {
  vi.clearAllMocks();
  sessionStorage.clear();
  start.mockResolvedValue(
    pipelineJobSnapshot({ id: "j-new", status: "running" }),
  );
  vi.mocked(loadTranscriptVocabulary).mockResolvedValue({
    show_title: null,
    prompt_limit: null,
    prompt_primer: "",
    terms: [],
    guest_names: [],
    revision: "r",
    needs_retranscription: false,
    edited_tracks: [],
  } as never);
  useDawStore.setState({
    projectPath: P,
    pipelineJob: null,
    activityJob: null,
    ingestBusy: false,
    project: null,
  });
});

const A = sampleTrack({ id: "a" });
const B = sampleTrack({ id: "b" });

async function runFromHere(step: string) {
  useDawStore.setState({ project: proj([A, B], ["a"]) });
  const v = renderHook(() => usePrepareModel(), { wrapper });
  expect(v.result.current.view.phase).toBe("new-audio");
  start.mockResolvedValueOnce(
    pipelineJobSnapshot({ id: "j-from", status: "running" }),
  );
  await act(async () => {
    v.result.current.advanced.props.onRunFromHere(step);
  });
  act(() =>
    useDawStore.setState({
      pipelineJob: pipelineJobSnapshot({
        id: "j-from",
        status: "ok",
        steps: [{ name: step, status: "ok" }] as never,
      }),
    }),
  );
  return v.result;
}

describe("Run again from here and the audio an ok job covers", () => {
  it("a step after transcribe leaves the untranscribed source as new audio, with its plan", async () => {
    const result = await runFromHere("align_tracks");
    expect(first(start.mock.calls)[1]).toMatchObject({
      fromStep: "align_tracks",
    });
    expect(result.current.view.phase).toBe("new-audio");
    expect(
      result.current.view.rows.find((r) => r.id === "transcribe")?.action
        ?.label,
    ).toBe("Skip");
    expect(result.current.view.handoff.label).toBe("Process new audio");
  });

  it("from transcribe_tracks covers the audio", async () => {
    const result = await runFromHere("transcribe_tracks");
    expect(first(start.mock.calls)[1]).toMatchObject({
      fromStep: "transcribe_tracks",
      forceTranscribe: true,
    });
    expect(result.current.view.phase).toBe("done");
  });

  it("from any other step does not force a new transcription", async () => {
    await runFromHere("align_tracks");
    expect(first(start.mock.calls)[1]).toMatchObject({
      fromStep: "align_tracks",
      forceTranscribe: false,
    });
  });

  describe("while only an activity job holds the slot", () => {
    async function pressWhileBusy(step: string) {
      useDawStore.setState({
        project: proj([A, B], ["a"]),
        activityJob: pipelineJobSnapshot({ id: "j-busy", status: "running" }),
        statusAnnouncement: undefined,
      });
      const v = renderHook(() => usePrepareModel(), { wrapper });
      await act(async () => {
        v.result.current.advanced.props.onRunFromHere(step);
      });
      return v;
    }

    it("announces Transcribe and drops it, so the slot freeing starts nothing", async () => {
      await pressWhileBusy("transcribe_tracks");
      expect(start).not.toHaveBeenCalled();
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Another job is running. Try again when it finishes.",
      );
      await act(async () => useDawStore.setState({ activityJob: null }));
      expect(start).not.toHaveBeenCalled();
    });

    it("queues any other step and starts it when the slot frees", async () => {
      await pressWhileBusy("align_tracks");
      expect(start).not.toHaveBeenCalled();
      expect(useDawStore.getState().statusAnnouncement).toBeUndefined();
      await act(async () => useDawStore.setState({ activityJob: null }));
      await waitFor(() => expect(start).toHaveBeenCalledTimes(1));
      expect(first(start.mock.calls)[1]).toMatchObject({
        fromStep: "align_tracks",
      });
    });
  });
});
