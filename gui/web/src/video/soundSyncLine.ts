import type {
  CameraImportResult,
  CameraSoundSyncResult,
  CamerasImportResult,
} from "../api";
import { plural } from "../utils/format";

const names = new Intl.ListFormat("en", { type: "conjunction" });

/** What came of listening to the cameras, and what is left for the host to do. */
export function soundSyncLine(result: CameraSoundSyncResult): string {
  const { synced, not_heard: notHeard, missing, changed } = result;
  const { by_timecode: byTimecode, to_check: toCheck } = result;
  const lines: string[] = [];
  if (synced.length > 0) {
    lines.push(
      `${names.format(synced)} ${synced.length === 1 ? "is" : "are"} in sync.`,
    );
  }
  if (byTimecode.length > 0) {
    lines.push(
      byTimecode.length === 1
        ? `${byTimecode[0]} is in place by its timecode, to about a frame. Check it once in Monitor.`
        : `${names.format(byTimecode)} are in place by their timecodes, to about a frame. Check them once in Monitor.`,
    );
  }
  if (toCheck.length > 0) {
    lines.push(
      `ShareCut found a place for ${names.format(toCheck)} by timecode, but nothing else confirms it. Press Use this place, then check the picture in Monitor.`,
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
  if (changed.length > 0) {
    lines.push(
      changed.length === 1
        ? `${changed[0]} was changed while ShareCut listened, so it stays as it is now. To use its sound instead, press its Sync button.`
        : `${names.format(changed)} were changed while ShareCut listened, so they stay as they are now. To use their sound instead, press each one's own Sync button.`,
    );
  }
  return lines.join(" ") || "Every camera is already in sync.";
}

/** Whether a camera was lined up or not. None is when it was removed while it was listened to. */
function saysOfSound(result: CameraSoundSyncResult): boolean {
  return [
    result.synced,
    result.by_timecode,
    result.to_check,
    result.not_heard,
    result.missing,
    result.changed,
  ].some((cameras) => cameras.length > 0);
}

/** What came of the import of one camera, then of lining it up, a line each. */
export function cameraImportLines(result: CameraImportResult): string[] {
  const { name, files, sound } = result;
  const lines = [`Imported ${files} ${plural(files, "file")} for ${name}.`];
  if (sound && saysOfSound(sound)) lines.push(soundSyncLine(sound));
  if (result.sync_failed) {
    lines.push(
      "ShareCut couldn't line it up. Press its Sync button to try again.",
    );
  }
  if (result.sync_cancelled) {
    lines.push(
      "Cancelled before it was lined up with the sound. Press its Sync button to do that.",
    );
  }
  return lines;
}

/** What came of the cameras of a folder. */
export function camerasImportLine(result: CamerasImportResult): string {
  const { imported, new_people: added, present, refused } = result;
  const followers = imported.filter((name) => !added.includes(name));
  return [
    added.length > 0 &&
      `Added ${names.format(added)}${added.length === 1 ? "" : ", each"} with their sound and camera.`,
    ...result.sound_notes,
    followers.length > 0 && `Imported ${names.format(followers)}.`,
    present.length > 0 &&
      `${names.format(present)} ${present.length === 1 ? "was" : "were"} in the show already.`,
    ...refused.map(
      ({ label, reason }) => `${label} wasn't imported: ${reason}`,
    ),
    saysOfSound(result) && soundSyncLine(result),
    result.sync_failed &&
      "ShareCut couldn't line them up. Press Sync all cameras to try again.",
  ]
    .filter(Boolean)
    .join(" ");
}
