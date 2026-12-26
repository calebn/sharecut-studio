import { useState } from "react";
import { cancelPipelineRun } from "../../api";
import { useDawStore } from "../../state/dawStore";
import type { PipelineJobSnapshot } from "../../types/pipeline";
import { errorMessage } from "../../utils/apiError";
import {
  jobFailureLine,
  pipelineProgressPercent,
} from "../../utils/pipelineProgress";
import { FRAME_ALERT_PRIORITY, useFrameAlert } from "./useFrameAlert";

/**
 * The export the host approved from a card. No export page owns the job and the card leaves
 * the queue when the render starts, so the frame shows its progress, Cancel and why it failed.
 */
export function HeldExportJobAlert() {
  const job = useDawStore((s) => {
    const held = (j: PipelineJobSnapshot | null) =>
      j?.item_id &&
      (j.kind === "export" || j.kind === "video_export") &&
      j.project_path === s.projectPath
        ? j
        : null;
    return held(s.activityJob) ?? held(s.videoJob);
  });
  const [stopping, setStopping] = useState<string>();
  const [dismissed, setDismissed] = useState<string>();
  const failed = job?.status === "error" && job.id !== dismissed;
  const running = job?.status === "queued" || job?.status === "running";
  const isStopping = job !== null && stopping === job.id;
  const percent = pipelineProgressPercent(job);
  useFrameAlert(
    failed ? FRAME_ALERT_PRIORITY.failed : FRAME_ALERT_PRIORITY.offer,
    job && failed
      ? {
          state: "failed",
          title: "Export failed",
          detail: jobFailureLine(job),
          announcedElsewhere: true,
          action: { label: "Dismiss", onAction: () => setDismissed(job.id) },
        }
      : job && running
        ? {
            state: "running",
            title: "Exporting",
            detail: isStopping ? "Cancelling…" : (job.message ?? undefined),
            progress: percent === null ? undefined : percent / 100,
            announcedElsewhere: true,
            action: {
              label: "Cancel",
              name: "Cancel export",
              disabledReason: isStopping ? "Already cancelling." : undefined,
              onAction: () => {
                setStopping(job.id);
                cancelPipelineRun(job.id).catch((error: unknown) => {
                  setStopping(undefined);
                  useDawStore
                    .getState()
                    .announceStatus(errorMessage(error), { tone: "error" });
                });
              },
            },
          }
        : null,
  );
  return null;
}
