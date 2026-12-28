import { useEffect, useRef } from "react";
import { useDaw } from "../state/useDaw";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { isPipelineRunning } from "../utils/pipeline";
import { useStableCallback } from "../utils/useStableCallback";
import type { VideoFilesJobKind } from "./runVideoFilesJob";

/**
 * The job on the camera files of *kind* that runs for this project now, also one that an earlier
 * visit started. *onEnded* runs once it is over.
 */
export function useRunningVideoJob(
  kind: VideoFilesJobKind,
  projectPath: string | undefined,
  onEnded: () => void,
): PipelineJobSnapshot | null {
  const job = useDaw((state) =>
    state.videoJob?.kind === kind &&
    state.videoJob.project_path === projectPath &&
    isPipelineRunning(state.videoJob)
      ? state.videoJob
      : null,
  );
  const ended = useStableCallback(onEnded);
  const running = job !== null;
  const wasRunning = useRef(false);
  useEffect(() => {
    if (wasRunning.current && !running) ended();
    wasRunning.current = running;
  }, [ended, running]);
  return job;
}
