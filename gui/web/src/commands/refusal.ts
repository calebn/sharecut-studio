import { useDawStore } from "../state/dawStore";
import { errorMessage } from "../utils/apiError";
import { COMMANDS } from "./catalog";
import type { ExecuteResult } from "./types";

export function announceRefusal(
  result: ExecuteResult,
  commandId?: string,
): ExecuteResult {
  if (
    result.status === "disabled" &&
    !result.told &&
    result.reason.trim().length > 0
  ) {
    useDawStore
      .getState()
      .announceStatus(
        result.reason,
        commandId && COMMANDS[commandId]?.quietRefusal ? {} : { tone: "error" },
      );
  }
  return result;
}

export function announceFailure(label: string, error: unknown): void {
  useDawStore
    .getState()
    .announceStatus(`${label} failed: ${errorMessage(error)}`, {
      tone: "error",
    });
}

export async function runAndAnnounceRefusal(
  run: () => Promise<ExecuteResult>,
  commandId?: string,
): Promise<ExecuteResult> {
  return announceRefusal(await run(), commandId);
}
