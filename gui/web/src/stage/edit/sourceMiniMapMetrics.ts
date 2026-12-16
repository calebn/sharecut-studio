import type { ClipRow } from "../../types/project";

export interface SourceMiniMapMetrics {
  startSec: number;
  endSec: number;
  durationSec: number;
  leftPct: number;
  widthPct: number;
  percentUsed: number;
  rangeText: string;
  summary: string;
}

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

function formatSeconds(sec: number): string {
  return String(Number(sec.toFixed(2)));
}

/** Computes the used source slice percentages and labels inside `[0, source_duration_sec]`. */
export function sourceMiniMapMetrics(
  clip: Pick<ClipRow, "source_start" | "source_end" | "source_duration_sec">,
): SourceMiniMapMetrics | null {
  const durationSec = clip.source_duration_sec;
  if (
    durationSec === null ||
    !Number.isFinite(durationSec) ||
    durationSec <= 0
  ) {
    return null;
  }
  const rawStart = Number.isFinite(clip.source_start) ? clip.source_start : 0;
  const rawEnd = Number.isFinite(clip.source_end) ? clip.source_end : rawStart;
  const startSec = clamp(rawStart, 0, durationSec);
  const endSec = clamp(rawEnd, startSec, durationSec);
  const usedSec = endSec - startSec;
  const leftPct = (startSec / durationSec) * 100;
  const widthPct = (usedSec / durationSec) * 100;
  const percentUsed = Math.round((usedSec / durationSec) * 100);
  const startLabel = formatSeconds(startSec);
  const endLabel = formatSeconds(endSec);
  const totalLabel = formatSeconds(durationSec);
  const rangeText = `${startLabel}–${endLabel} s of ${totalLabel} s (${percentUsed}%)`;
  const summary = `Used source: ${startLabel} to ${endLabel} s of ${totalLabel} s (${percentUsed}%)`;
  return {
    startSec,
    endSec,
    durationSec,
    leftPct,
    widthPct,
    percentUsed,
    rangeText,
    summary,
  };
}
