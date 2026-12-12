import { followJobToOk, JobCancelledError, startPipelineRun } from "../api";
import { refreshDocumentProject } from "../document/applyDocumentUpdate";
import { canIngestMedia, isShareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { seedStudioJob } from "../state/seedStudioJob";
import { errorMessage, isAbortError } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import { registerCommand } from "./execute";
import { createSingleFlight } from "./singleFlight";
import type { ExecuteResult } from "./types";

const flight = createSingleFlight();

async function runExtractBleed(): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (!s.project || !s.projectPath) {
    return { status: "disabled", reason: "No project loaded" };
  }
  if (
    isShareProjectKey(s.projectPath) ||
    s.guestMode !== null ||
    !canIngestMedia(s.projectPath, s.guestMode, s.shareCapabilities)
  ) {
    return {
      status: "disabled",
      reason: "Host-only (not available on review links)",
    };
  }
  const projectPath = s.projectPath;
  const projectEpoch = s.projectEpoch;
  const beforeHead = s.project.history?.head_id ?? null;
  const isCurrentProject = () => {
    const live = useDawStore.getState();
    return (
      live.projectPath === projectPath && live.projectEpoch === projectEpoch
    );
  };
  const run = await flight.run(async (): Promise<ExecuteResult> => {
    let jobId: string | null = null;
    s.announceStatus(toastCopy("topology.extracting"));
    try {
      const job = await startPipelineRun(projectPath, {
        onlyStep: "debleed_tracks",
        useWorkingSet: false,
      });
      jobId = job.id;
      if (!isCurrentProject()) {
        useDawStore.getState().settleJobResult(job.id);
        return { status: "disabled", reason: "Project changed", told: true };
      }
      useDawStore.getState().expectJobResult(job.id);
      seedStudioJob(job);
      await followJobToOk(job.id, "Extract failed");
      if (!isCurrentProject()) {
        useDawStore.getState().settleJobResult(job.id);
        return { status: "disabled", reason: "Project changed", told: true };
      }
      await refreshDocumentProject(projectPath);
      if (!isCurrentProject()) {
        useDawStore.getState().settleJobResult(job.id);
        return { status: "disabled", reason: "Project changed", told: true };
      }
      const after = useDawStore.getState();
      const head = after.project?.history?.head_id ?? null;
      after.announceStatus(
        toastCopy("topology.extracted"),
        head && head !== beforeHead ? { undo: head } : undefined,
      );
      after.markJobResultsSpoken([job.id]);
      return { status: "ok" };
    } catch (error) {
      if (jobId !== null) useDawStore.getState().settleJobResult(jobId);
      if (isAbortError(error) || error instanceof JobCancelledError) {
        return {
          status: "disabled",
          reason: "Extract cancelled",
          told: true,
        };
      }
      const msg = errorMessage(error);
      if (isCurrentProject()) {
        useDawStore
          .getState()
          .announceStatus(toastCopy("action.failed", "Extract", msg), {
            tone: "error",
          });
      }
      return { status: "disabled", reason: msg, told: true };
    }
  }, "extract-bleed");
  return run.ran
    ? run.value
    : { status: "disabled", reason: "Bleed extraction is already running" };
}

/** Separate strong bleed across mixed tracks via debleed_tracks (#5839). */
export function registerTopologyExtractCommands(): void {
  registerCommand("track.extractBleed", () => runExtractBleed());
}
