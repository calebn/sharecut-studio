import { followJobToOk, JobCancelledError, JobFailedError } from "../api";
import { isGuestSession } from "../shareMode";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { errorMessage } from "../utils/apiError";
import { joinSentences } from "../utils/format";
import { lateCancelCopy } from "../utils/pipeline";
import { plainError } from "../utils/plainError";
import { useDawStore } from "./dawStore";
import { seedStudioJob } from "./seedStudioJob";
import type { AnnouncedJobKind, JobResultOwner, ToastAction } from "./types";

type JobSummary = {
  copy: string;
  action?: ToastAction;
  /** The job stopped halfway, and `copy` says so. */
  stopped?: boolean;
};

export async function runAnnouncedJob(
  start: () => Promise<PipelineJobSnapshot>,
  opts: {
    kind: AnnouncedJobKind;
    failLabel: string;
    summarizeResult: (job: PipelineJobSnapshot) => JobSummary | null;
    signal?: AbortSignal;
    timeoutMs?: number;
    onStart?: (job: PipelineJobSnapshot) => void;
    surface?: "toast";
    failCopy?: string;
    cancelledCopy?: string;
    returnFocus?: () => HTMLElement | null;
  },
): Promise<PipelineJobSnapshot> {
  const s = useDawStore.getState();
  if (opts.signal?.aborted) throw new DOMException("Aborted", "AbortError");
  const token = s.beginJobResultStart(opts.kind);
  let owner: JobResultOwner | undefined;
  const isCurrent = () => {
    const current = useDawStore.getState();
    if (opts.signal?.aborted || token.projectEpoch !== current.projectEpoch)
      return false;
    if (!owner) return current.jobResultStarts.has(token);
    const record = current.jobFeedback.get(owner.jobId);
    return record?.kind === "following" && record.owner === owner;
  };
  const assertCurrent = () => {
    if (!isCurrent()) throw new DOMException("Aborted", "AbortError");
  };
  const release = () => s.releaseJobResultStart(token, owner);
  opts.signal?.addEventListener("abort", release, { once: true });
  try {
    assertCurrent();
    const job = await start();
    assertCurrent();
    owner = opts.surface
      ? { start: token, jobId: job.id, surface: opts.surface }
      : { start: token, jobId: job.id };
    const bound = owner;
    if (!s.bindJobResultStart(owner))
      throw new DOMException("Aborted", "AbortError");
    assertCurrent();
    seedStudioJob(job);
    assertCurrent();
    opts.onStart?.(job);
    assertCurrent();
    const { done, cancellation } = await followJobToOk(job.id, opts.failLabel, {
      signal: opts.signal,
      timeoutMs: opts.timeoutMs,
    }).then(
      (done) => ({ done, cancellation: null }),
      (err: unknown) => {
        if (err instanceof JobCancelledError) {
          return { done: err.job, cancellation: err };
        }
        if (
          opts.surface === "toast" &&
          opts.failCopy &&
          err instanceof JobFailedError &&
          isCurrent()
        ) {
          s.finishJobResult(bound, {
            kind: "failure",
            copy: opts.failCopy,
            ...(opts.returnFocus ? { returnFocus: opts.returnFocus } : {}),
          });
        }
        throw err;
      },
    );
    if (cancellation && !isCurrent()) throw cancellation;
    assertCurrent();

    let summary: JobSummary | null;
    try {
      summary = opts.summarizeResult(done);
      if (!summary && !cancellation) throw new Error(opts.failLabel);
    } catch (error) {
      assertCurrent();
      const current = useDawStore.getState();
      const guest = isGuestSession(current.projectPath, current.guestMode);
      const detail = errorMessage(error, undefined, { guest });
      const copy = detail.startsWith("That didn't go through.")
        ? `${opts.failLabel.replace(/\.$/, "")}${detail.slice("That didn't go through".length)}`
        : plainError(joinSentences([opts.failLabel, detail]), { guest });
      s.finishJobResult(owner, {
        kind: "failure",
        copy,
      });
      throw error;
    }
    assertCurrent();
    s.finishJobResult(
      owner,
      summary
        ? {
            kind: "verified",
            copy:
              cancellation && !summary.stopped
                ? lateCancelCopy(summary.copy)
                : summary.copy,
            ...(summary.action ? { action: summary.action } : {}),
          }
        : opts.surface === "toast" && opts.cancelledCopy
          ? { kind: "verified", copy: opts.cancelledCopy }
          : { kind: "cancelled-empty" },
    );
    if (cancellation) throw cancellation;
    return done;
  } finally {
    opts.signal?.removeEventListener("abort", release);
    release();
  }
}
