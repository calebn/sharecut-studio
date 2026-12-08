import { isProgrammaticUi } from "../presence/followSync";
import { useDawStore } from "../state/dawStore";
import { HISTORY_PREVIEW_REASON } from "../state/historyPreviewSlice";
import { COMMANDS } from "./catalog";
import {
  buildCommandContext,
  type CommandContext,
  evaluateWhen,
} from "./context";
import type { CommandDef, CommandHandler, ExecuteResult } from "./types";
import { cancelUserStageSwitch, markUserStageSwitch } from "./userStageSwitch";

const handlers = new Map<string, CommandHandler>();

const PREVIEW_BLOCKED: ReadonlySet<string> = new Set([
  "history.undo",
  "history.redo",
]);

export function historyPreviewBlocks(def: CommandDef): boolean {
  return (
    useDawStore.getState().historyPreview != null &&
    (def.mutates === true || PREVIEW_BLOCKED.has(def.id))
  );
}

export function registerCommand(id: string, handler: CommandHandler): void {
  handlers.set(id, handler);
}

export function listRegisteredIds(): string[] {
  return [...handlers.keys()].sort();
}

export function clearRegisteredCommands(): void {
  handlers.clear();
}

/**
 * Run a UX command by stable id.
 * @param skipWhen When true (button click), skip keyboard when-clauses.
 */
export async function execute(
  id: string,
  args: Record<string, unknown> = {},
  options?: { ctx?: CommandContext; skipWhen?: boolean; stageTab?: boolean },
): Promise<ExecuteResult> {
  const def = COMMANDS[id];
  if (!def) {
    return { status: "unknown" };
  }
  const handler = handlers.get(id);
  if (!handler) {
    return { status: "unknown" };
  }
  if (historyPreviewBlocks(def)) {
    return { status: "disabled", reason: HISTORY_PREVIEW_REASON };
  }
  const ctx = options?.ctx ?? buildCommandContext();
  if (!options?.skipWhen) {
    const gate = evaluateWhen(def.when, ctx);
    if (!gate.ok) {
      return { status: "disabled", reason: gate.reason };
    }
  }
  const stageBefore = useDawStore.getState().stage;
  if (id.startsWith("stage."))
    markUserStageSwitch(options?.stageTab ? "tab" : "command");
  const result = await handler(args, ctx);
  if (id.startsWith("stage.") && useDawStore.getState().stage === stageBefore)
    cancelUserStageSwitch();
  if (def.breaksFollow && result.status === "ok" && !isProgrammaticUi()) {
    useDawStore.getState().stopFollow("local");
  }
  return result;
}
