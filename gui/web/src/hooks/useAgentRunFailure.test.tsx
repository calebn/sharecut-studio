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
      "Pipeline failed. The transcript isn't checked yet. Check it, then try again.",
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

  expect(toast()?.message).toBe("Export failed. File exists.");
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
