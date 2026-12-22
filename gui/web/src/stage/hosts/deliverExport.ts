import {
  COMPRESSED_BYTES_PER_SECOND,
  type ExportOptions,
  type ExportState,
  type FormatOption,
  LOSSLESS_BYTES_PER_SECOND,
  WAV_BYTES_PER_SECOND,
} from "../../stages/deliver/deliverLogic";
import { lateCancelCopy } from "../../utils/pipeline";
import {
  pipelineProgressPercent,
  pipelineUnitsLabel,
  staleUpdateLabel,
} from "../../utils/pipelineProgress";
import { formatTimeShort } from "../../utils/time";
import type { ExportFlow } from "./exportFlowContext";
import { receiptCopy } from "./exportReceipt";
import {
  type ExportSettings,
  isLossless,
  loudnessTargetCopy,
  masterMeasuredCopy,
} from "./exportSettings";

function exportFormatOptions(settings: ExportSettings): FormatOption[] {
  return settings.choices.map(
    ({ key, label, spec, unavailableReason, guidance }) => ({
      id: key,
      label,
      ...(unavailableReason && { unavailableReason }),
      ...(guidance && { guidance }),
      bytesPerSecond:
        typeof spec.bitrate_kbps === "number"
          ? spec.bitrate_kbps * 125
          : key === "wav"
            ? WAV_BYTES_PER_SECOND
            : isLossless(key)
              ? LOSSLESS_BYTES_PER_SECOND
              : COMPRESSED_BYTES_PER_SECOND,
    }),
  );
}

export function exportOptionsOf(flow: ExportFlow): ExportOptions {
  const { settings, run } = flow;
  return {
    formats: settings ? exportFormatOptions(settings) : [],
    wavAlwaysWritten: settings?.wav ?? false,
    ...(settings?.wavUnavailableReason
      ? { blockedReason: settings.wavUnavailableReason }
      : {}),
    selected: flow.selected,
    loading: flow.loading,
    settingsError: flow.settingsError ?? undefined,
    loudnessNote:
      (settings && loudnessTargetCopy(settings.master)) ?? undefined,
    loudness: {
      choice: flow.loudness,
      defaultLufs: settings?.master.lufs,
      onChoice: flow.setLoudness,
    },
    onExportAgain:
      run.kind === "failed" || run.kind === "cancelled"
        ? flow.again
        : undefined,
  };
}

function exportWhen(finishedAt: number): string {
  const time = new Date(finishedAt).toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
  });
  return `at ${time}`;
}

const STARTING_REASON =
  "The export is still starting. Cancel once it has started.";
const CANCELLING_REASON = "Already cancelling the export.";
const CANCELLING_DETAIL =
  "Cancelling… If the master is still being prepared, the export stops once it is ready.";
const CANCELLED_NOTHING =
  "Export cancelled. Files from an earlier export are unchanged.";

export function wholeExportStateOf(
  flow: ExportFlow,
  settingsPending: boolean,
): ExportState {
  const whole = flow.completedWhole;
  if (!whole) return { phase: "never" };
  const published = {
    when: exportWhen(whole.finishedAt),
    exported: whole.request,
    measured: masterMeasuredCopy(whole.receipt.master) ?? undefined,
  };
  const summary = receiptCopy(whole.receipt);
  return whole.kind === "cancelled"
    ? { ...published, phase: "cancelled", detail: lateCancelCopy(summary) }
    : {
        ...published,
        phase: "done",
        settingsStatus: settingsPending ? "unknown" : flow.settingsStatus,
        summary,
      };
}

export function exportStateOf(
  flow: ExportFlow,
  nowSec: number,
  settingsPending = false,
): ExportState {
  const { run, job, needs } = flow;
  if (needs) {
    return { phase: "needs-model", model: needs };
  }
  switch (run.kind) {
    case "idle":
      return { phase: "never" };
    case "confirming":
      return { phase: "confirming" };
    case "running": {
      const units = pipelineUnitsLabel(
        job && job.current != null && job.total != null
          ? { current: Math.min(job.current, job.total), total: job.total }
          : job,
      );
      const stale = staleUpdateLabel(job?.last_progress_at, nowSec);
      const detail = [
        run.cancelling
          ? CANCELLING_DETAIL
          : (job?.message ?? "Starting export…"),
        units,
        `Elapsed ${formatTimeShort(job?.elapsed_sec ?? 0)}`,
        stale,
      ]
        .filter(Boolean)
        .join(" · ");
      const percent = pipelineProgressPercent(job);
      return {
        phase: "running",
        progress: percent === null ? null : percent / 100,
        detail,
        cancelReason: run.cancelling
          ? CANCELLING_REASON
          : run.jobId === null
            ? STARTING_REASON
            : undefined,
        cancelError: run.cancelError ?? undefined,
      };
    }
    case "done":
      if (run.receipt.kind === "part")
        return { phase: "part-done", summary: receiptCopy(run.receipt) };
      return flow.request
        ? {
            phase: "done",
            settingsStatus: settingsPending ? "unknown" : flow.settingsStatus,
            when: exportWhen(run.finishedAt),
            exported: flow.request,
            summary: receiptCopy(run.receipt),
            measured: masterMeasuredCopy(run.receipt.master) ?? undefined,
          }
        : { phase: "never" };
    case "failed":
      return { phase: "failed", cause: run.reason };
    case "cancelled":
      if (run.receipt?.kind === "part")
        return {
          phase: "part-done",
          summary: lateCancelCopy(receiptCopy(run.receipt)),
        };
      return {
        phase: "cancelled",
        detail: run.receipt
          ? lateCancelCopy(receiptCopy(run.receipt))
          : CANCELLED_NOTHING,
        ...(run.receipt && flow.request
          ? {
              when: exportWhen(run.finishedAt),
              exported: flow.request,
              measured: masterMeasuredCopy(run.receipt.master) ?? undefined,
            }
          : {}),
      };
  }
}
