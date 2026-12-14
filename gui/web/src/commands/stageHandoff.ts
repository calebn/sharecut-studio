import { unavailableReason } from "../utils/disabledReason";
import { registerCommand } from "./execute";

export const NO_STAGE_HANDOFF_REASON = "Open Prepare to take the hand-off";

export type StageHandoffAction = {
  /** Why the hand-off cannot run now; absent when it can. */
  disabledReason?: string;
  run: () => void;
};

let current: StageHandoffAction | null = null;
const listeners = new Set<() => void>();

function notify(): void {
  for (const listener of listeners) listener();
}

/** Current open stage's hand-off action, or null when the stage offers none. */
export function stageHandoffAction(): StageHandoffAction | null {
  return current;
}

/** Subscribe to open-stage hand-off changes (for `useSyncExternalStore`). */
export function subscribeStageHandoff(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** The open stage's hand-off button, for Mod+Enter. Returns the cleanup that withdraws it. */
export function offerStageHandoff(action: StageHandoffAction): () => void {
  current = action;
  notify();
  return () => {
    if (current === action) {
      current = null;
      notify();
    }
  };
}

export function registerStageHandoffCommand(): void {
  registerCommand("stage.handoff", () => {
    if (!current) {
      return { status: "disabled", reason: NO_STAGE_HANDOFF_REASON };
    }
    const reason = unavailableReason(current.disabledReason);
    if (reason !== undefined) {
      return { status: "disabled", reason };
    }
    current.run();
    return { status: "ok" };
  });
}
