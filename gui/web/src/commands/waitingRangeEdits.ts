import { useEffect, useRef } from "react";
import {
  type AttentionSnapshot,
  attentionNow,
  queuedCommandIdsOf,
  refreshOfflineAttention,
  useOfflineAttentionSelect,
} from "../services/offlineQueue/offlineAttention";

export type WaitingVerb = "cut" | "mute";

export type WaitingMark = { verb: WaitingVerb; suggestion: boolean };

type Entry = {
  projectPath: string;
  epoch: number;
  verb: WaitingVerb;
  suggestion: boolean;
  keys: readonly string[];
};

const entries = new Map<string, Entry>();

const EMPTY: ReadonlyMap<string, WaitingMark> = new Map();

export function noteWaitingRangeEdit(commandId: string, entry: Entry): void {
  for (const [id, held] of entries)
    if (held.projectPath === entry.projectPath && held.epoch !== entry.epoch)
      entries.delete(id);
  entries.set(commandId, entry);
  refreshOfflineAttention(entry.projectPath);
}

export function hasWaitingRangeEdit(commandId: string): boolean {
  return entries.has(commandId);
}

export function resetWaitingRangeEditsForTests(): void {
  entries.clear();
}

function landed(snapshot: AttentionSnapshot): boolean {
  return snapshot.loaded && !snapshot.settling && snapshot.status === "ready";
}

function signatureOf(
  projectPath: string,
  epoch: number,
  snapshot: AttentionSnapshot,
  queueIds: readonly string[],
): string {
  const gone = landed(snapshot);
  const shown: string[] = [];
  for (const [id, entry] of entries) {
    if (entry.projectPath !== projectPath || entry.epoch !== epoch) continue;
    if (gone && !queueIds.includes(id)) continue;
    for (const key of entry.keys)
      shown.push(`${key}\t${entry.verb}\t${entry.suggestion ? 1 : 0}`);
  }
  return shown.sort().join("\n");
}

export function useWaitingWords(
  projectPath: string,
  epoch: number,
): ReadonlyMap<string, WaitingMark> {
  const signature = useOfflineAttentionSelect(
    projectPath,
    (snapshot, queueIds) => signatureOf(projectPath, epoch, snapshot, queueIds),
  );

  useEffect(() => {
    if (!landed(attentionNow(projectPath))) return;
    const queued = new Set(queuedCommandIdsOf(projectPath));
    for (const [id, entry] of entries)
      if (entry.projectPath === projectPath && !queued.has(id))
        entries.delete(id);
  }, [signature, projectPath]);

  const last = useRef<{
    signature: string;
    map: ReadonlyMap<string, WaitingMark>;
  }>({ signature: "", map: EMPTY });
  if (last.current.signature !== signature) {
    const map = new Map<string, WaitingMark>();
    for (const line of signature.split("\n")) {
      const [key, verb, suggestion] = line.split("\t");
      if (key && (verb === "cut" || verb === "mute"))
        map.set(key, { verb, suggestion: suggestion === "1" });
    }
    last.current = { signature, map: map.size === 0 ? EMPTY : map };
  }
  return last.current.map;
}
