import { useState } from "react";
import { cancelPipelineRun } from "../../api";
import { useDebleedJob } from "../../hooks/useDebleedJob";
import { useDawStore } from "../../state/dawStore";
import { errorMessage } from "../../utils/apiError";
import { debleedTitle } from "../../utils/debleedCopy";
import { pipelineProgressPercent } from "../../utils/pipelineProgress";
import { FRAME_ALERT_PRIORITY, useFrameAlert } from "./useFrameAlert";

export function DebleedJobAlert() {
  const { live } = useDebleedJob();
  const onReview = useDawStore((s) => s.stage === "review");
  const job = onReview ? null : live;
  const [stopping, setStopping] = useState<string>();
  const isStopping = job !== null && stopping === job.id;
  const percent = pipelineProgressPercent(job);
  useFrameAlert(
    FRAME_ALERT_PRIORITY.offer,
    job
      ? {
          state: "running",
          title: debleedTitle(job),
          detail: isStopping
            ? "Stopping…"
            : percent === null
              ? undefined
              : `${percent}%`,
          progress: percent === null ? undefined : percent / 100,
          announcedElsewhere: true,
          action: {
            label: "Stop",
            name: "Stop bleed removal",
            disabledReason: isStopping ? "Already stopping." : undefined,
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
