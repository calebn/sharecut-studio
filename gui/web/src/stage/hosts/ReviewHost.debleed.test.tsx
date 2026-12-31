import { act, render, renderHook, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cancelPipelineRun } from "../../api";
import { useAutoRefreshMix } from "../../hooks/useAutoRefreshMix";
import { useDebleedJobFeedback } from "../../hooks/useDebleedJob";
import { usePipelineJob } from "../../hooks/usePipelineJob";
import { ReviewStage } from "../../review/ReviewStage";
import { useDawStore } from "../../state/dawStore";
import { holdMixForApproval, resetDebleedRuns } from "../../state/debleedRuns";
import { resetFeedbackRepeatForTests } from "../../state/uiSlice";
import { expectTip } from "../../test/expectTip";
import {
  minimalProject,
  pendingEditView,
  sampleTrack,
} from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import type { PipelineJobSnapshot } from "../../types/pipeline";
import { DebleedJobAlert } from "../frame/DebleedJobAlert";
import { FrameAlerts } from "../frame/FrameAlerts";
import { useReviewQueue } from "./useReviewQueue";

const wire = vi.hoisted(() => ({
  approve: vi.fn(),
  command: vi.fn(),
  reject: vi.fn(),
  status: vi.fn(),
}));
vi.mock("../../services/offlineQueue/offlineAttention", () => ({
  useRoomToneWaitIds: () => new Set<string>(),
  useOfflineAttention: () => ({
    pending: 0,
    conflicts: [],
    recoverySelection: null,
    status: "ready",
    loaded: true,
    settling: false,
  }),
  dismissAllConflicts: vi.fn(),
  refreshOfflineAttention: vi.fn(),
}));
vi.mock("../../api", async (original) => ({
  ...(await original<typeof import("../../api")>()),
  loadTranscriptCheck: vi.fn().mockRejectedValue(new Error("no check")),
  approveEdits: wire.approve,
  rejectEdits: wire.reject,
  cancelPipelineRun: vi.fn().mockResolvedValue({}),
  loadPipelineStatus: wire.status,
  openJobStream: () => ({ source: { close: () => {} } }),
}));
vi.mock("../../commands/pointer", async (original) => ({
  ...(await original<typeof import("../../commands/pointer")>()),
  executePointerCommand: wire.command,
}));

const PATH = "/tmp/debleed.json";
const SUMMARY = "Remove bleed from the dialogue tracks";

const job = (over: Partial<PipelineJobSnapshot> = {}): PipelineJobSnapshot => ({
  id: "job-1",
  item_id: "cmd_1",
  kind: "debleed",
  label: "Remove bleed",
  project_path: PATH,
  from_step: null,
  only_step: null,
  status: "running",
  current: 2,
  total: 5,
  message: "Removing bleed",
  error: null,
  elapsed_sec: 3,
  steps: [],
  ...over,
});

const item = pendingEditView({
  id: "cmd_1",
  type: "command",
  kind: "proposal",
  command_type: "DebleedTracks",
  author: "agent:claude-code",
  label: SUMMARY,
  track_id: "",
});

function App() {
  useDebleedJobFeedback();
  const queue = useReviewQueue();
  return <ReviewStage {...queue.stageProps} />;
}

const setJob = (next: PipelineJobSnapshot) =>
  act(async () => {
    const store = useDawStore.getState();
    store.setActivityJob(next);
    if (next.kind === "debleed") store.setDebleedJob(next);
    store.noteItemRuns([next]);
  });
const toast = () => useDawStore.getState().feedbackToast?.message;
const card = () => screen.getByRole("article");
const button = (name: string | RegExp) =>
  screen.queryByRole("button", { name });

async function open(refusal?: { code: string; reason: string }) {
  wire.approve.mockResolvedValue({
    queued: false,
    count: 0,
    historyHead: "h9",
    held: [{ id: "cmd_1", label: SUMMARY, ...refusal }],
  });
  render(<App />);
  await act(async () => {});
}

