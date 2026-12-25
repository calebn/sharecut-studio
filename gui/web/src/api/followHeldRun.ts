import { useDawStore } from "../state/dawStore";
import { followDebleedJob } from "../state/debleedRuns";
import { seedStudioJob } from "../state/seedStudioJob";
import { loadPipelineStatus } from "./pipeline";

export async function followHeldRun(
  projectPath: string,
  ids: readonly string[],
): Promise<void> {
  const status = await loadPipelineStatus({
    signal: AbortSignal.timeout(5000),
  }).catch(() => null);
  const job = [...(status?.jobs ?? []), status?.job].find(
    (j) => j?.item_id && ids.includes(j.item_id),
  );
  const store = useDawStore.getState();
  if (!job || store.projectPath !== projectPath) return;
  if (job.kind !== "debleed") {
    seedStudioJob(job);
    return;
  }
  followDebleedJob(job.id);
  store.setDebleedJob(job);
  store.setActivityJob(job);
}
