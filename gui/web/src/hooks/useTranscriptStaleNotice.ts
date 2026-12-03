import { useEffect, useState } from "react";
import { canRefreshMix, isGuestSession } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { isPipelineSlotBusy } from "../utils/pipeline";
import { useStaleRenderBreakdown } from "./useStaleRenderBreakdown";

export const NOTICE_SETTLE_MS = 3000;

export function useTranscriptStaleNotice(): boolean {
  const project = useDawStore((s) => s.project);
  const projectPath = useDawStore((s) => s.projectPath);
  const guestMode = useDawStore((s) => s.guestMode);
  const shareCapabilities = useDawStore((s) => s.shareCapabilities);
  const projectEpoch = useDawStore((s) => s.projectEpoch);
  const renderBusy = useDawStore((s) => s.renderPreviewBusy);
  const slotBusy = useDawStore(
    (s) =>
      isPipelineSlotBusy(s.pipelineJob) || isPipelineSlotBusy(s.activityJob),
  );
  const breakdown = useStaleRenderBreakdown(project);
  const candidate =
    project != null &&
    breakdown.reconcileStale &&
    !breakdown.renderBehind &&
    !renderBusy &&
    !slotBusy &&
    canRefreshMix(projectPath, guestMode, shareCapabilities) &&
    !isGuestSession(projectPath, guestMode);
  const [settledEpoch, setSettledEpoch] = useState<number | null>(null);

  useEffect(() => {
    if (!candidate) return;
    const timer = window.setTimeout(
      () => setSettledEpoch(projectEpoch),
      NOTICE_SETTLE_MS,
    );
    return () => {
      window.clearTimeout(timer);
      setSettledEpoch(null);
    };
  }, [candidate, projectEpoch]);

  return candidate && settledEpoch === projectEpoch;
}
