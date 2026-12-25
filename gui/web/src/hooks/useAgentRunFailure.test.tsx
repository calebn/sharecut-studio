import { act, render } from "@testing-library/react";
import { beforeEach, expect, it } from "vitest";
import { StatusLive } from "../stage/frame/StatusLive";
import { useDawStore } from "../state/dawStore";
import { DawProvider } from "../state/store";
import {
  resetFeedbackRepeatForTests,
  uiProjectInitial,
} from "../state/uiSlice";
import { minimalProject, pipelineJobSnapshot } from "../test/fixtures";
import type { PipelineJobSnapshot } from "../types/pipeline";
import type { PendingEditView } from "../types/project";
import { agentRunAdvice, agentRunCause } from "../utils/agentRunCopy";
import { runningToast } from "../utils/debleedCopy";

const STARTED = runningToast("Running the pipeline in the background");

const failed = (over: Partial<PipelineJobSnapshot> = {}) =>
  pipelineJobSnapshot({
    id: "run",
    kind: "pipeline",
    status: "error",
    agent_run: true,
    error: "Transcript refine is required.",
    message: "Transcript refine is required.",
    error_code: "transcript_refine_required",
    ...over,
  });

const toast = () => useDawStore.getState().feedbackToast;

function mount() {
  render(
    <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
      <StatusLive />
    </DawProvider>,
  );
}

beforeEach(() => {
  resetFeedbackRepeatForTests();
  useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
  useDawStore.setState({
    ...uiProjectInitial(),
    pipelineJob: null,
    activityJob: null,
    activityRunningCount: 0,
    jobFeedback: new Map(),
    spokenJobResultIds: [],
    statusAnnouncement: "",
    feedbackToast: null,
  });
});

it("replaces the started toast with why the assistant's run failed", () => {
  mount();
  act(() => useDawStore.getState().announceStatus(STARTED));
  act(() => useDawStore.setState({ pipelineJob: failed() }));

  expect(toast()).toMatchObject({
    tone: "error",
    message:
      "Pipeline failed. The transcript isn't checked yet. Check it. Ask your assistant to run it again.",
  });
  expect(useDawStore.getState().statusAnnouncement).toBe(toast()?.message);
});

it("does not let a late started toast stand over the failure", () => {
  mount();
  act(() => useDawStore.setState({ pipelineJob: failed() }));
  act(() => useDawStore.getState().announceStatus(STARTED));

  expect(toast()?.message).toMatch(/^Pipeline failed\./);
});

it("names the export when that step failed, even with another job on the chip", () => {
  mount();
  act(() =>
    useDawStore.setState({
      pipelineJob: failed({
        error: "[Errno 17] File exists: ",
        message: "[Errno 17] File exists: ",
        error_code: null,
        steps: [
          {
            name: "export_deliverables",
            status: "error",
            elapsed_sec: 1,
            error: null,
          },
        ],
      }),
      activityJob: pipelineJobSnapshot({ id: "other", kind: "render_preview" }),
    }),
  );

  expect(toast()?.message).toBe(
    "Export failed. File exists. Ask your assistant to run it again.",
  );
});

it("says nothing more once dismissed, or for the host's own run", () => {
  mount();
  act(() =>
    useDawStore.setState({ pipelineJob: failed({ agent_run: false }) }),
  );
  expect(toast()).toBeNull();

  act(() => useDawStore.setState({ pipelineJob: failed() }));
  act(() => useDawStore.getState().dismissFeedbackToast(toast()!.id));
  act(() => useDawStore.setState({ pipelineJob: failed() }));
  expect(toast()).toBeNull();
});

const WOULD_REPLACE =
  "this run would replace hand-edited transcripts, which only the host can confirm (Studio Re-transcribe). Run the other steps with skip_steps=['transcribe_tracks']";
const REFUSED =
  "refusing to replace edited transcripts in an unattended run; re-transcription was requested for these edited transcripts: Host. Run attended (turn off Batch mode in Studio, or drop --unattended / PODCAST_BATCH) or click Studio Re-transcribe to replace them.";

const SHAPES: [string, string | null, string][] = [
  ["a would-replace refusal", "actor_not_permitted", WOULD_REPLACE],
  ["an overwrite refusal", "transcript_overwrite_refused", REFUSED],
  ["an unchecked transcript", "transcript_refine_required", "Run x_tool."],
  [
    "an unaccepted lineup",
    "align_accept_required",
    "Run `podcast align done`.",
  ],
  ["changed steps", "pipeline_run_changed", "Reject it and ask again."],
  [
    "a removed track",
    "track_not_found",
    "track x not found or has no media. Pick a track that has media.",
  ],
  ["a busy project", "project_busy", "The project is busy; try again."],
  ["unreadable files", "approval_files_unreadable", "Cannot read /a/b/c.wav"],
  ["a missing model", "model_needed", "Run: podcast bootstrap. Try again."],
  ["an unknown code", "brand_new_code", "Set skip_steps and retry."],
  ["no code and a path", null, "ffmpeg failed on /home/u/ep/a.wav"],
  ["no code and a machine word", null, "bad value for only_step: try again"],
  ["no code and a flag", null, "The disk is full. Re-run with --force."],
  ["no code and plain advice", null, "Upload failed. Please try again later."],
];

