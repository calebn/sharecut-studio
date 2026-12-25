/**
 * Follows a copy or get-back job for one project, apart from the sheet: closing
 * the sheet keeps the progress toast, and the job's own snapshot drives it, so a
 * render in the activity pill never takes its place.
 */
import { useSyncExternalStore } from "react";
import { cancelPipelineRun, waitForPipelineJob } from "../api";
import { runPointerCommand } from "../commands/pointer";
import { useDawStore } from "../state/dawStore";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { toastCopy } from "../utils/toastCatalog";
import { formatStorageBytes } from "../video/videoStorageModel";
import { storageCodeCopy } from "./storageCopy";

const DWELL_MS = 24 * 60 * 60_000;

export type StorageJobKind =
  "storage_sync" | "storage_restore" | "storage_release";

export type StorageRun = {
  projectPath: string;
  jobId: string;
  kind: StorageJobKind;
  bucket: string;
  /** A copy job that only re-checks the copies. */
  verifyOnly: boolean;
  job: PipelineJobSnapshot | null;
};

export type StorageOutcome = {
  kind: StorageJobKind;
  text: string;
  failed: boolean;
  /** Some files were left out, so the toast offers the sheet. */
  partial: boolean;
};

type State = {
  runs: ReadonlyMap<string, StorageRun>;
  outcomes: ReadonlyMap<string, StorageOutcome>;
  finished: number;
};

let state: State = { runs: new Map(), outcomes: new Map(), finished: 0 };
const listeners = new Set<() => void>();
const watched = new Set<string>();
const toasts = new Map<string, number>();

function update(change: Partial<State>): void {
  state = { ...state, ...change };
  for (const listener of listeners) listener();
}

function withEntry<V>(
  map: ReadonlyMap<string, V>,
  key: string,
  value: V | null,
): ReadonlyMap<string, V> {
  const next = new Map(map);
  if (value === null) next.delete(key);
  else next.set(key, value);
  return next;
}

