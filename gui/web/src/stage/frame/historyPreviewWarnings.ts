import { plural } from "../../utils/format";

export function historyPreviewWarnings(
  clearedUndone: number,
  commentsRemoved: number,
  recordingsRemoved: number,
  cameraPlacesKept: number,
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
  if (recordingsRemoved > 0) {
    lines.push(
      `${recordingsRemoved} ${plural(recordingsRemoved, "recording")} made since then ${
        recordingsRemoved > 1 ? "leave" : "leaves"
      } the episode. You can add ${recordingsRemoved > 1 ? "them" : "it"} again in Record.`,
    );
  }
  if (cameraPlacesKept > 0) {
    lines.push(
      `${cameraPlacesKept} camera ${plural(cameraPlacesKept, "file")} synced since then ${
        cameraPlacesKept > 1 ? "stay" : "stays"
      } in sync.`,
    );
  }
  return lines;
}
