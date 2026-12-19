import type { GlossaryEntryResponse } from "../types/api.generated";

export type WordListChange =
  | { kind: "added"; entry: GlossaryEntryResponse }
  | { kind: "removed"; id: string };

type Listener = (change: WordListChange) => void;

const listeners = new Map<string, Set<Listener>>();

export function onWordListChanged(
  projectPath: string,
  listener: Listener,
): () => void {
  const known = listeners.get(projectPath) ?? new Set<Listener>();
  known.add(listener);
  listeners.set(projectPath, known);
  return () => {
    known.delete(listener);
    if (known.size === 0 && listeners.get(projectPath) === known)
      listeners.delete(projectPath);
  };
}

export function notifyWordListChanged(
  projectPath: string,
  change: WordListChange,
): void {
  for (const listener of [...(listeners.get(projectPath) ?? [])]) {
    try {
      listener(change);
    } catch {
      continue;
    }
  }
}

export function resetWordListChangedForTests(): void {
  listeners.clear();
}