beforeEach(() => {
  vi.clearAllMocks();
  resetDebleedRuns();
  resetFeedbackRepeatForTests();
  stubViewportShell("desktop");
  useDawStore.getState().hydrate(
    PATH,
    minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      pending_edits: [item],
    }),
  );
  useDawStore.setState({
    feedbackToast: null,
    activityJob: null,
    debleedJob: null,
    itemRuns: new Map(),
    pipelineJob: null,
    stage: "review",
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("says bleed removal runs in the background and keeps Approve usable", async () => {
  await open({ code: "running", reason: "Removing bleed in the background" });
  await userEvent.click(screen.getByRole("button", { name: "Approve" }));
  expect(toast()).toBe(
    "Removing bleed in the background. You can keep working.",
  );
  expect(useDawStore.getState().feedbackToast?.undo).toBeNull();
  expect(card().textContent).not.toContain("in the background");
  expect(button("Approve")).toBeEnabled();
});

it("shows progress and Stop on a running item and refuses Reject", async () => {
  await open();
  await setJob(job());
  expect(card().textContent).toContain("Removing bleed");
  expect(screen.getByRole("progressbar")).toHaveAttribute(
    "aria-valuenow",
    "40",
  );
  expect(button(/^Approve/)).toBeNull();
  expect(button("Reject")).toBeGated();
  expectTip(button("Reject"), "Stop it first");
  await userEvent.click(screen.getByRole("button", { name: "Stop" }));
  expect(cancelPipelineRun).toHaveBeenCalledWith("job-1");
  expect(button("Stop")).toHaveAccessibleDescription("Already stopping.");
});

it.each(["Remove bleed", "Turn off bleed removal"])(
  "never calls a running %s job an export before its first message",
  async (label) => {
    await open();
    await setJob(job({ label, message: null }));
    expect(card().textContent).toContain("Elapsed");
    expect(card().textContent).not.toMatch(/export/i);
  },
);

it.each([
  ["cancelled", null, null, "Bleed removal stopped. Approve again to redo it."],
  [
    "error",
    "debleed_stale",
    "stale",
    "The recordings or transcript changed while bleed was being removed. Approve again to redo it.",
  ],
  [
    "error",
    null,
    "boom",
    "Bleed removal failed. Nothing changed. Approve again to retry.",
  ],
] as const)(
  "returns a %s job's card to normal with the reason",
  async (status, error_code, error, reason) => {
    await open();
    await setJob(job());
    await setJob(job({ status, error_code, error, message: error }));
    expect(card().textContent).toContain(reason);
    expect(button("Approve")).toBeEnabled();
    expect(button("Stop")).toBeNull();
    expect(toast()).toBe(reason);
    await setJob(job({ id: "other", kind: "render_preview", item_id: "" }));
    expect(card().textContent).toContain(reason);
  },
);

it.each([
  "job_slot_busy",
  "project_busy",
  "pending_edit_changed",
  "debleed_stale",
  "debleed_failed",
  "replay_not_applied",
  "approval_files_unreadable",
])("shows copy for a %s refusal and leaves Approve enabled", async (code) => {
  await open({ code, reason: "raw server words" });
  await userEvent.click(screen.getByRole("button", { name: "Approve" }));
  expect(card().textContent).not.toContain("raw server words");
  expect(button("Approve")).toBeEnabled();
});

it("does not announce a job that had already finished when the page opened", async () => {
  await open();
  await setJob(job({ status: "error", error_code: "debleed_stale" }));
  expect(card().textContent).toContain("Approve again to redo it");
  expect(toast()).toBeUndefined();
});

it("holds the automatic mix rebuild while an approval is being sent", async () => {
  wire.command.mockResolvedValue({ status: "ok" });
  useDawStore.getState().hydrate(
    PATH,
    minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      meta: { workspace: "/tmp", hydration: {} },
    } as never),
  );
  const release = holdMixForApproval();
  renderHook(() => useAutoRefreshMix(true));
  await act(async () => {});
  const held = wire.command.mock.calls.length;
  await act(async () => release());
  expect(held).toBe(0);
  expect(wire.command).toHaveBeenCalledWith("render.refreshMix", {
    auto: true,
  });
});

it.each([
  ["Removed bleed", 2, "Bleed removed on 2 tracks"],
  ["Removed bleed", 1, "Bleed removed on 1 track"],
  ["Turned on bleed removal", 1, "Turned on bleed removal"],
  ["Turned off bleed removal", 1, "Turned off bleed removal"],
])("toasts a finished job (%s) with Undo", async (message, count, said) => {
  await open();
  await setJob(job());
  await setJob(
    job({
      status: "ok",
      message,
      result: { debleed_tracks: count, history_head_id: "h2" },
    }),
  );
  expect(toast()).toBe(said);
  expect(useDawStore.getState().feedbackToast?.undo).toBe("h2");
});

it("names a running disable as turning bleed removal off", async () => {
  await open();
  await setJob(job({ label: "Turn off bleed removal" }));
  expect(card().textContent).toContain("Turning off bleed removal");
});

it("ignores the reject key while the item runs", async () => {
  wire.reject.mockResolvedValue({ queued: false, count: 1, historyHead: null });
  await open();
  await setJob(job());
  await userEvent.click(screen.getByRole("button", { name: /Remove bleed/ }));
  await userEvent.keyboard("x");
  expect(wire.reject).not.toHaveBeenCalled();
  await setJob(job({ status: "cancelled" }));
  await userEvent.click(screen.getByRole("button", { name: /Remove bleed/ }));
  await userEvent.keyboard("x");
  expect(wire.reject).toHaveBeenCalledWith(PATH, ["cmd_1"]);
});

function PolledApp() {
  const pipelineJob = useDawStore((s) => s.pipelineJob);
  const activityJob = useDawStore((s) => s.activityJob);
  const stage = useDawStore((s) => s.stage);
  const store = useDawStore.getState();
  usePipelineJob(pipelineJob, store.setPipelineJob, {
    projectPath: PATH,
    activityJob,
    setActivityJob: store.setActivityJob,
    setDebleedJob: store.setDebleedJob,
  });
  useDebleedJobFeedback();
  useAutoRefreshMix(true);
  const queue = useReviewQueue();
  return (
    <FrameAlerts>
      <DebleedJobAlert />
      {stage === "review" && <ReviewStage {...queue.stageProps} />}
    </FrameAlerts>
  );
}

