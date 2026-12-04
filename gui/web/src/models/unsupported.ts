import type { VersionProblem } from "../api";

/** Said when the server marks a tool or model unsupported without a sentence. It is the server's own wording for audio tools. */
export const NOT_ON_THIS_DEVICE =
  "ShareCut can't process audio on this device yet.";

export function unsupportedSentence(hint: string | null | undefined): string {
  return hint ? hint : NOT_ON_THIS_DEVICE;
}

export const TOOLS_GUIDE =
  "https://github.com/calebn/sharecut-studio/blob/main/docs/setup.md#acquire-the-pinned-ffmpeg-pair";
export const TOOLS_GUIDE_LABEL = "Setup guide for the audio tools";

export const TOOLS_MISSING_TITLE = "Audio tools are missing.";
export const TOOLS_WRONG_VERSION_TITLE =
  "Audio tools need a compatible version.";
export const DESKTOP_TOOLS_MISSING_TITLE =
  "ShareCut's audio tools are missing.";

export const TOOLS_MISSING_DESKTOP_DETAIL =
  "Download ShareCut Studio again from where you got it, replace this copy, then reopen it. Your episodes are not affected.";

export const TOOLS_MISSING_REINSTALL_DETAIL =
  "Reinstall ShareCut Studio to restore them.";

export type ToolsMissingCopy = {
  title: string;
  detail: string;
  guideUrl: string | null;
};

export function toolsMissingCopy({
  desktop = false,
  onPhone = false,
  versionProblem = null,
}: {
  desktop?: boolean;
  onPhone?: boolean;
  versionProblem?: VersionProblem | null;
}): ToolsMissingCopy {
  if (desktop) {
    return {
      title: DESKTOP_TOOLS_MISSING_TITLE,
      detail: TOOLS_MISSING_DESKTOP_DETAIL,
      guideUrl: null,
    };
  }
  const guideUrl = onPhone ? null : TOOLS_GUIDE;
  if (versionProblem) {
    return {
      title: TOOLS_WRONG_VERSION_TITLE,
      detail: versionProblemSentence(versionProblem, { onPhone }),
      guideUrl,
    };
  }
  return {
    title: TOOLS_MISSING_TITLE,
    detail: TOOLS_MISSING_REINSTALL_DETAIL,
    guideUrl,
  };
}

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
