import type { CoverProps } from "../system/Cover";
import { SAVED_DOCK_LINE, savingPercentLine } from "../system/roomViewModel";
import { AVAILABLE_AUDIO } from "./audioConfirmation";
import type { KeeperRecoveryActions } from "./upload/useKeeperRecoveryActions";
import type { RemovedSend } from "./useRemovedSend";

type UnsentSource = {
  keeperActions: KeeperRecoveryActions;
  localUnreadable?: boolean;
};

export const page = { size: "page" } as const;

const SAVING_LABEL = "Saving…";

const JOIN_AGAIN_COPY = "Or join again from this page.";

const SAVED_BUT_VIDEO_END =
  "Saved to project, except the end of your video, which is still on this device. You can close this page.";

const UNREADABLE_DEVICE_COPY =
  "We couldn't check this device. Try saving it again, or save a copy.";

/** Said where this browser's storage could not be read at all. */
const UNREADABLE_STORAGE = "Browser storage couldn't be read on this device.";

export function runningLabel(
  actions: KeeperRecoveryActions,
  kind: "download" | "recover",
): string | undefined {
  return actions.running === kind ? SAVING_LABEL : undefined;
}

export function downloadedCover(
  actions: KeeperRecoveryActions,
  host: string,
): CoverProps {
  return {
    ...page,
    glyph: "download",
    title: "Check your downloads",
    children: `Look for the zip file of your recording and send it to ${host}. If it isn't there, save it again.`,
    secondary: actions.download
      ? {
          label: "Save it again",
          onClick: actions.download,
          busy: actions.busy,
          busyLabel: runningLabel(actions, "download"),
        }
      : undefined,
  };
}

export function unsentRecordingCover(
  source: UnsentSource,
  host: string,
  joinAgain: (() => void) | undefined,
): CoverProps {
  if (source.keeperActions.downloaded) {
    return downloadedCover(source.keeperActions, host);
  }
  const { download, recover } = source.keeperActions;
  const offerJoinAgain = source.localUnreadable ? undefined : joinAgain;
  return {
    ...page,
    glyph: "door-open",
    title: "Your recording didn't finish saving",
    children: source.keeperActions.limited
      ? "Keep this browser's data to protect the recording."
      : source.localUnreadable
        ? UNREADABLE_DEVICE_COPY
        : `It's safe on this device. Save it and send it to ${host}.${offerJoinAgain ? ` ${JOIN_AGAIN_COPY}` : ""}`,
    primary: download
      ? {
          label: source.keeperActions.limited
            ? AVAILABLE_AUDIO
            : "Save my recording",
          onClick: download,
          busy: source.keeperActions.busy,
          busyLabel: runningLabel(source.keeperActions, "download"),
        }
      : undefined,
    secondary: recover
      ? {
          label: "Try saving again",
          onClick: recover,
          busy: source.keeperActions.busy,
          busyLabel: runningLabel(source.keeperActions, "recover"),
        }
      : undefined,
    tertiary: offerJoinAgain
      ? {
          label: "Join again",
          onClick: offerJoinAgain,
          busy: source.keeperActions.busy,
        }
      : undefined,
  };
}

export function removedTitle(host: string): string {
  return `${host.charAt(0).toUpperCase()}${host.slice(1)} removed you`;
}

export function refusedLine(host: string): string {
  return `${host.charAt(0).toUpperCase()}${host.slice(1)} isn't accepting more recordings from you.`;
}

/** Where a removed guest's only recording here is video, listed below the cover. */
function videoOnlyLine(host: string, sendIt: boolean): string {
  return sendIt
    ? `Your video stays in this browser. If ${host} doesn't have it, save a copy of each part below and send the files to them.`
    : "Your video stays in this browser. You can save a copy of each part below.";
}

/** A removed guest this page can send nothing more for: their copy is theirs. */
function closedSendCover(
  keeperActions: KeeperRecoveryActions,
  phase: Extract<RemovedSend["phase"], { kind: "closed" }>,
  host: string,
  saved: boolean,
): CoverProps {
  const { refused, audio, unreadable } = phase;
  /** This device still holds audio or unsent video of theirs. */
  const holdsRecording = phase.takes !== null;
  // Save my recording saves audio only, so it waits for audio to save.
  const actions = audio
    ? keeperActions
    : { ...keeperActions, download: undefined };
  const lines =
    saved && !actions.limited
      ? [`Your recording is saved to ${host}'s project.`]
      : [];
  if (refused) {
    lines.push(refusedLine(host));
  } else if (holdsRecording) {
    lines.push("This page can't send anything more from you.");
  }
  if (actions.download && !actions.limited) {
    lines.push(
      refused || saved
        ? "Your copy stays in this browser. You can save it to your device."
        : `Your copy stays in this browser. If ${host} doesn't have it, save it and send it to them.`,
    );
  } else if (holdsRecording && !audio) {
    lines.push(videoOnlyLine(host, !(refused || saved)));
  }
  // With no audio found, unread storage may still hold some.
  if (unreadable && !audio) lines.push(UNREADABLE_STORAGE);
  if (actions.downloaded) lines.push("Check your downloads.");
  return {
    ...page,
    glyph: "door-open",
    title: removedTitle(host),
    children: lines.join(" "),
    primary: actions.download
      ? {
          label: actions.limited
            ? AVAILABLE_AUDIO
            : actions.downloaded
              ? "Save it again"
              : "Save my recording",
          onClick: actions.download,
          busy: actions.busy,
          busyLabel: runningLabel(actions, "download"),
        }
      : undefined,
  };
}

export function removedSendCover(
  source: UnsentSource,
  send: RemovedSend,
  host: string,
  saved = false,
): CoverProps {
  const { phase } = send;
  if (phase.kind === "closed") {
    return closedSendCover(source.keeperActions, phase, host, saved);
  }
  if (phase.kind === "unsent" && !phase.audio) {
    return {
      ...page,
      glyph: "door-open",
      title: "Your recording didn't finish saving",
      children: `Your video is safe on this device. Save a copy of each part below and send the files to ${host}.`,
      secondary: { label: "Try saving again", onClick: send.retry },
    };
  }
  if (phase.kind === "unsent") {
    return unsentRecordingCover(
      {
        ...source,
        localUnreadable: false,
        keeperActions: {
          ...source.keeperActions,
          recover: send.retry,
          busy: false,
          running: null,
        },
      },
      host,
      undefined,
    );
  }
  return {
    ...page,
    glyph: "door-open",
    title: "This session has ended",
    children:
      phase.kind === "sending"
        ? savingPercentLine(phase.percent)
        : phase.kind === "saved" && phase.videoCutShort
          ? SAVED_BUT_VIDEO_END
          : SAVED_DOCK_LINE,
  };
}