const agentJob = job({
  id: "agent-1",
  item_id: undefined,
  kind: "agent",
  label: "export_transcript",
  project_path: "",
});

function reply(primary: PipelineJobSnapshot, jobs: PipelineJobSnapshot[]) {
  const running = jobs.filter((j) => j.status === "running").length;
  wire.status.mockResolvedValue({
    running: running > 0,
    job: primary,
    jobs,
    running_count: running,
  });
}

const tick = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

async function openPolled() {
  vi.useFakeTimers();
  wire.command.mockResolvedValue({ status: "ok" });
  useDawStore.getState().hydrate(
    PATH,
    minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      meta: { workspace: "/tmp", hydration: {} },
      pending_edits: [item],
    } as never),
  );
  reply(job(), [job()]);
  render(<PolledApp />);
  await tick(50);
  wire.command.mockClear();
  reply(agentJob, [job(), agentJob]);
  await tick(5100);
}

it.each([
  [
    "succeeds",
    {
      status: "ok",
      message: "Removed bleed",
      result: { debleed_tracks: 2, history_head_id: "h2" },
    },
    "Bleed removed on 2 tracks",
    "h2",
  ],
  [
    "goes stale",
    { status: "error", error_code: "debleed_stale" },
    "The recordings or transcript changed while bleed was being removed. Approve again to redo it.",
    null,
  ],
] as const)(
  "keeps a de-bleed that %s visible behind a primary agent job",
  async (_name, end, said, undo) => {
    await openPolled();
    expect(button("Stop")).not.toBeNull();
    expect(button("Reject")).toBeGated();
    expect(wire.command).not.toHaveBeenCalled();

    await act(async () => useDawStore.setState({ stage: "edit" }));
    expect(button("Stop bleed removal")).not.toBeNull();
    await act(async () => useDawStore.setState({ stage: "review" }));

    reply(agentJob, [job(end), agentJob]);
    await tick(5100);
    expect(toast()).toBe(said);
    expect(useDawStore.getState().feedbackToast?.undo).toBe(undo);
    expect(button("Stop")).toBeNull();
    if (!undo) expect(card().textContent).toContain(said);
  },
);

it("keeps the reason on the card when an export fails before it takes the item", async () => {
  await open();
  const error = "An original could not be fetched";
  await setJob(job({ kind: "export", status: "error", error, message: error }));
  expect(card().textContent).toContain(error);
  expect(button("Approve")).toBeEnabled();
});

it("drops the running card on a project switch without a toast", async () => {
  await open();
  await setJob(job());
  await act(async () =>
    useDawStore
      .getState()
      .hydrate("/tmp/other.json", minimalProject({ pending_edits: [item] })),
  );
  expect(button("Stop")).toBeNull();
  expect(toast()).toBeUndefined();
});

it("says a slot-busy refusal in words that stay true after the other job ends", async () => {
  await open({ code: "job_slot_busy", reason: "raw server words" });
  await userEvent.click(screen.getByRole("button", { name: "Approve" }));
  expect(card().textContent).toContain(
    "This did not start because a job was still running. Approve again when that job ends.",
  );
  expect(toast()).toBe(
    "This did not start because a job was still running. Approve again when that job ends.",
  );
});

it("drops an older failure when a newer approval is refused", async () => {
  await open({ code: "job_slot_busy", reason: "Another job is running" });
  await setJob(
    job({
      kind: "storage_sync",
      status: "error",
      error_code: "storage_recording_open",
      error: "Copy after the take stops.",
    }),
  );
  expect(card().textContent).toContain("Copy after the take stops.");
  await userEvent.click(screen.getByRole("button", { name: "Approve" }));
  expect(card().textContent).toContain("a job was still running");
  expect(card().textContent).not.toContain("Copy after the take stops.");
});

it("does not show a removed track's raw id", async () => {
  await open({ code: "track_not_found", reason: "Track 'gone' not found" });
  await userEvent.click(screen.getByRole("button", { name: "Approve" }));
  expect(card().textContent).toContain(
    "The track this change is for is no longer in the project. Reject it.",
  );
  expect(card().textContent).not.toContain("gone'");
});

it.each([
  "pipeline",
  "storage_sync",
  "storage_restore",
  "debleed",
  "a_kind_added_later",
])(
  "leaves the reason on the card of an approved %s job that failed",
  async (kind) => {
    await openPolled();
    const failed = job({
      id: "job-2",
      kind,
      status: "error",
      error_code: "storage_recording_open",
      error: "A recording is open. End it, then try again.",
    });
    // Behind a primary agent job and an older run of the same item.
    reply(agentJob, [
      failed,
      agentJob,
      job({ status: "error", error: "Older failure." }),
    ]);
    await tick(5100);
    expect(card().textContent).toContain("A recording is open.");
    expect(card().textContent).not.toContain("Older failure.");

    reply(agentJob, [job({ id: "job-3", kind }), agentJob]);
    await tick(5100);
    expect(card().textContent).not.toContain("A recording is open.");
  },
);
