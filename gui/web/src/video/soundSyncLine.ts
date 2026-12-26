import type { CameraSoundSyncResult, CamerasImportResult } from "../api";

const names = new Intl.ListFormat("en", { type: "conjunction" });

/** What came of listening to the cameras, and what is left for the host to do. */
export function soundSyncLine(result: CameraSoundSyncResult): string {
  const { synced, not_heard: notHeard, missing } = result;
  const lines: string[] = [];
  if (synced.length > 0) {
    lines.push(
      `${names.format(synced)} ${synced.length === 1 ? "is" : "are"} in sync.`,
    );
  }
  if (notHeard.length > 0) {
    lines.push(
      `ShareCut couldn't match the sound of ${names.format(notHeard)} to the recording. Type a manual offset, then press ${notHeard.length === 1 ? "its" : "each one's own"} Sync button.`,
    );
  }
  if (missing.length > 0) {
    lines.push(
      `ShareCut can't open ${names.format(missing)}, or the recording it follows. Find the file again, then press Sync.`,
    );
  }
  return lines.join(" ") || "Every camera is already in sync.";
}

/** What came of the cameras of a folder. */
export function camerasImportLine(result: CamerasImportResult): string {
  const { imported, present, refused } = result;
  const listened =
    result.synced.length + result.not_heard.length + result.missing.length > 0;
  return [
    imported.length > 0 && `Imported ${names.format(imported)}.`,
    present.length > 0 &&
      `${names.format(present)} ${present.length === 1 ? "was" : "were"} in the show already.`,
    ...refused.map(
      ({ label, reason }) => `${label} wasn't imported: ${reason}`,
    ),
    listened && soundSyncLine(result),
    result.sync_failed &&
      "ShareCut couldn't line them up. Press Sync all cameras to try again.",
  ]
    .filter(Boolean)
    .join(" ");
}
