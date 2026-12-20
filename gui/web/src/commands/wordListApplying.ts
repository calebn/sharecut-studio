import { useSyncExternalStore } from "react";

let applying = false;
const listeners = new Set<() => void>();

export function setWordListApplying(next: boolean): void {
  if (applying === next) return;
  applying = next;
  for (const listener of [...listeners]) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useWordListApplying(): boolean {
  return useSyncExternalStore(
    subscribe,
    () => applying,
    () => false,
  );
}
