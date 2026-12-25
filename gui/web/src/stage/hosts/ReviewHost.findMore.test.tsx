import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  loadPipelineConfig,
  loadTranscriptCheck,
  startPipelineRun,
} from "../../api";
import type { Question } from "../../feedback/ask";
import { useDawStore } from "../../state/dawStore";
import { answerQuestions } from "../../test/ask";
import { first } from "../../test/at";
import { expectTip } from "../../test/expectTip";
import { EXPORT_PRESETS } from "../../test/exportPresets";
import { minimalProject, pendingEditView } from "../../test/fixtures";
import {
  modelStatus,
  registryRows,
  renderWithLanding,
} from "../../test/renderWithModels";
import type {
  PipelineConfigResponse,
  PipelineJobSnapshot,
} from "../../types/pipeline";
import { ApiError } from "../../utils/apiError";
import { FindMoreFlowProvider } from "./findMoreFlow";
import { ReviewHost } from "./ReviewHost";

const PATH = "/tmp/find-more/episode.sharecut";
const confirm = vi.fn<(question: Question) => boolean | null>();

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  loadPipelineConfig: vi.fn(),
  loadTranscriptCheck: vi.fn(),
  startPipelineRun: vi.fn(),
}));

const config = (intensity = "aggressive") =>
  ({
    defaults: {},
    config: { tighten: { intensity, enabled: false } },
    enabled_steps: [],
    unattended: true,
    steps: [],
    params: [],
    components: {},
    step_names: [],
    export_presets: EXPORT_PRESETS,
  }) as PipelineConfigResponse;

const job = (over: Partial<PipelineJobSnapshot> = {}): PipelineJobSnapshot => ({
  id: "job1",
  project_path: PATH,
  from_step: null,
  only_step: "analyze_fillers_pauses",
  kind: "pipeline",
  status: "running",
  current: null,
  total: null,
  message: null,
  error: null,
  elapsed_sec: 0,
  steps: [],
  ...over,
});

const hit = pendingEditView({
  id: "f1",
  kind: "filler",
  review_required: false,
});
const heardUtterance = {
  track_id: "host",
  speaker: "Jon",
  start: 0,
  end: 10,
  text: "",
  mappable: true,
  words: [],
};
const button = () => screen.findByRole("button", { name: "Find more" });

function mount(pending = [hit], guestMode: string | null = null) {
  useDawStore.getState().hydrate(
    PATH,
    minimalProject({
      pending_edits: pending,
      transcript: { utterances: [heardUtterance] },
    }),
  );
  useDawStore.setState({
    stage: "review",
    reviewSection: "queue",
    guestMode,
    pipelineJob: null,
    activityJob: null,
    debleedJob: null,
  });
  return renderWithLanding(
    <FindMoreFlowProvider>
      <ReviewHost />
    </FindMoreFlowProvider>,
    { status: modelStatus(registryRows()) },
  );
}

const setJob = (next: PipelineJobSnapshot | null) =>
  act(() => useDawStore.getState().setPipelineJob(next));

const openDetails = () =>
  userEvent.click(
    screen.getByRole("button", {
      name: "Details for Could not find more suggestions",
    }),
  );

const pendingCheck = () =>
  vi
    .mocked(loadTranscriptCheck)
    .mockImplementation(async () => checkStatus("pending"));

const GATE = "The transcript isn't checked yet. Check it, then try again.";

const checkStatus = (status: "pending" | "done") => ({
  status,
  clear: status !== "pending",
  fingerprint: "fp",
  notes: "",
  updated_at: `${status}-at`,
  hint: "Run podcast transcript refine-done.",
  low_confidence_words: 0,
  low_confidence_threshold: 0.7,
  stale: false,
  mode: "waive_unattended" as const,
  source: "user" as const,
});

beforeEach(() => {
  vi.mocked(loadTranscriptCheck)
    .mockReset()
    .mockImplementation(async () => checkStatus("done"));
  answerQuestions(confirm.mockReset().mockReturnValue(true));
  vi.mocked(loadPipelineConfig)
    .mockReset()
    .mockImplementation(async () => config());
  vi.mocked(startPipelineRun)
    .mockReset()
    .mockImplementation(async () => job());
});

