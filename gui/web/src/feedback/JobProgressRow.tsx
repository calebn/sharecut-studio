import { useState } from "react";
import { cancelPipelineRun } from "../api";
import { useNowSec } from "../hooks/useNowSec";
import { StatusRow } from "../system/StatusRow";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { errorMessage } from "../utils/apiError";
import {
  pipelineProgressPercent,
  pipelineUnitNoun,
  pipelineUnitsLabel,
  staleUpdateLabel,
} from "../utils/pipelineProgress";
import { formatTimeShort } from "../utils/time";

/** A running export job with its progress and Cancel; `job` is null while it starts. */
export function JobProgressRow({
  title,
  job,
  cancellingCopy,
  onCancelFailed,
  stopLabel = "Cancel",
  startingCopy = "Starting export…",
}: {
  readonly title: string;
  readonly job: PipelineJobSnapshot | null;
  readonly cancellingCopy: string;
  readonly onCancelFailed: (message: string) => void;
  readonly stopLabel?: string;
  readonly startingCopy?: string;
}) {
  const [stopping, setStopping] = useState<string>();
  const now = useNowSec(true);
  const cancelling = job !== null && stopping === job.id;
  const detail = [
    cancelling ? cancellingCopy : (job?.message ?? startingCopy),
    pipelineUnitsLabel(job, pipelineUnitNoun(job?.kind)),
    job && `Elapsed ${formatTimeShort(job.elapsed_sec)}`,
    staleUpdateLabel(job?.last_progress_at, now),
  ]
    .filter(Boolean)
    .join(" · ");
  const percent = pipelineProgressPercent(job);
  async function cancel() {
    if (!job || cancelling) return;
    setStopping(job.id);
    try {
      await cancelPipelineRun(job.id);
    } catch (error) {
      setStopping(undefined);
      onCancelFailed(errorMessage(error));
    }
  }
  return (
    <StatusRow
      state="running"
      title={title}
      detail={detail}
      progress={percent === null ? undefined : percent / 100}
      action={{
        label: stopLabel,
        onAction: () => void cancel(),
        disabledReason: !job
          ? "The export is still starting."
          : cancelling
            ? `Already ${stopLabel === "Stop" ? "stopping" : "cancelling"}.`
            : undefined,
      }}
    />
  );
}
