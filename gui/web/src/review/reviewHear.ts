import { useSyncExternalStore } from "react";
import type { AuditionSide } from "../system/auditionWindow";

interface Published {
  canHear: boolean;
  hear: (side: AuditionSide) => void;
}

const nothing = () => undefined;
const IDLE: Published = { canHear: false, hear: nothing };

let current = IDLE;
const listeners = new Set<() => void>();

function replace(next: Published) {
  current = next;
  for (const listener of listeners) listener();
}

export const reviewHear = {
  get: () => current,
  publish: (next: Published) => replace(next),
  clear: () => replace(IDLE),
  subscribe: (listener: () => void) => {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  },
};

export function useReviewCanHear(): boolean {
  return useSyncExternalStore(
    reviewHear.subscribe,
    () => current.canHear,
    () => false,
  );
}

export function hearsSide(
  item: { kind: string } | null,
  carries: { waveform: boolean; change: boolean },
): boolean {
  return (
    item !== null &&
    item.kind !== "unsure-word" &&
    (carries.waveform || carries.change)
  );
}