describe("Find more in the Review host", () => {
  it("reruns only the filler step with the saved How tight", async () => {
    mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await waitFor(() =>
      expect(startPipelineRun).toHaveBeenCalledWith(
        PATH,
        expect.objectContaining({
          onlyStep: "analyze_fillers_pauses",
          useWorkingSet: false,
          config: expect.objectContaining({
            tighten: expect.objectContaining({
              intensity: "aggressive",
              enabled: true,
            }),
          }),
        }),
      ),
    );
    expect(confirm).not.toHaveBeenCalled();
    await waitFor(() =>
      expect(useDawStore.getState().pipelineJob?.id).toBe("job1"),
    );
    expect(await screen.findByText("Finding more suggestions")).toBeVisible();
  });

  it("asks before replacing pending hits, and declining sends nothing", async () => {
    confirm.mockReturnValueOnce(false);
    mount();
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
    expect(first(first(confirm.mock.calls)).message).toContain(
      "the 1 undecided suggestion",
    );
    expect(startPipelineRun).not.toHaveBeenCalled();
    await userEvent.click(await button());
    await waitFor(() => expect(startPipelineRun).toHaveBeenCalledTimes(1));
  });

  it("is disabled with the reason while the pipeline slot is busy", async () => {
    mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    setJob(job({ id: "other", only_step: null }));
    expect(await button()).toBeDisabled();
    expectTip(await button(), "Wait for the current action to finish.");
  });

  it.each(["Remove bleed", "Turn off bleed removal"])(
    "names the bleed removal job (%s) as why it is off, without asking to wait",
    async (label) => {
      mount([]);
      await waitFor(async () => expect(await button()).toBeEnabled());
      act(() =>
        useDawStore
          .getState()
          .setActivityJob(job({ id: "d", kind: "debleed", label })),
      );
      expect(await button()).toBeDisabled();
      expect(await button()).toHaveAccessibleDescription(
        "Find more is off until the bleed removal job ends.",
      );
      expect(
        screen.queryByText("Wait for the current action to finish."),
      ).toBeNull();
    },
  );

  it("stays off while the bleed removal runs behind another job", async () => {
    mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    act(() => {
      const store = useDawStore.getState();
      store.setActivityJob(job({ id: "a1", kind: "agent" }));
      store.setDebleedJob(job({ id: "d", kind: "debleed" }));
    });
    expect(await button()).toHaveAccessibleDescription(
      "Find more is off until the bleed removal job ends.",
    );
  });

  it("does not call an assistant's pipeline run finding suggestions", async () => {
    mount([]);
    setJob(job({ id: "a", agent_run: true, current: 2, total: 5 }));
    expect(await screen.findByText("Running the pipeline")).toBeVisible();
    expect(screen.queryByText("Finding suggestions")).toBeNull();
  });

  it("names a transcription an assistant's run is doing", async () => {
    mount([]);
    setJob(job({ id: "a", agent_run: true, only_step: "transcribe_tracks" }));
    expect(await screen.findByText("Transcribing")).toBeVisible();
    expect(screen.queryByText("Running the pipeline")).toBeNull();
  });

  it("shows another running pipeline job as the top Job row with its percent", async () => {
    mount([]);
    setJob(job({ id: "prep", only_step: null, current: 2, total: 5 }));
    expect(await screen.findByText("Finding suggestions")).toBeVisible();
    expect(screen.getByText("40%")).toBeVisible();
    setJob(job({ id: "prep", status: "ok" }));
    await waitFor(() =>
      expect(screen.queryByText("Finding suggestions")).toBeNull(),
    );
  });

  const WHISPER_NEEDED = () =>
    new ApiError("Needs the model.", "model_needed", 409, {
      id: "whisper",
      variant: null,
      label: "Whisper",
      purpose: "transcription",
      size: "~1.6 GB",
      sizeBytes: null,
      state: "missing",
    });

  it("shows the Model need row in the job slot when a model is missing, with no dialog", async () => {
    vi.mocked(startPipelineRun).mockRejectedValueOnce(WHISPER_NEEDED());
    const { api } = mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    expect(
      await screen.findByText("Needs the transcription model"),
    ).toBeVisible();
    expect(screen.getByText("1.6 GB")).toBeVisible();
    expect(screen.queryByRole("dialog")).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Get the transcription model" }),
    );
    expect(api.download).toHaveBeenCalledWith(["whisper"], undefined);
  });

  it("runs Find more again by itself when the model lands, without asking again", async () => {
    vi.mocked(startPipelineRun).mockRejectedValueOnce(WHISPER_NEEDED());
    const { land } = mount([hit]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await screen.findByText("Needs the transcription model");
    expect(confirm).toHaveBeenCalledTimes(1);
    land("whisper");
    await waitFor(() => expect(startPipelineRun).toHaveBeenCalledTimes(2));
    expect(confirm).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect(screen.queryByText("Needs the transcription model")).toBeNull(),
    );
  });

  it("replays the refused options and takes fresh settings only on a new press", async () => {
    vi.mocked(startPipelineRun).mockRejectedValueOnce(WHISPER_NEEDED());
    const { land } = mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await screen.findByText("Needs the transcription model");
    vi.mocked(loadPipelineConfig).mockImplementation(async () =>
      config("conservative"),
    );
    land("whisper");
    await waitFor(() => expect(startPipelineRun).toHaveBeenCalledTimes(2));
    expect(startPipelineRun).toHaveBeenNthCalledWith(
      2,
      PATH,
      expect.objectContaining({
        config: expect.objectContaining({
          tighten: expect.objectContaining({ intensity: "aggressive" }),
        }),
        useWorkingSet: false,
      }),
    );
    act(() => useDawStore.setState({ pipelineJob: null, activityJob: null }));
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await waitFor(() => expect(startPipelineRun).toHaveBeenCalledTimes(3));
    expect(startPipelineRun).toHaveBeenNthCalledWith(
      3,
      PATH,
      expect.objectContaining({
        config: expect.objectContaining({
          tighten: expect.objectContaining({ intensity: "conservative" }),
        }),
      }),
    );
  });

  it("retires a model wait when the same project is reopened", async () => {
    vi.mocked(startPipelineRun).mockRejectedValueOnce(WHISPER_NEEDED());
    const { land } = mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await screen.findByText("Needs the transcription model");
    act(() => {
      useDawStore
        .getState()
        .hydrate("/tmp/find-more/other.sharecut", minimalProject());
      useDawStore.getState().hydrate(PATH, minimalProject());
    });
    land("whisper");
    await waitFor(() =>
      expect(screen.queryByText("Needs the transcription model")).toBeNull(),
    );
    expect(startPipelineRun).toHaveBeenCalledTimes(1);
  });

  it("still runs Find more when the model lands after the person left Review, and shows it on return", async () => {
    vi.mocked(startPipelineRun).mockRejectedValueOnce(WHISPER_NEEDED());
    const { land, rerender } = mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await screen.findByText("Needs the transcription model");
    const leave = (ui: ReactElement) =>
      rerender(<FindMoreFlowProvider>{ui}</FindMoreFlowProvider>);
    leave(<p>Deliver</p>);
    expect(screen.queryByText("Needs the transcription model")).toBeNull();
    land("whisper");
    await waitFor(() => expect(startPipelineRun).toHaveBeenCalledTimes(2));
    await waitFor(() =>
      expect(useDawStore.getState().pipelineJob?.id).toBe("job1"),
    );
    leave(<ReviewHost />);
    expect(await screen.findByText("Finding more suggestions")).toBeVisible();
    expect(screen.queryByText("Needs the transcription model")).toBeNull();
    expect(startPipelineRun).toHaveBeenCalledTimes(2);
  });

  it("shows the waiting row again when Review is reopened before the model lands", async () => {
    vi.mocked(startPipelineRun).mockRejectedValueOnce(WHISPER_NEEDED());
    const { rerender } = mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await screen.findByText("Needs the transcription model");
    rerender(
      <FindMoreFlowProvider>
        <p>Deliver</p>
      </FindMoreFlowProvider>,
    );
    rerender(
      <FindMoreFlowProvider>
        <ReviewHost />
      </FindMoreFlowProvider>,
    );
    expect(
      await screen.findByText("Needs the transcription model"),
    ).toBeVisible();
    expect(startPipelineRun).toHaveBeenCalledTimes(1);
  });

  it("shows the failure instead of looping when the model is refused again after it landed", async () => {
    vi.mocked(startPipelineRun)
      .mockRejectedValueOnce(WHISPER_NEEDED())
      .mockRejectedValueOnce(WHISPER_NEEDED());
    const { land } = mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await screen.findByText("Needs the transcription model");
    land("whisper");
    expect(
      await screen.findByText("Could not find more suggestions"),
    ).toBeVisible();
    expect(startPipelineRun).toHaveBeenCalledTimes(2);
  });

  it("shows the error of a failed job in the stage", async () => {
    mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await waitFor(() =>
      expect(useDawStore.getState().pipelineJob).not.toBeNull(),
    );
    setJob(job({ status: "error", error: "Aligner crashed." }));
    expect(
      await screen.findByText("Could not find more suggestions"),
    ).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: /Details/ }));
    expect(screen.getByText(/Aligner crashed/)).toBeVisible();
  });

  it("shows a failed start in the stage", async () => {
    vi.mocked(startPipelineRun).mockRejectedValueOnce(new Error("busy"));
    mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    expect(
      await screen.findByText("Could not find more suggestions"),
    ).toBeVisible();
  });

  it("starts one run for two quick presses", async () => {
    let release: (j: PipelineJobSnapshot) => void = () => undefined;
    vi.mocked(startPipelineRun).mockImplementationOnce(
      () => new Promise((resolve) => (release = resolve)),
    );
    mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    const find = await button();
    fireEvent.click(find);
    fireEvent.click(find);
    await waitFor(() => expect(startPipelineRun).toHaveBeenCalledTimes(1));
    await act(async () => release(job()));
    expect(startPipelineRun).toHaveBeenCalledTimes(1);
  });

  it("records a job started for a project the host has left", async () => {
    let release: (j: PipelineJobSnapshot) => void = () => undefined;
    vi.mocked(startPipelineRun).mockImplementationOnce(
      () => new Promise((resolve) => (release = resolve)),
    );
    mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await waitFor(() => expect(startPipelineRun).toHaveBeenCalledTimes(1));
    act(() =>
      useDawStore
        .getState()
        .hydrate("/tmp/other/b.project.json", minimalProject()),
    );
    await act(async () => release(job()));
    expect(useDawStore.getState().pipelineJob?.id).toBe("job1");
  });

  it("retries the settings on a press after the load failed", async () => {
    vi.mocked(loadPipelineConfig).mockRejectedValueOnce(new Error("blip"));
    mount([]);
    await waitFor(() => expect(loadPipelineConfig).toHaveBeenCalledTimes(1));
    expect(await button()).toBeEnabled();
    await userEvent.click(await button());
    await waitFor(() => expect(startPipelineRun).toHaveBeenCalledTimes(1));
  });

  it("says in a described note why it is disabled, and when How tight is unset", async () => {
    vi.mocked(loadPipelineConfig).mockImplementation(async () => ({
      ...config(),
      config: {},
    }));
    mount([]);
    const note = await screen.findByText(
      "Set How tight in Prepare Cleanup first.",
    );
    expect(await button()).toBeDisabled();
    expect(await button()).toHaveAttribute("aria-describedby", note.id);
  });

  it("announces a failed start", async () => {
    vi.mocked(startPipelineRun).mockRejectedValueOnce(new Error("busy"));
    mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await waitFor(() =>
      expect(useDawStore.getState().feedbackToast?.message).toBe(
        "Could not find more suggestions.",
      ),
    );
  });

  it("shows the hits the finished job added to the queue", async () => {
    mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await waitFor(() =>
      expect(useDawStore.getState().pipelineJob).not.toBeNull(),
    );
    setJob(job({ status: "ok" }));
    expect(screen.getByRole("button", { name: "All, 0" })).toBeVisible();
    // The server writes the hits and document sync delivers them to the store.
    act(() =>
      useDawStore.getState().hydrate(
        PATH,
        minimalProject({
          pending_edits: [{ ...hit, review_required: true }],
        }),
      ),
    );
    expect(await screen.findByRole("button", { name: "All, 1" })).toBeVisible();
  });

  it("counts only undecided hits in the confirm", async () => {
    mount([hit, pendingEditView({ id: "f2", kind: "filler", applied: true })]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
    expect(first(first(confirm.mock.calls)).message).toContain(
      "1 undecided suggestion ",
    );
  });

  it("has no Find more for a commenter and never fetches or starts", async () => {
    mount([], "comment");
    expect(screen.queryByRole("button", { name: "Find more" })).toBeNull();
    expect(loadPipelineConfig).not.toHaveBeenCalled();
    expect(startPipelineRun).not.toHaveBeenCalled();
  });

  it("has no Find more for a guest on a share key", async () => {
    mount([], "guest");
    expect(screen.queryByRole("button", { name: "Find more" })).toBeNull();
    expect(loadPipelineConfig).not.toHaveBeenCalled();
    expect(startPipelineRun).not.toHaveBeenCalled();
  });

  const gateRefusal = () =>
    new ApiError(
      "Run podcast transcript refine-done.",
      "transcript_refine_required",
      409,
    );

  it("shows the plain gate sentence and Check the transcript when the run is refused before it starts", async () => {
    vi.mocked(startPipelineRun).mockRejectedValueOnce(gateRefusal());
    pendingCheck();
    mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await screen.findByRole("region", { name: "Checks" });
    await userEvent.click(await button());
    await screen.findByRole("button", { name: "Check the transcript" });
    await openDetails();
    expect(screen.getByText(GATE)).toBeVisible();
    expect(document.body).not.toHaveTextContent(
      /A host can review the transcript|podcast transcript/,
    );
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Check the transcript" }),
    );
    expect(
      await screen.findByRole("heading", {
        name: "Check the transcript before cutting",
      }),
    ).toBeVisible();
  });

  it("shows the plain gate sentence and Check the transcript when the started job fails on the gate", async () => {
    pendingCheck();
    mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await screen.findByRole("region", { name: "Checks" });
    await userEvent.click(await button());
    await waitFor(() =>
      expect(useDawStore.getState().pipelineJob?.id).toBe("job1"),
    );
    setJob(
      job({
        status: "error",
        error: "Transcript refine is required. Run podcast-transcript-refine.",
        error_code: "transcript_refine_required",
      }),
    );
    await screen.findByRole("button", { name: "Check the transcript" });
    await openDetails();
    expect(screen.getByText(GATE)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    expect(
      screen.getByRole("button", { name: "Check the transcript" }),
    ).toBeVisible();
  });

  it("offers Try again with the plain sentence when the transcript is already checked", async () => {
    vi.mocked(loadTranscriptCheck).mockImplementation(async () =>
      checkStatus("done"),
    );
    vi.mocked(startPipelineRun).mockRejectedValueOnce(gateRefusal());
    mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await screen.findByRole("button", { name: "Try again" });
    await openDetails();
    expect(screen.getByText(GATE)).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Check the transcript" }),
    ).toBeNull();
  });

  it("leaves an ordinary run failure with its own text and Try again", async () => {
    vi.mocked(startPipelineRun).mockRejectedValueOnce(
      new ApiError("Disk is full.", "disk_full", 500),
    );
    mount([]);
    await waitFor(async () => expect(await button()).toBeEnabled());
    await userEvent.click(await button());
    await screen.findByRole("button", { name: "Try again" });
    await openDetails();
    expect(screen.getByText("Disk is full.")).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Check the transcript" }),
    ).toBeNull();
    expect(screen.getByRole("button", { name: "Try again" })).toBeVisible();
  });
});
