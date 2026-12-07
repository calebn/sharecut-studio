import { useEffect, useRef } from "react";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { modelNeededOfJob, notDownloadedLine } from "../utils/apiError";
import { isTerminalJobStatus } from "../utils/pipeline";
import { MIX_FAILED_LABEL } from "../utils/staleRender";
import { AUTO_MIX_DEBOUNCE_MS } from "./useAutoRefreshMix";

export const MIX_START_SETTLE_MS = 2000;
export const MIX_END_SETTLE_MS = AUTO_MIX_DEBOUNCE_MS + 2000;
export const MIX_STALE_FAILURE_S = 30;
export const MIX_UPDATING_COPY = "Updating the mix";
export const MIX_READY_COPY = "Mix ready";
export const MIX_STOPPED_COPY = "Mix update stopped";
export const MIX_FAILED_COPY = `${MIX_FAILED_LABEL}.`;

type Session = {
  startTimer: ReturnType<typeof setTimeout> | null;
  startJobId: string | null;
  endTimer: ReturnType<typeof setTimeout> | null;
  spoken: boolean;
  last: "ok" | "cancelled";
};

function failureCopy(job: PipelineJobSnapshot): string {
  const model = modelNeededOfJob(job);
  return model
    ? `${MIX_FAILED_COPY} ${notDownloadedLine(model)}`
    : MIX_FAILED_COPY;
}

function isStaleFailure(job: PipelineJobSnapshot): boolean {
  const at = job.last_progress_at;
  return at != null && Date.now() / 1000 - at > MIX_STALE_FAILURE_S;
}

export function useMixUpdateAnnouncement(): void {
  const {
    activityJob,
    renderPreviewBusy,
    renderPreviewManual,
    renderPreviewOwnJobId,
    projectEpoch,
  } = useDaw((s) => ({
    activityJob: s.activityJob,
    renderPreviewBusy: s.renderPreviewBusy,
    renderPreviewManual: s.renderPreviewManual,
    renderPreviewOwnJobId: s.renderPreviewOwnJobId,
    projectEpoch: s.projectEpoch,
  }));
  const session = useRef<Session | null>(null);
  const epoch = useRef<number | null>(null);
  const handledIds = useRef(new Set<string>());
  const liveJobId = useRef<string | null>(null);

  const endSession = () => {
    const current = session.current;
    if (current?.startTimer) clearTimeout(current.startTimer);
    if (current?.endTimer) clearTimeout(current.endTimer);
    session.current = null;
  };

  useEffect(() => endSession, []);

  useEffect(() => {
    const job = activityJob?.kind === "render_preview" ? activityJob : null;
    const live = job != null && !isTerminalJobStatus(job.status);
    liveJobId.current = live ? job.id : null;
    if (epoch.current !== projectEpoch) {
      const firstRun = epoch.current === null;
      endSession();
      handledIds.current.clear();
      epoch.current = projectEpoch;
      if (job && !firstRun) {
        handledIds.current.add(job.id);
        return;
      }
    }
    if (job && handledIds.current.has(job.id)) return;
    if (job && renderPreviewManual) {
      handledIds.current.add(job.id);
      endSession();
      return;
    }
    const announce = (copy: string) =>
      useDawStore.getState().announceStatus(copy, { toast: false });

    if (live) {
      if (!session.current) {
        session.current = {
          startTimer: null,
          startJobId: null,
          endTimer: null,
          spoken: false,
          last: "ok",
        };
      }
      const current = session.current;
      if (current.endTimer) {
        clearTimeout(current.endTimer);
        current.endTimer = null;
      }
      if (!current.spoken && current.startJobId !== job.id) {
        if (current.startTimer) clearTimeout(current.startTimer);
        current.startJobId = job.id;
        current.startTimer = setTimeout(() => {
          current.startTimer = null;
          if (
            session.current !== current ||
            current.spoken ||
            liveJobId.current !== job.id
          ) {
            return;
          }
          current.spoken = true;
          announce(MIX_UPDATING_COPY);
        }, MIX_START_SETTLE_MS);
      }
      return;
    }

    const current = session.current;
    if (current?.startTimer) {
      clearTimeout(current.startTimer);
      current.startTimer = null;
      current.startJobId = null;
    }

    if (job?.status === "error") {
      handledIds.current.add(job.id);
      if (isStaleFailure(job)) return;
      endSession();
      if (job.id === renderPreviewOwnJobId) return;
      useDawStore
        .getState()
        .announceStatus(failureCopy(job), { tone: "error", toast: false });
      return;
    }

    if (!current) return;
    if (job) current.last = job.status === "cancelled" ? "cancelled" : "ok";
    if (renderPreviewBusy) {
      if (current.endTimer) {
        clearTimeout(current.endTimer);
        current.endTimer = null;
      }
      return;
    }
    if (current.endTimer) return;
    current.endTimer = setTimeout(() => {
      current.endTimer = null;
      if (session.current !== current) return;
      const { last, spoken } = current;
      endSession();
      if (!spoken) return;
      announce(last === "cancelled" ? MIX_STOPPED_COPY : MIX_READY_COPY);
    }, MIX_END_SETTLE_MS);
  }, [
    activityJob,
    renderPreviewBusy,
    renderPreviewManual,
    renderPreviewOwnJobId,
    projectEpoch,
  ]);
}
