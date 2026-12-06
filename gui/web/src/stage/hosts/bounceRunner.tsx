import {
  type ReactNode,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import {
  cancelPipelineRun,
  JobCancelledError,
  JobFailedError,
  startBounceJob,
} from "../../api";
import {
  EXPORT_CANCELLING_REASON,
  EXPORT_STARTING_REASON,
  exportBusyReason,
  registerBounceRunner,
} from "../../commands/bounceRunnerHandle";
import type { ExecuteResult } from "../../commands/types";
import {
  type BounceRequest,
  bounceBody,
  bounceResultCopy,
  bounceSubject,
} from "../../edit/exportRange";
import { useNowSec } from "../../hooks/useNowSec";
import { useModelResume, useModels } from "../../models";
import { useDawStore } from "../../state/dawStore";
import { projectScopedSignal } from "../../state/projectScopedSignal";
import { runAnnouncedJob } from "../../state/runAnnouncedJob";
import type { AnnounceOptions } from "../../state/types";
import {
  errorMessage,
  isAbortError,
  isModelNeeded,
  type ModelNeeded,
  notDownloadedLine,
} from "../../utils/apiError";
import { jobResultPaths } from "../../utils/pipeline";
import { toastCopy } from "../../utils/toastCatalog";
import { bounceResultAction, fileIdsOf } from "./bounceResultAction";
import { type BounceRun, BounceRunContext, IDLE } from "./bounceRunnerContext";
import { type ExportPresetScope, useExportPresets } from "./exportFlowContext";
import { hostFileAccess } from "./useDeliverFiles";
import { useStallAnnouncement } from "./useStallAnnouncement";

type BounceModelNeed = ModelNeeded & {
  request: BounceRequest;
  projectPath: string;
  projectEpoch: number;
};

const ALREADY_RUNNING = "Export is already running";
const CUE_DWELL_MS = 600_000;

function formatBlocker(
  presets: ExportPresetScope | null,
  path: string,
  epoch: number,
  request: BounceRequest,
): string | undefined {
  if (
    !presets ||
    presets.projectPath !== path ||
    presets.projectEpoch !== epoch
  )
    return "Export formats are not ready.";
  if (!request.formats.length) return "Choose a format first.";
  for (const key of request.formats) {
    const preset = presets.catalogue.bounce.find((row) => row.key === key);
    if (!preset?.available)
      return (
        preset?.unavailable_reason ??
        `Choose an available export format instead of ${key.toUpperCase()}.`
      );
  }
}

type ReturnFocus = () => HTMLElement | null;

function focusOrigin(): ReturnFocus {
  const active = document.activeElement;
  const origin = active instanceof HTMLElement ? active : null;
  return () => (origin?.isConnected ? origin : null);
}

function outcomeStaged(jobId: string | null): boolean {
  if (jobId === null) return false;
  const kind = useDawStore.getState().jobFeedback.get(jobId)?.kind;
  return kind === "ready" || kind === "failure-delivered";
}

function stopOrphan(jobId: string): void {
  cancelPipelineRun(jobId).catch(() => undefined);
}

/** Runs outside any stage so it outlives them. */
export function BounceRunnerProvider({ children }: { children: ReactNode }) {
  const presets = useExportPresets();
  const projectPath = useDawStore((s) => s.projectPath);
  const projectEpoch = useDawStore((s) => s.projectEpoch);
  const activityJob = useDawStore((s) => s.activityJob);
  const announceStatus = useDawStore((s) => s.announceStatus);
  const [run, setRun] = useState<BounceRun>(IDLE);
  const runRef = useRef(run);
  runRef.current = run;
  const activeAttempt = useRef<symbol | null>(null);
  const restart = useRef<(need: BounceModelNeed) => void>(() => undefined);
  const retried = useRef<string | null>(null);
  const { download } = useModels();
  const downloadRef = useRef(download);
  downloadRef.current = download;
  const { stopFor, clear } = useModelResume<BounceModelNeed>((need) =>
    restart.current(need),
  );
  const cancelRef = useRef<() => Promise<ExecuteResult>>(() =>
    Promise.resolve({ status: "ok" }),
  );
  const runningToastId = useRef<number | null>(null);
  const cueFocus = useRef<ReturnFocus | null>(null);

  const showCue = useCallback((message: string, options: AnnounceOptions) => {
    const before = useDawStore.getState().statusAnnouncementSeq;
    useDawStore.getState().announceStatus(message, options);
    const after = useDawStore.getState();
    if (
      after.statusAnnouncementSeq !== before &&
      after.feedbackToast?.id === after.statusAnnouncementSeq
    )
      runningToastId.current = after.feedbackToast.id;
  }, []);

  const dismissCue = useCallback(() => {
    const id = runningToastId.current;
    runningToastId.current = null;
    if (id !== null) useDawStore.getState().dismissFeedbackToast(id);
  }, []);

  const cancelFromToast = useCallback(async (): Promise<void> => {
    const result = await cancelRef.current();
    if (result.status === "disabled")
      useDawStore
        .getState()
        .announceStatus(result.reason, { toast: false, tone: "error" });
  }, []);

  useEffect(() => {
    const previous = runRef.current;
    if (previous.kind === "running" && previous.jobId !== null)
      stopOrphan(previous.jobId);
    activeAttempt.current = null;
    runRef.current = IDLE;
    setRun(IDLE);
    retried.current = null;
    dismissCue();
    cueFocus.current = null;
    clear();
  }, [projectPath, projectEpoch, clear, dismissCue]);

  const launch = useCallback(
    (
      request: BounceRequest,
      path: string,
      epoch: number,
    ): Promise<ExecuteResult> => {
      const body = bounceBody(request);
      const subject = bounceSubject(request);
      const returnFocus = focusOrigin();
      cueFocus.current = returnFocus;
      const scope = projectScopedSignal(path);
      const attempt = Symbol();
      activeAttempt.current = attempt;
      const isCurrent = () => {
        const current = useDawStore.getState();
        return (
          activeAttempt.current === attempt &&
          !scope.signal.aborted &&
          current.projectPath === path &&
          current.projectEpoch === epoch
        );
      };
      const running: BounceRun = {
        kind: "running",
        jobId: null,
        cancelling: false,
      };
      runRef.current = running;
      setRun(running);
      let started = false;
      let jobId: string | null = null;
      void (async () => {
        try {
          await runAnnouncedJob(
            async () => {
              const job = await startBounceJob(path, body);
              if (!isCurrent()) stopOrphan(job.id);
              return job;
            },
            {
              kind: "bounce",
              failLabel: "Export failed",
              summarizeResult: (job) => {
                if (job.status === "cancelled" && !jobResultPaths(job).length)
                  return null;
                const action = bounceResultAction(
                  path,
                  fileIdsOf(job),
                  hostFileAccess(),
                );
                return {
                  copy: bounceResultCopy(request),
                  ...(action ? { action } : {}),
                };
              },
              signal: scope.signal,
              surface: "toast",
              failCopy: toastCopy("deliver.exportSubjectFailed", subject),
              cancelledCopy: toastCopy("deliver.exportCancelled"),
              returnFocus,
              onStart: (job) => {
                started = true;
                jobId = job.id;
                if (!isCurrent()) return;
                const next: BounceRun = { ...running, jobId: job.id };
                runRef.current = next;
                setRun(next);
                showCue(toastCopy("deliver.exporting", subject), {
                  action: { label: "Cancel", run: cancelFromToast },
                  dwellMs: CUE_DWELL_MS,
                  returnFocus,
                  progressJob: {
                    id: job.id,
                    projectPath: path,
                    projectEpoch: epoch,
                  },
                });
              },
            },
          );
        } catch (err) {
          if (!isCurrent() || isAbortError(err)) return;
          if (isModelNeeded(err)) {
            const model = err.model;
            if (retried.current === model.id) {
              announceStatus(notDownloadedLine(model), { tone: "error" });
            } else {
              stopFor({
                ...model,
                request,
                projectPath: path,
                projectEpoch: epoch,
              });
              announceStatus(notDownloadedLine(model), {
                tone: "error",
                action: {
                  label: "Get",
                  run: () =>
                    void downloadRef.current(
                      [model.id],
                      model.id === "whisper" && model.variant
                        ? { whisperModel: model.variant }
                        : undefined,
                    ),
                },
              });
            }
          } else if (!(err instanceof JobCancelledError) && !started) {
            announceStatus(
              toastCopy("deliver.exportFailed", errorMessage(err)),
              { tone: "error" },
            );
          } else if (
            !(err instanceof JobCancelledError) &&
            !(err instanceof JobFailedError) &&
            !outcomeStaged(jobId)
          ) {
            announceStatus(toastCopy("deliver.exportLostTrack"));
          }
        } finally {
          scope.dispose();
          if (activeAttempt.current === attempt) {
            if (outcomeStaged(jobId)) runningToastId.current = null;
            else dismissCue();
            cueFocus.current = null;
            activeAttempt.current = null;
            runRef.current = IDLE;
            setRun(IDLE);
          }
        }
      })();
      return Promise.resolve({ status: "ok" });
    },
    [announceStatus, stopFor, showCue, cancelFromToast, dismissCue],
  );

  const start = useCallback(
    (request: BounceRequest): Promise<ExecuteResult> => {
      const s = useDawStore.getState();
      const path = s.projectPath;
      if (!path || s.guestMode !== null)
        return Promise.resolve({
          status: "disabled",
          reason: path ? "Only the host can export" : "Open a project",
        });
      const formatsBlocked = formatBlocker(
        presets,
        path,
        s.projectEpoch,
        request,
      );
      if (formatsBlocked)
        return Promise.resolve({ status: "disabled", reason: formatsBlocked });
      if (runRef.current.kind === "running")
        return Promise.resolve({ status: "disabled", reason: ALREADY_RUNNING });
      const busy = exportBusyReason(s.activityJob);
      if (busy) return Promise.resolve({ status: "disabled", reason: busy });
      retried.current = null;
      clear();
      return launch(request, path, s.projectEpoch);
    },
    [launch, clear, presets],
  );

  restart.current = (need) => {
    const current = useDawStore.getState();
    if (
      current.projectPath !== need.projectPath ||
      current.projectEpoch !== need.projectEpoch ||
      runRef.current.kind === "running"
    )
      return;
    const formatsBlocked = formatBlocker(
      presets,
      need.projectPath,
      need.projectEpoch,
      need.request,
    );
    if (formatsBlocked) {
      current.announceStatus(formatsBlocked, { tone: "error" });
      return;
    }
    retried.current = need.id;
    void launch(need.request, need.projectPath, need.projectEpoch);
  };

  const cancel = useCallback(async (): Promise<ExecuteResult> => {
    const r = runRef.current;
    if (r.kind !== "running")
      return { status: "disabled", reason: "Nothing is exporting" };
    if (r.jobId === null)
      return { status: "disabled", reason: EXPORT_STARTING_REASON };
    if (r.cancelling)
      return { status: "disabled", reason: EXPORT_CANCELLING_REASON };
    const next: BounceRun = { ...r, cancelling: true };
    runRef.current = next;
    setRun(next);
    const returnFocus = cueFocus.current ?? undefined;
    try {
      await cancelPipelineRun(r.jobId);
      const now = runRef.current;
      if (now.kind === "running" && now.jobId === r.jobId)
        showCue(toastCopy("deliver.cancellingExport"), {
          dwellMs: CUE_DWELL_MS,
          returnFocus,
        });
    } catch (err) {
      const now = runRef.current;
      const message = toastCopy(
        "deliver.cancelExportFailed",
        errorMessage(err),
      );
      if (now.kind === "running" && now.jobId === r.jobId) {
        const back: BounceRun = { ...now, cancelling: false };
        runRef.current = back;
        setRun(back);
        showCue(message, {
          tone: "error",
          action: { label: "Cancel", run: cancelFromToast },
          dwellMs: CUE_DWELL_MS,
          returnFocus,
          ...(projectPath
            ? { progressJob: { id: r.jobId, projectPath, projectEpoch } }
            : {}),
        });
      } else {
        announceStatus(message, { tone: "error" });
      }
    }
    return { status: "ok" };
  }, [announceStatus, showCue, cancelFromToast, projectPath, projectEpoch]);

  useEffect(() => {
    cancelRef.current = cancel;
    return registerBounceRunner({
      start,
      cancel,
      running: () => runRef.current.kind === "running",
    });
  }, [start, cancel]);

  const job =
    run.kind === "running" &&
    activityJob != null &&
    activityJob.id === run.jobId
      ? activityJob
      : null;
  const nowSec = useNowSec(run.kind === "running");
  useStallAnnouncement(
    [
      {
        running: run.kind === "running" && !run.cancelling,
        tracked: job != null,
        lastProgressAt: job?.last_progress_at,
      },
    ],
    nowSec,
    (message) => announceStatus(message, { toast: false }),
  );

  return (
    <BounceRunContext.Provider value={run}>
      {children}
    </BounceRunContext.Provider>
  );
}
