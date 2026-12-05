import { useDawStore } from "../state/dawStore";
import { errorMessage } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";
import type { ExecuteResult } from "./types";

export function announceRefusal(result: ExecuteResult): ExecuteResult {
  if (
    result.status === "disabled" &&
    !result.told &&
    result.reason.trim().length > 0
  ) {
    useDawStore
      .getState()
      .announceStatus(result.reason, result.hint ? {} : { tone: "error" });
  }
  return result;
}

export function announceFailure(label: string, error: unknown): void {
  useDawStore
    .getState()
    .announceStatus(toastCopy("action.failed", label, errorMessage(error)), {
      tone: "error",
    });
}

export async function runAndAnnounceRefusal(
  run: () => Promise<ExecuteResult>,
): Promise<ExecuteResult> {
  return announceRefusal(await run());
}