export function subscribeStorageRuns(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function storageRunsState(): State {
  return state;
}

export function useStorageRuns(): State {
  return useSyncExternalStore(subscribeStorageRuns, storageRunsState);
}

type Ended = Pick<StorageOutcome, "text" | "failed" | "partial">;

function freeOutcome(bucket: string, job: PipelineJobSnapshot): Ended {
  const said = (text: string, partial = false) => ({
    text,
    failed: false,
    partial,
  });
  // A cancelled job with no result never ran.
  if (job.status === "cancelled" && !job.result) {
    return said(toastCopy("storage.freeStoppedEmpty"));
  }
  const result = (job.result ?? {}) as {
    released?: number;
    kept?: number;
    bytes_freed?: number;
    codes?: string[];
    stopped?: boolean;
  };
  const released = result.released ?? 0;
  const kept = result.kept ?? 0;
  const size = formatStorageBytes(result.bytes_freed ?? 0);
  // Not the job's status: a Stop after the last delete cancels the job but keeps nothing.
  if (result.stopped) {
    return said(
      released > 0
        ? toastCopy("storage.freeStopped", size)
        : toastCopy("storage.freeStoppedEmpty"),
    );
  }
  if (result.codes?.includes("storage_release_render_busy")) {
    const text =
      released > 0
        ? toastCopy("storage.freedBusy", size)
        : storageCodeCopy("storage_release_render_busy");
    return said(text, true);
  }
  if (released === 0) {
    if (result.codes?.includes("storage_release_head_failed")) {
      return said(toastCopy("storage.freeUnreachable", bucket), true);
    }
    return kept > 0
      ? said(toastCopy("storage.noneFreed", kept), true)
      : said(toastCopy("storage.nothingToFree"));
  }
  return kept > 0
    ? said(toastCopy("storage.freedKept", size, kept), true)
    : said(toastCopy("storage.freed", size));
}

export function storageOutcome(
  run: Pick<StorageRun, "kind" | "bucket" | "verifyOnly">,
  job: PipelineJobSnapshot,
): StorageOutcome {
  const sync = run.kind === "storage_sync";
  const check = run.verifyOnly;
  const plain = (text: string, failed = false, partial = false) => ({
    kind: run.kind,
    text,
    failed,
    partial,
  });
  if (
    run.kind === "storage_release" &&
    (job.status === "ok" || job.status === "cancelled")
  ) {
    return { kind: run.kind, ...freeOutcome(run.bucket, job) };
  }
  if (job.status === "cancelled") {
    if (!sync) return plain(toastCopy("restore.stopped"));
    return plain(toastCopy(check ? "storage.checkStopped" : "storage.stopped"));
  }
  if (job.status !== "ok") {
    return plain(
      storageCodeCopy(job.error_code, { bucket: run.bucket }),
      true,
      true,
    );
  }
  const result = (job.result ?? {}) as {
    total?: number;
    stored?: number;
    codes?: string[];
    remaining?: number;
    stopped_for_recording?: boolean;
  };
  if (!sync) {
    const left = result.remaining ?? 0;
    return left > 0
      ? plain(toastCopy("storage.stillThere", left, run.bucket), true, true)
      : plain(toastCopy("storage.gotBack"));
  }
  if (result.stopped_for_recording) {
    const key = check
      ? "storage.checkStoppedForRecording"
      : "storage.stoppedForRecording";
    return plain(toastCopy(key));
  }
  const total = result.total ?? 0;
  const stored = result.stored ?? 0;
  if (stored === 0 && result.codes?.includes("storage_sync_head_failed")) {
    const key = check ? "storage.checkUnreachable" : "storage.copyUnreachable";
    return plain(toastCopy(key, run.bucket), true, true);
  }
  if (stored < total) {
    const key = check ? "storage.checkedSome" : "storage.copiedSome";
    return plain(toastCopy(key, stored, total), false, true);
  }
  return plain(
    check
      ? toastCopy("storage.checked", total)
      : toastCopy("storage.copied", total, run.bucket),
  );
}

function dropToast(projectPath: string): void {
  const id = toasts.get(projectPath);
  if (id === undefined) return;
  toasts.delete(projectPath);
  useDawStore.getState().dismissFeedbackToast(id);
}

export async function stopStorageRun(jobId: string): Promise<void> {
  try {
    await cancelPipelineRun(jobId);
  } catch {
    useDawStore
      .getState()
      .announceStatus(toastCopy("storage.stopFailed"), { tone: "error" });
  }
}

/** The progress toast, for a job whose sheet is closed. */
function showRunning(run: StorageRun): void {
  const daw = useDawStore.getState();
  const doing =
    run.kind === "storage_release"
      ? "storage.freeing"
      : run.kind === "storage_restore"
        ? "storage.gettingBack"
        : run.verifyOnly
          ? "storage.checking"
          : "storage.copying";
  daw.announceStatus(toastCopy(doing), {
    action: { label: "Stop", run: () => stopStorageRun(run.jobId) },
    dwellMs: DWELL_MS,
    progressJob: {
      id: run.jobId,
      projectPath: run.projectPath,
      projectEpoch: daw.projectEpoch,
    },
  });
  const id = useDawStore.getState().feedbackToast?.id;
  if (id !== undefined) toasts.set(run.projectPath, id);
}

/** The sheet is open: it shows the state itself, so no job toast. */
export function watchStorage(projectPath: string): () => void {
  watched.add(projectPath);
  dropToast(projectPath);
  return () => {
    watched.delete(projectPath);
    // The next opening reads the project afresh; an old ending would contradict it.
    if (state.outcomes.has(projectPath)) {
      update({ outcomes: withEntry(state.outcomes, projectPath, null) });
    }
    const run = state.runs.get(projectPath);
    if (run) showRunning(run);
  };
}

function finish(run: StorageRun, job: PipelineJobSnapshot | null): void {
  dropToast(run.projectPath);
  const outcome = job ? storageOutcome(run, job) : null;
  update({
    runs: withEntry(state.runs, run.projectPath, null),
    outcomes: withEntry(state.outcomes, run.projectPath, outcome),
    finished: state.finished + 1,
  });
  if (
    !outcome ||
    watched.has(run.projectPath) ||
    useDawStore.getState().projectPath !== run.projectPath
  ) {
    return;
  }
  useDawStore.getState().announceStatus(outcome.text, {
    ...(outcome.failed ? { tone: "error" as const } : {}),
    ...(outcome.partial
      ? {
          action: {
            label: "Open Storage",
            run: () => runPointerCommand("storage.open"),
          },
        }
      : {}),
  });
}

export function followStorageRun(
  projectPath: string,
  jobId: string,
  kind: StorageJobKind,
  bucket: string,
  verifyOnly = false,
): void {
  if (state.runs.get(projectPath)?.jobId === jobId) return;
  const run: StorageRun = {
    projectPath,
    jobId,
    kind,
    bucket,
    verifyOnly,
    job: null,
  };
  update({
    runs: withEntry(state.runs, projectPath, run),
    outcomes: withEntry(state.outcomes, projectPath, null),
  });
  // The sheet and the toast say how it ended, so the activity chip adds no line of its own.
  useDawStore.getState().expectJobResult(jobId);
  if (!watched.has(projectPath)) showRunning(run);
  const current = () => state.runs.get(projectPath)?.jobId === jobId;
  waitForPipelineJob(jobId, {
    timeoutMs: DWELL_MS,
    onJob: (job) => {
      if (current()) {
        update({
          runs: withEntry(state.runs, projectPath, { ...run, job }),
        });
      }
    },
  }).then(
    (job) => {
      if (current()) finish(run, job);
    },
    () => {
      if (current()) finish(run, null);
    },
  );
}

export function resetStorageRunsForTests(): void {
  watched.clear();
  toasts.clear();
  state = { runs: new Map(), outcomes: new Map(), finished: 0 };
}
