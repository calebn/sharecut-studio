import type { VersionProblem } from "../api";

/** Said when the server marks a tool or model unsupported without a sentence. It is the server's own wording for audio tools. */
export const NOT_ON_THIS_DEVICE =
  "ShareCut can't process audio on this device yet.";

export function unsupportedSentence(hint: string | null | undefined): string {
  return hint ? hint : NOT_ON_THIS_DEVICE;
}

export const TOOLS_MISSING_DESKTOP_DETAIL =
  "Download ShareCut Studio again from where you got it, replace this copy, then reopen it. Your episodes are not affected.";

export const TOOLS_MISSING_REINSTALL_DETAIL =
  "Reinstall ShareCut Studio to restore them.";

export function versionProblemSentence(
  problem: VersionProblem,
  options?: { onPhone?: boolean },
): string {
  const { kind, found, needed } = problem;
  const wanted = `${needed} or a later ${needed.split(".")[0]}.x`;
  if (kind === "mismatch") {
    return `FFmpeg ${found.ffmpeg} and FFprobe ${found.ffprobe} don't match. ShareCut needs a matching pair, ${wanted}.`;
  }
  const have = [
    found.ffmpeg ? `FFmpeg ${found.ffmpeg}` : null,
    found.ffprobe ? `FFprobe ${found.ffprobe}` : null,
  ].filter((part) => part !== null);
  const subject = options?.onPhone ? "This app build" : "This computer";
  return `${subject} has ${have.join(" and ")}, but ShareCut needs ${wanted}.`;
}
