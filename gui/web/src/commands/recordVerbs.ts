import type { EditFacts } from "../edit/editSelection";
import {
  replaceableSpan,
  replaceTargetOf,
  scriptOf,
} from "../edit/pickupTarget";
import { wordsApart } from "../edit/selectionClipboard";
import { canManageProjects } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import type { PendingRecordTarget } from "../state/stageSlice";
import { executePointerCommand } from "./pointer";
import type { ExecuteResult } from "./types";

const RECORD_OVER_HINT = {
  words: "Opens Record to replace these words",
  range: "Opens Record to replace this part",
} as const;

const disabled = (reason: string): ExecuteResult => ({
  status: "disabled",
  reason,
});

export function recordBarItem(facts: EditFacts, rangeLike: boolean) {
  return rangeLike
    ? {
        id: "record" as const,
        label: "Record over",
        hint: RECORD_OVER_HINT[facts.kind === "words" ? "words" : "range"],
      }
    : { id: "record" as const, label: "Record here" };
}

export async function openRecordWith(
  target: PendingRecordTarget,
): Promise<ExecuteResult> {
  const opened = await executePointerCommand("stage.record");
  if (opened.status !== "ok") return opened;
  useDawStore.getState().setPendingRecordTarget(target);
  return opened;
}

export async function recordOver(facts: EditFacts): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (!canManageProjects(s.projectPath))
    return disabled("Only the host can record");
  const apart = s.project && wordsApart(s.project, s.selection);
  if (apart) return disabled(apart);
  const span = replaceableSpan(facts.span, s.project);
  if (!span) return disabled("Select words or a range on the timeline first");
  return openRecordWith(
    replaceTargetOf(span, scriptOf(s.selection, s.project), s.project),
  );
}
