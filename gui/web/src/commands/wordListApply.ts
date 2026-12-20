import { replyHistoryHead, submitDocumentCommand } from "../api";
import { useDawStore } from "../state/dawStore";
import type { AnnounceOptions, ToastAction } from "../state/types";
import { DocumentCommand } from "../types/documentCommands.generated";
import { ApiError } from "../utils/apiError";
import { toastCopy } from "../utils/toastCatalog";

export const UNDO_APPLY_NAME = "Undo apply word list";
export const APPLY_RUNNING_REASON =
  "You can apply the word list when the run finishes.";

export function applyButton(): HTMLElement | null {
  return document.querySelector<HTMLElement>(
    "[data-word-list] .sys-wordlist-apply",
  );
}

export type ApplyOutcome = "applied" | "nothing" | "queued" | "failed";

type Scope = { projectPath: string; projectEpoch: number };

function isCurrent(scope: Scope): boolean {
  const live = useDawStore.getState();
  return (
    live.projectPath === scope.projectPath &&
    live.projectEpoch === scope.projectEpoch
  );
}

function changedPlaces(reply: Record<string, unknown>): number {
  const command = reply.command as
    | { payload?: { result?: { changed?: unknown } } }
    | undefined;
  const changed = command?.payload?.result?.changed;
  return typeof changed === "number" && changed > 0 ? changed : 0;
}

type FailureKey =
  | "wordList.applyBusy"
  | "wordList.applyRunning"
  | "wordList.applyFailed";

function failureKey(error: unknown): FailureKey {
  const code = error instanceof ApiError ? error.code : null;
  if (code === "project_busy") return "wordList.applyBusy";
  if (code === "job_running") return "wordList.applyRunning";
  return "wordList.applyFailed";
}

export async function applyWordList(
  scope: Scope,
  options: {
    returnFocus: AnnounceOptions["returnFocus"];
    retry: () => Promise<unknown>;
  },
): Promise<ApplyOutcome> {
  const { announceStatus } = useDawStore.getState();
  let reply: Record<string, unknown>;
  try {
    reply = await submitDocumentCommand(
      scope.projectPath,
      DocumentCommand.ApplyWordList,
      {},
    );
  } catch (error) {
    if (!isCurrent(scope)) return "failed";
    const key = failureKey(error);
    const retry: ToastAction | undefined =
      key === "wordList.applyBusy"
        ? {
            label: "Try again",
            run: async () => {
              await options.retry();
            },
          }
        : undefined;
    announceStatus(toastCopy(key), {
      tone: "error",
      returnFocus: options.returnFocus,
      ...(retry ? { action: retry } : {}),
    });
    return "failed";
  }
  if (!isCurrent(scope)) return "applied";
  if (reply.queued === true) {
    announceStatus(toastCopy("wordList.applyQueued"), {
      returnFocus: options.returnFocus,
    });
    return "queued";
  }
  const places = changedPlaces(reply);
  const undo = replyHistoryHead(reply);
  if (places === 0 || undo === null) {
    announceStatus(toastCopy("wordList.applyNothing"), {
      returnFocus: options.returnFocus,
    });
    return "nothing";
  }
  announceStatus(toastCopy("wordList.applied", places), {
    undo,
    undoAriaLabel: UNDO_APPLY_NAME,
    returnFocus: options.returnFocus,
  });
  return "applied";
}
