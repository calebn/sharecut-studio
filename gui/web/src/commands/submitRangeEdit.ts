import { submitDocumentCommand } from "../api";
import { useDawStore } from "../state/dawStore";
import { DocumentCommand } from "../types/documentCommands.generated";
import type { ExactRangeTarget } from "../types/project";

export function submitRangeEdit(
  action: "cut" | "mute",
  targets: readonly ExactRangeTarget[],
  mode: "gap" | "ripple" = "gap",
  /** The ranges are words of the Script: a mute takes their part on other split lanes too. */
  words = false,
) {
  return submitDocumentCommand(
    useDawStore.getState().projectPath,
    DocumentCommand.EditSelectedRange,
    { action, targets, mode, ...(words && { words }) },
  );
}
