import { useEffect, useSyncExternalStore } from "react";
import {
  isHostProjectKey,
  loadTranscriptCheck,
  markTranscriptChecked,
  reopenTranscriptCheck,
  waiveTranscriptRefine,
} from "../api";
import type { TranscriptCheckStatus } from "../types/project";

type InFlight = {
  epoch: number;
  seq: number;
  key: string | null;
  promise: Promise<TranscriptCheckStatus | null>;
};

type CacheEntry = {
  epoch: number;
  seq: number;
  status: TranscriptCheckStatus | null;
  inFlight: InFlight | null;
};

const entries = new Map<string, CacheEntry>();
const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) entries.clear();
  };
}

function notify(): void {
  for (const listener of listeners) listener();
}

function sameStatus(
  a: TranscriptCheckStatus | null,
  b: TranscriptCheckStatus | null,
): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
  return (
    a.status === b.status &&
    a.clear === b.clear &&
    a.stale === b.stale &&
    a.mode === b.mode &&
    a.fingerprint === b.fingerprint &&
    a.source === b.source &&
    a.notes === b.notes &&
    a.updated_at === b.updated_at &&
    a.hint === b.hint &&
    a.low_confidence_words === b.low_confidence_words &&
    a.low_confidence_threshold === b.low_confidence_threshold
  );
}

function ensureEntry(projectPath: string, epoch: number): CacheEntry {
  const existing = entries.get(projectPath);
  if (!existing) {
    const created: CacheEntry = { epoch, seq: 0, status: null, inFlight: null };
    entries.set(projectPath, created);
    return created;
  }
  if (existing.epoch !== epoch) {
    existing.epoch = epoch;
    existing.seq += 1;
    existing.status = null;
    existing.inFlight = null;
  }
  return existing;
}

function applyStatus(
  entry: CacheEntry,
  next: TranscriptCheckStatus | null,
): void {
  if (!sameStatus(entry.status, next)) {
    entry.status = next;
    notify();
  }
}

function commitMutation(
  projectPath: string,
  projectEpoch: number,
  next: TranscriptCheckStatus,
): void {
  if (!projectPath || !isHostProjectKey(projectPath)) return;
  const existing = entries.get(projectPath);
  if (existing && existing.epoch > projectEpoch) return;
  const entry = ensureEntry(projectPath, projectEpoch);
  entry.seq += 1;
  entry.inFlight = null;
  applyStatus(entry, next);
}

/** Current cached host transcript check status for `(projectPath, projectEpoch)`, or `null`. */
export function getTranscriptCheckStatus(
  enabled: boolean,
  projectPath: string,
  projectEpoch: number,
): TranscriptCheckStatus | null {
  if (!enabled || !projectPath || !isHostProjectKey(projectPath)) return null;
  const entry = entries.get(projectPath);
  if (!entry || entry.epoch !== projectEpoch) return null;
  return entry.status;
}

/** Fetch the host transcript check status; coalesces identical in-flight reads and drops stale responses. */
export function refreshTranscriptCheck(
  projectPath: string,
  projectEpoch: number,
  options: { force?: boolean; key?: string | null } = {},
): Promise<TranscriptCheckStatus | null> {
  if (!projectPath || !isHostProjectKey(projectPath)) {
    return Promise.resolve(null);
  }
  const entry = ensureEntry(projectPath, projectEpoch);
  const key = options.key ?? null;
  if (
    !options.force &&
    entry.inFlight &&
    entry.inFlight.epoch === projectEpoch &&
    entry.inFlight.seq === entry.seq &&
    entry.inFlight.key === key
  ) {
    return entry.inFlight.promise;
  }
  const mySeq = ++entry.seq;
  const promise = loadTranscriptCheck(projectPath)
    .then((next) => {
      if (entry.epoch !== projectEpoch || entry.seq !== mySeq) return null;
      if (next) applyStatus(entry, next);
      return next ?? null;
    })
    .catch(() => null)
    .finally(() => {
      if (
        entry.inFlight?.seq === mySeq &&
        entry.inFlight.epoch === projectEpoch
      ) {
        entry.inFlight = null;
      }
    });
  entry.inFlight = { epoch: projectEpoch, seq: mySeq, key, promise };
  return promise;
}

export async function markTranscriptCheckDone(
  projectPath: string,
  projectEpoch: number,
  notes?: string,
  expectedFingerprint?: string,
): Promise<TranscriptCheckStatus> {
  const next = await markTranscriptChecked(
    projectPath,
    notes,
    expectedFingerprint,
  );
  commitMutation(projectPath, projectEpoch, next);
  return next;
}

export async function reopenTranscriptCheckStatus(
  projectPath: string,
  projectEpoch: number,
  expected: { status: "done" | "waived"; updated_at: string | null },
): Promise<TranscriptCheckStatus> {
  const next = await reopenTranscriptCheck(projectPath, expected);
  commitMutation(projectPath, projectEpoch, next);
  return next;
}

function applyWaiverToEntry(
  entry: CacheEntry,
  reason: string,
  updatedAt: string | null,
): void {
  entry.seq += 1;
  entry.inFlight = null;
  if (!entry.status) return;
  applyStatus(entry, {
    ...entry.status,
    status: "waived",
    clear: true,
    notes: reason,
    updated_at: updatedAt ?? entry.status.updated_at,
  });
}

export async function waiveTranscriptCheckStatus(
  projectPath: string,
  projectEpoch: number,
  reason: string,
): Promise<{ updated_at: string | null }> {
  const result = await waiveTranscriptRefine(projectPath, reason);
  if (isHostProjectKey(projectPath)) {
    const existing = entries.get(projectPath);
    if (!existing || existing.epoch <= projectEpoch) {
      applyWaiverToEntry(
        ensureEntry(projectPath, projectEpoch),
        reason,
        result?.updated_at ?? null,
      );
    }
  }
  return result;
}

/** Update any cached entry for `projectPath` after an out-of-band waiver (e.g. from the Edit inspector). */
export function markTranscriptCheckWaivedLocally(
  projectPath: string,
  reason: string,
  updatedAt: string | null = null,
): void {
  if (!projectPath || !isHostProjectKey(projectPath)) return;
  const entry = entries.get(projectPath);
  if (!entry) return;
  applyWaiverToEntry(entry, reason, updatedAt);
}

/** Subscribe to the host transcript check status and refresh when project/head changes. */
export function useHostTranscriptCheck(
  enabled: boolean,
  projectPath: string,
  projectEpoch: number,
  refreshKey: string | null = null,
): TranscriptCheckStatus | null {
  const status = useSyncExternalStore(subscribe, () =>
    getTranscriptCheckStatus(enabled, projectPath, projectEpoch),
  );
  useEffect(() => {
    if (!enabled || !projectPath || !isHostProjectKey(projectPath)) return;
    void refreshTranscriptCheck(projectPath, projectEpoch, {
      key: refreshKey,
    });
  }, [enabled, projectPath, projectEpoch, refreshKey]);
  return status;
}

export function resetTranscriptCheckCache(): void {
  entries.clear();
  notify();
}
