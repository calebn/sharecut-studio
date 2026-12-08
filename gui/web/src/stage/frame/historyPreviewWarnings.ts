import { plural } from "../../utils/format";

export function historyPreviewWarnings(
  clearedUndone: number,
  commentsRemoved: number,
): string[] {
  const lines: string[] = [];
  if (clearedUndone > 0) {
    lines.push(
      `${clearedUndone} undone ${plural(clearedUndone, "step")} will be cleared.`,
    );
  }
  if (commentsRemoved > 0) {
    lines.push(
      `${commentsRemoved} ${plural(commentsRemoved, "comment")} made since then go away until you Undo.`,
    );
  }
  return lines;
}
