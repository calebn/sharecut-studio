import { useEffect, useRef } from "react";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { modelNeededOfJob, notDownloadedLine } from "../utils/apiError";
import { isTerminalJobStatus } from "../utils/pipeline";
import { jobHeadline } from "../utils/pipelineProgress";
import { plainError } from "../utils/plainError";
import { AUTO_MIX_DEBOUNCE_MS } from "./useAutoRefreshMix";

export const MIX_START_SETTLE_MS = 2000;
export const MIX_END_SETTLE_MS = AUTO_MIX_DEBOUNCE_MS + 500;
export const MIX_UPDATING_COPY = "Updating the mix";
export const MIX_READY_COPY = "Mix ready";
export const MIX_STOPPED_COPY = "Mix update stopped";
export const MIX_FAILED_PREFIX = "The mix couldn't update. ";

type Session = {
  startTimer: ReturnType<typeof setTimeout> | null;
  endTimer: ReturnType<typeof setTimeout> | null;
  startDue: boolean;
  spoken: boolean;
  last: "ok" | "cancelled" | null;
};

function failureCopy(job: PipelineJobSnapshot): string {
  const model = modelNeededOfJob(job);
  const reason = model
    ? notDownloadedLine(model)
    : plainError(jobHeadline(job) ?? "");
  return `${MIX_FAILED_PREFIX}${reason}`.trim();
}

/**
 * Speaks one settled session per burst of automatic mix rebuilds: "Updating the
 * mix" only when the rebuild is still running after a short settle, then "Mix
 * ready" or "Mix update stopped" once it has been quiet. A rebuild that ends
 * first is never spoken. A failure is spoken at once, unless this tab's own
 * rebuild command already says it.
 */
export function useMixUpdateAnnouncement(): void {
  const { activityJob, renderPreviewBusy, renderPreviewManual, projectEpoch } =
    useDaw((s) => ({
      activityJob: s.activityJob,
      renderPreviewBusy: s.renderPreviewBusy,
      renderPreviewManual: s.renderPreviewManual,
      projectEpoch: s.projectEpoch,
    }));
  const session = useRef<Session | null>(null);
  const epoch = useRef<number | null>(null);
  const ownIds = useRef(new Set<string>());
  const handledIds = useRef(new Set<string>());
  const running = useRef(false);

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
    running.current = live;
    if (epoch.current !== projectEpoch) {
      endSession();
      ownIds.current.clear();
      handledIds.current.clear();
      epoch.current = projectEpoch;
      if (job) handledIds.current.add(job.id);
      return;
    }
    if (!job) return;
    if (renderPreviewBusy) ownIds.current.add(job.id);
    if (renderPreviewManual) {
      endSession();
      return;
    }
    const announce = (copy: string) =>
      useDawStore.getState().announceStatus(copy, { toast: false });

    if (live) {
      if (!session.current) {
        const opened: Session = {
          startTimer: null,
          endTimer: null,
          startDue: false,
          spoken: false,
          last: null,
        };
        opened.startTimer = setTimeout(() => {
          opened.startTimer = null;
          opened.startDue = true;
          if (running.current && !opened.spoken) {
            opened.spoken = true;
            announce(MIX_UPDATING_COPY);
          }
        }, MIX_START_SETTLE_MS);
        session.current = opened;
      }
      const current = session.current;
      if (current.endTimer) {
        clearTimeout(current.endTimer);
        current.endTimer = null;
      }
      if (current.startDue && !current.spoken) {
        current.spoken = true;
        announce(MIX_UPDATING_COPY);
      }
      return;
    }

    if (job.status === "error") {
      if (handledIds.current.has(job.id)) return;
      handledIds.current.add(job.id);
      endSession();
      if (ownIds.current.has(job.id)) return;
      useDawStore
        .getState()
        .announceStatus(failureCopy(job), { tone: "error", toast: false });
      return;
    }

    const current = session.current;
    if (!current) return;
    current.last = job.status === "cancelled" ? "cancelled" : "ok";
    if (renderPreviewBusy || current.endTimer) return;
    current.endTimer = setTimeout(() => {
      current.endTimer = null;
      if (session.current !== current) return;
      const last = current.last;
      const spoken = current.spoken;
      endSession();
      if (!spoken) return;
      announce(last === "cancelled" ? MIX_STOPPED_COPY : MIX_READY_COPY);
    }, MIX_END_SETTLE_MS);
  }, [activityJob, renderPreviewBusy, renderPreviewManual, projectEpoch]);
}
