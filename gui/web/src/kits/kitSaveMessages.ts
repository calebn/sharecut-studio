import { type KitSaveResult, kitSaveRefusal } from "../api";
import { errorMessage } from "../utils/apiError";

export const KIT_SAVE_FAILED = "The kit didn't save. Try again.";

const REFUSALS = {
  kit_name_invalid: "A kit name needs at least one letter, digit or symbol.",
  kit_segment_missing:
    "A segment in this kit was removed from the library. Remove it from the list, then save again.",
  kit_changed: "This kit changed. Cancel and reopen the latest version.",
  kit_busy: "Another action is using the kit library. Try again.",
  kit_write_failed:
    "The kit library couldn't be written to. Check that there is room on the disk, then try again.",
} as const;

/** The failure line for a refused or failed save; the studio's own words for `kit_invalid`. */
export function kitSaveMessage(error: unknown): string {
  const refusal = kitSaveRefusal(error);
  if (refusal === null || refusal === "kit_invalid") {
    return errorMessage(error, KIT_SAVE_FAILED);
  }
  // The studio names each entry that is gone; the fixed line is the fallback.
  if (refusal === "kit_segment_missing") {
    return error instanceof Error && error.message.trim() !== ""
      ? error.message
      : REFUSALS.kit_segment_missing;
  }
  return REFUSALS[refusal];
}

export function kitSavedMessage(
  name: string,
  result: KitSaveResult,
  count: number,
): string {
  if (result.status === "unchanged") {
    return `${name} already has these segments. Nothing changed.`;
  }
  if (result.status === "new_version") {
    return `Saved a new version of ${name} (v${result.version}). The earlier version is kept.`;
  }
  return `Saved the kit ${name} with ${count} ${count === 1 ? "segment" : "segments"}.`;
}