it.each(SHAPES)("words %s for the host", (_name, error_code, error) => {
  const job = failed({ error_code, error, message: error });
  for (const line of [
    agentRunCause(job),
    agentRunAdvice(job, false),
    agentRunAdvice(job, true),
  ]) {
    expect(line).not.toMatch(/try again|retry|report a problem from/i);
    expect(line).not.toMatch(/_|--|`|=|\/home|unattended|bootstrap/);
    expect(line).toMatch(/^[A-Z].*\.$/);
  }

  mount();
  act(() => useDawStore.setState({ pipelineJob: job }));
  expect(toast()?.message).toBe(
    `Pipeline failed. ${agentRunAdvice(job, false)}`,
  );
});

it("keeps the parts of an uncoded failure the host can read", () => {
  const job = failed({
    error_code: null,
    error: "the disk is full. Re-run with --force.",
    message: "the disk is full. Re-run with --force.",
  });
  expect(agentRunAdvice(job, false)).toBe(
    "The disk is full. Ask your assistant to run it again.",
  );
  expect(agentRunAdvice(job, true)).toBe(
    "The disk is full. It is still waiting in Review. Approve it again or reject it.",
  );
});

const waitingItem = () =>
  useDawStore.getState().hydrate(
    "/tmp/p.json",
    minimalProject({
      pending_edits: [{ id: "item" } as PendingEditView],
    }),
  );

it("says what the card says while the request still waits", () => {
  mount();
  act(() => {
    waitingItem();
    useDawStore.setState({
      pipelineJob: failed({
        item_id: "item",
        error_code: "actor_not_permitted",
        error: WOULD_REPLACE,
        message: WOULD_REPLACE,
      }),
    });
  });
  expect(toast()?.message).toBe(
    "Pipeline failed. This run would replace words you fixed by hand, which your assistant can't do. Reject it. To replace them yourself, open Prepare, then Advanced, open More on Transcribe each track, and choose Run again from here. The steps after it run again too.",
  );
});

it("names the command, not Run again from here, for a non-dialogue track", () => {
  mount();
  const command = "`podcast transcribe --project <episode> --track music`";
  act(() => {
    waitingItem();
    useDawStore.setState({
      pipelineJob: failed({
        item_id: "item",
        error_code: "actor_not_permitted",
        error: `only the host can confirm (Music: ${command})`,
      }),
    });
  });
  expect(toast()?.message).toContain(
    `To replace them yourself, run ${command}.`,
  );
  expect(toast()?.message).not.toContain("Run again from here");
});

it("does not tell the host to ask again for a run Studio retries after a download", () => {
  const job = failed({
    error_code: "model_needed",
    error_model: {
      id: "whisper",
      label: "Whisper",
      size: "75 MB",
    } as PipelineJobSnapshot["error_model"],
  });
  mount();
  act(() => useDawStore.setState({ pipelineJob: job }));

  expect(toast()?.message).toMatch(
    /Download it\. Studio then runs it again\.$/,
  );
  expect(toast()?.message).not.toMatch(/assistant/);
});

it.each([
  ["Running the pipeline in the background"],
  ["Transcribing Guest in the background"],
  ["Transcribing in the background"],
])("takes down '%s' once that run finishes", (reason) => {
  mount();
  act(() => useDawStore.getState().announceStatus(runningToast(reason)));
  act(() =>
    useDawStore.setState({ pipelineJob: failed({ status: "running" }) }),
  );
  expect(toast()).not.toBeNull();

  act(() => useDawStore.setState({ pipelineJob: failed({ status: "ok" }) }));
  expect(toast()).toBeNull();
});

it("keeps a toast that also says why another item was held", () => {
  const both = `${runningToast("Transcribing Guest in the background")} Transcribe Host is held: another job is running.`;
  mount();
  act(() => useDawStore.getState().announceStatus(both));
  act(() => useDawStore.setState({ pipelineJob: failed({ status: "ok" }) }));

  expect(toast()?.message).toBe(both);
});

it("replaces a transcription's started toast with why it failed", () => {
  const job = failed();
  mount();
  act(() => useDawStore.setState({ pipelineJob: job }));
  act(() =>
    useDawStore
      .getState()
      .announceStatus(runningToast("Transcribing Guest in the background")),
  );

  expect(toast()?.tone).toBe("error");
});

it.each([
  [[], false, "Pipeline stopped."],
  [
    [{ name: "ingest_tracks", status: "ok", elapsed_sec: 1, error: null }],
    false,
    "Pipeline stopped. Finished steps stay and can be undone.",
  ],
  [[], true, "Pipeline stopped. It is still waiting in Review."],
])(
  "replaces the running toast when the run is stopped",
  (steps, waiting, line) => {
    mount();
    act(() => useDawStore.getState().announceStatus(STARTED));
    act(() => {
      if (waiting) waitingItem();
      useDawStore.setState({
        pipelineJob: failed({
          status: "cancelled",
          item_id: "item",
          error: null,
          error_code: null,
          message: "Pipeline was cancelled",
          steps,
        }),
      });
    });
    expect(toast()?.message).toBe(line);
    expect(useDawStore.getState().statusAnnouncement).toBe(line);
  },
);
