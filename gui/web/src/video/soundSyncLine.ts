import type { CameraSoundSyncResult } from "../api";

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
      `ShareCut can't open ${names.format(missing)}, or the recording it follows. Relink it, then sync again.`,
    );
  }
  return lines.join(" ") || "Every camera is already in sync.";
}
