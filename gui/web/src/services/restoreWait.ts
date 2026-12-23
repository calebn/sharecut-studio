import {
  cancelPipelineRun,
  isHostProjectKey,
  type RestoreHold,
  setRestoreHolder,
  waitForPipelineJob,
} from "../api";
import { useDawStore } from "../state/dawStore";
import { projectScopedSignal } from "../state/projectScopedSignal";
import { errorMessage } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";

const DWELL_MS = 24 * 60 * 60_000;

type Session = {
  refs: number;
  stop: AbortController;
  scope: ReturnType<typeof projectScopedSignal>;
  toastId: number | null;
  shownFor: string | null | undefined;
  following: Map<string, Promise<void>>;
};

const sessions = new Map<string, Session>();

function stopped(host: boolean): DOMException {
  return new DOMException(
    toastCopy(host ? "restore.stopped" : "restore.waitStopped"),
    "AbortError",
  );
}

function sessionFor(projectPath: string): Session {
  const found = sessions.get(projectPath);
  if (found) return found;
  const made: Session = {
    refs: 0,
    stop: new AbortController(),
    scope: projectScopedSignal(projectPath),
    toastId: null,
    shownFor: undefined,
    following: new Map(),
  };
  made.scope.signal.addEventListener("abort", () => made.stop.abort());
  sessions.set(projectPath, made);
  return made;
}

async function cancel(session: Session, jobId: string | null): Promise<void> {
  if (jobId === null) {
    session.stop.abort();
    useDawStore.getState().announceStatus(toastCopy("restore.waitStopped"));
    return;
  }
  try {
    await cancelPipelineRun(jobId);
  } catch (error) {
    useDawStore
      .getState()
      .announceStatus(toastCopy("restore.stopFailed", errorMessage(error)), {
        tone: "error",
      });
  }
}

function show(host: boolean, session: Session, jobId: string | null): void {
  if (session.shownFor === jobId) return;
  session.shownFor = jobId;
  const state = useDawStore.getState();
  const hostCopy = jobId === null ? "restore.hostQueued" : "restore.host";
  state.announceStatus(toastCopy(host ? hostCopy : "restore.guest"), {
    action: { label: "Cancel", run: () => cancel(session, jobId) },
    dwellMs: DWELL_MS,
    ...(jobId === null
      ? {}
      : {
          progressJob: {
            id: jobId,
            projectPath: state.projectPath,
            projectEpoch: state.projectEpoch,
          },
        }),
  });
  session.toastId = useDawStore.getState().feedbackToast?.id ?? null;
}

function follow(session: Session, jobId: string): Promise<void> {
  let following = session.following.get(jobId);
  if (following) return following;
  following = waitForPipelineJob(jobId, {
    timeoutMs: DWELL_MS,
    signal: session.stop.signal,
    onJob: (job) => useDawStore.getState().setActivityJob(job),
  }).then((job) => {
    useDawStore.getState().setActivityJob(job);
    if (job.status !== "cancelled") return;
    useDawStore.getState().announceStatus(toastCopy("restore.stopped"));
    throw stopped(true);
  });
  session.following.set(jobId, following);
  return following;
}

function settleOrAbort(
  work: (done: () => void, fail: (error: unknown) => void) => void,
  signals: readonly AbortSignal[],
  aborted: () => DOMException,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const onAbort = () => finish(() => reject(aborted()));
    const finish = (settle: () => void) => {
      for (const signal of signals)
        signal.removeEventListener("abort", onAbort);
      settle();
    };
    for (const signal of signals) {
      if (signal.aborted) return onAbort();
      signal.addEventListener("abort", onAbort);
    }
    work(
      () => finish(resolve),
      (error) => finish(() => reject(error)),
    );
  });
}

function hold(
  projectKey: string,
  caller: AbortSignal | null | undefined,
): RestoreHold {
  const projectPath = useDawStore.getState().projectPath;
  const session = sessionFor(projectPath);
  session.refs += 1;
  const signals = caller
    ? [session.stop.signal, caller]
    : [session.stop.signal];
  const host = isHostProjectKey(projectKey);
  return {
    wait: (jobId, retryAfterSec) => {
      const job = host ? jobId : null;
      return settleOrAbort(
        (done, fail) => {
          show(host, session, job);
          if (job === null) window.setTimeout(done, retryAfterSec * 1000);
          else follow(session, job).then(done, fail);
        },
        signals,
        () => (caller?.aborted ? caller.reason : stopped(job !== null)),
      );
    },
    end: () => {
      session.refs -= 1;
      if (session.refs > 0) return;
      sessions.delete(projectPath);
      session.scope.dispose();
      if (session.toastId !== null)
        useDawStore.getState().dismissFeedbackToast(session.toastId);
    },
  };
}

setRestoreHolder(hold);
