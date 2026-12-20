import { isHostProjectKey } from "../api";
import { useDawStore } from "../state/dawStore";
import { isPipelineKindJob, isPipelineRunning } from "../utils/pipeline";
import { registerCommand } from "./execute";
import { createSingleFlight } from "./singleFlight";
import type { ExecuteResult } from "./types";
import {
  APPLY_RUNNING_REASON,
  applyButton,
  applyWordList,
} from "./wordListApply";

const applyFlight = createSingleFlight();

export function registerApplyWordListCommand(): void {
  registerCommand(
    "transcript.applyWordList",
    async (): Promise<ExecuteResult> => {
      const { projectPath, projectEpoch, pipelineJob } = useDawStore.getState();
      if (!isHostProjectKey(projectPath)) {
        return { status: "disabled", reason: "Apply is host-only" };
      }
      if (
        isPipelineKindJob(pipelineJob) &&
        isPipelineRunning(pipelineJob ?? undefined)
      ) {
        return { status: "disabled", reason: APPLY_RUNNING_REASON };
      }
      const result = await applyFlight.run(() =>
        applyWordList(
          { projectPath, projectEpoch },
          { returnFocus: applyButton },
        ),
      );
      if (!result.ran) {
        return { status: "disabled", reason: "Apply already in progress" };
      }
      return result.value === "failed"
        ? {
            status: "disabled",
            reason: "Couldn't apply the word list",
            told: true,
            outcome: "failed",
          }
        : { status: "ok" };
    },
  );
}
