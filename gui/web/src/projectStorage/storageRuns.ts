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
import { getTab, setTab } from "../utils/tabStorage";
import { toastCopy } from "../utils/toastCatalog";
import { formatStorageBytes } from "../video/videoStorageModel";
import { storageCodeCopy } from "./storageCopy";

const DWELL_MS = 24 * 60 * 60_000;
const REPORTED_KEY = "sharecut.storage.reportedCopies";
const REPORTED_MAX = 20;
const UNNAMED_BUCKET = "your bucket";

export type StorageJobKind =
  "storage_sync" | "storage_restore" | "storage_release";

export type StorageRun = {
  projectPath: string;
  jobId: string;
  kind: StorageJobKind;
  bucket: string;
  /** A copy job that only re-checks the copies. */
  verifyOnly: boolean;
  /** Studio started it: no start toast, and no word unless it fails. */
  automatic: boolean;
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
  /** How the last copy or check ended. */
  outcomes: ReadonlyMap<string, StorageOutcome>;
  /** How the last Free up space or Get originals back ended. */
  spaceOutcomes: ReadonlyMap<string, StorageOutcome>;
  finished: number;
};

const emptyState = (): State => ({
  runs: new Map(),
  outcomes: new Map(),
  spaceOutcomes: new Map(),
  finished: 0,
});

let state = emptyState();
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
    if (
      state.outcomes.has(projectPath) ||
      state.spaceOutcomes.has(projectPath)
    ) {
      update(withoutOutcomes(projectPath));
    }
    const run = state.runs.get(projectPath);
    if (run && !run.automatic) showRunning(run);
  };
}

function withoutOutcomes(projectPath: string) {
  return {
    outcomes: withEntry(state.outcomes, projectPath, null),
    spaceOutcomes: withEntry(state.spaceOutcomes, projectPath, null),
  };
}

/** Each kind of ending has its own line in the sheet. */
function withOutcome(
  projectPath: string,
  kind: StorageJobKind,
  outcome: StorageOutcome | null,
): Partial<State> {
  return kind === "storage_sync"
    ? { outcomes: withEntry(state.outcomes, projectPath, outcome) }
    : { spaceOutcomes: withEntry(state.spaceOutcomes, projectPath, outcome) };
}

function say(projectPath: string, outcome: StorageOutcome): void {
  if (
    watched.has(projectPath) ||
    useDawStore.getState().projectPath !== projectPath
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

function reported(): string[] {
  try {
    const ids: unknown = JSON.parse(getTab(REPORTED_KEY) ?? "[]");
    return Array.isArray(ids) ? (ids as string[]) : [];
  } catch {
    return [];
  }
}

function automaticOutcome(
  run: Pick<StorageRun, "kind" | "bucket" | "verifyOnly">,
  job: PipelineJobSnapshot,
): StorageOutcome | null {
  setTab(
    REPORTED_KEY,
    JSON.stringify(
      [...reported().filter((id) => id !== job.id), job.id].slice(
        -REPORTED_MAX,
      ),
    ),
  );
  const outcome = storageOutcome(run, job);
  const bad = job.status !== "cancelled" && (outcome.failed || outcome.partial);
  return bad ? outcome : null;
}

function finish(run: StorageRun, job: PipelineJobSnapshot | null): void {
  dropToast(run.projectPath);
  const outcome = !job
    ? null
    : run.automatic
      ? automaticOutcome(run, job)
      : storageOutcome(run, job);
  update({
    runs: withEntry(state.runs, run.projectPath, null),
    ...withOutcome(run.projectPath, run.kind, outcome),
    finished: state.finished + 1,
  });
  if (outcome) say(run.projectPath, outcome);
}

/** A later copy went through, so an earlier copy's failure no longer holds. */
function dropCopyFailure(projectPath: string): void {
  const last = state.outcomes.get(projectPath);
  if (last && (last.failed || last.partial)) {
    update({ outcomes: withEntry(state.outcomes, projectPath, null) });
  }
}

/**
 * The copies Studio started by itself, as the job status lists them, newest
 * first. Only the project's newest copy counts: a running one is followed like
 * any other, without a toast. A finished one it was not following still moves
 * `finished`, so an open sheet rereads, and a failed one is said once. An older
 * failure is never said after a later copy. A job the person started keeps the
 * project's one run.
 */
export function followAutomaticCopies(
  projectPath: string,
  jobs: readonly PipelineJobSnapshot[],
): void {
  const job = jobs.find(
    (j) => j.kind === "storage_sync" && j.project_path === projectPath,
  );
  if (!job) return;
  const current = state.runs.get(projectPath);
  if (job.status === "queued" || job.status === "running") {
    if (job.automatic && (!current || current.automatic)) {
      followStorageRun(
        projectPath,
        job.id,
        "storage_sync",
        UNNAMED_BUCKET,
        false,
        true,
      );
    }
    return;
  }
  const run = {
    kind: "storage_sync",
    bucket: UNNAMED_BUCKET,
    verifyOnly: false,
  } as const;
  const ended = storageOutcome(run, job);
  if (job.status === "ok" && !ended.failed && !ended.partial) {
    dropCopyFailure(projectPath);
  }
  if (!job.automatic || current?.jobId === job.id) return;
  if (reported().includes(job.id)) return;
  useDawStore.getState().expectJobResult(job.id);
  const outcome = automaticOutcome(run, job);
  update({
    outcomes: outcome
      ? withEntry(state.outcomes, projectPath, outcome)
      : state.outcomes,
    finished: state.finished + 1,
  });
  if (outcome) say(projectPath, outcome);
}

export function followStorageRun(
  projectPath: string,
  jobId: string,
  kind: StorageJobKind,
  bucket: string,
  verifyOnly = false,
  automatic = false,
): void {
  if (state.runs.get(projectPath)?.jobId === jobId) return;
  const run: StorageRun = {
    projectPath,
    jobId,
    kind,
    bucket,
    verifyOnly,
    automatic,
    job: null,
  };
  update({
    runs: withEntry(state.runs, projectPath, run),
    // An automatic copy replaces only a copy's ending, never what the person asked for.
    ...(automatic
      ? withOutcome(projectPath, "storage_sync", null)
      : withoutOutcomes(projectPath)),
  });
  // The sheet and the toast say how it ended, so the activity chip adds no line of its own.
  useDawStore.getState().expectJobResult(jobId);
  if (!automatic && !watched.has(projectPath)) showRunning(run);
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
  state = emptyState();
}
