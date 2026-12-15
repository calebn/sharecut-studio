import { loadPipelineConfig, startPipelineRun } from "../../../api";
import { runOptions } from "../../../stages/prepare/usePrepareRun";
import { useDawStore } from "../../../state/dawStore";
import { currentMediaKey, recordJobMedia } from "../../../state/jobMedia";
import { isModelNeeded } from "../../../utils/apiError";

export type TranscribeStart = "started" | "needsModel";

export async function startTranscription(
  projectPath: string,
): Promise<TranscribeStart> {
  const mediaKey = currentMediaKey();
  const cfg = await loadPipelineConfig(projectPath);
  try {
    const job = await startPipelineRun(
      projectPath,
      runOptions(cfg, "run", false),
    );
    recordJobMedia(job.id, mediaKey);
    useDawStore.getState().setPipelineJob(job);
    return "started";
  } catch (error) {
    if (isModelNeeded(error)) return "needsModel";
    throw error;
  }
}
