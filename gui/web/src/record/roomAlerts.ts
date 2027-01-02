import {
  type CantHearReason,
  cantHearCopy,
  LIVE_KEYS_TEMPORARY_COPY,
  LIVE_NO_LINK_KEYS_COPY,
  LIVE_NO_LINK_KEYS_LISTENER_COPY,
  LIVE_UNSUPPORTED_COPY,
  LIVE_UNSUPPORTED_HOST_COPY,
  LIVE_UNSUPPORTED_LISTENER_COPY,
  type RoomAlertInput,
  staleLinkCopy,
} from "../system/roomAlertModel";
import { takeNumbersText } from "../system/roomPhase";
import {
  type CaptureHealth,
  captureAttention,
  type RecordRoomState,
  storageRetryCanHelp,
} from "./types";

export function captureGapMessage(indices: readonly number[]): string {
  const takes = indices.map((index) => ({
    take: index + 1,
    notRecorded: false,
  }));
  return `Part of your audio is missing from ${takes.length === 1 ? "take" : "takes"} ${takeNumbersText(takes)}.`;
}

export type RoomAlertSource = {
  state: RecordRoomState | undefined;
  captureHealth: CaptureHealth;
  keeperError: string | null;
  incompleteTakes?: readonly number[];
  micLost: boolean;
  /** The host only: Start waits for this mic, so losing it between takes is worth an alert too. */
  startNeedsMic?: boolean;
  sinkError: string | null;
  uploadError: string | null;
  recoverable: boolean;
  monitorError: string | null;
  transportError: string | null;
  hydrateError: string | null;
  clipping: boolean;
  mutedSpeech: boolean;
  micCheckFailed?: boolean;
  /** The host only: why the open take has lost their video (#6042). */
  videoStopped?: string | null;
  /** The host only: names of guests whose link is out of date, so they can't hear the room. */
  staleLinks?: readonly string[];
  /** The host only: people whose page says it can't hear the room, one group per reason. */
  cantHear?: readonly CantHearGroup[];
  /** The host only: problems from a stopped take whose audio was lost or partial. */
  incompleteProblems?: string | null;
};

/** People who can't hear the room for one reason; `recorded` when every one of them is. */
export type CantHearGroup = {
  reason: CantHearReason;
  names: readonly string[];
  recorded: boolean;
};

export type RoomAlertActions = {
  retryMic?: () => void;
  checkMic?: () => void;
  retryStorage?: () => void;
  retryKeeper?: () => void;
  resumeUpload?: () => void;
  recover?: () => void;
  retryMonitor?: () => void;
  dismiss?: () => void;
};

const LIVE_LOCKS: ReadonlySet<string> = new Set([
  LIVE_NO_LINK_KEYS_COPY,
  LIVE_NO_LINK_KEYS_LISTENER_COPY,
  LIVE_UNSUPPORTED_COPY,
  LIVE_UNSUPPORTED_LISTENER_COPY,
  LIVE_UNSUPPORTED_HOST_COPY,
  LIVE_KEYS_TEMPORARY_COPY,
]);

export function roomAlerts(
  source: RoomAlertSource,
  actions: RoomAlertActions = {},
): RoomAlertInput[] {
  const { state } = source;
  const onAir = state === "recording" || state === "paused";
  const micLostShown =
    source.micLost && (onAir || source.startNeedsMic === true);
  const { noAudio } = captureAttention(
    state,
    source.keeperError ? "failed" : source.captureHealth,
    micLostShown,
  );
  const alerts: RoomAlertInput[] = [];
  if (micLostShown) {
    alerts.push({ kind: "mic-lost", onAction: actions.retryMic });
  } else if (
    onAir &&
    source.captureHealth === "failed" &&
    !source.keeperError
  ) {
    alerts.push({ kind: "mic-missing", onAction: actions.retryMic });
  }
  if (noAudio) {
    alerts.push({
      kind: "no-audio",
      onAction: actions.checkMic,
      checkFailed: source.micCheckFailed,
    });
  }
  if (source.sinkError) {
    alerts.push({
      kind: "storage-failed",
      onAction: storageRetryCanHelp(source.sinkError)
        ? actions.retryStorage
        : undefined,
    });
  } else if (source.keeperError) {
    alerts.push({ kind: "storage-failed", onAction: actions.retryKeeper });
  }
  if (source.uploadError) {
    alerts.push({ kind: "saving-failed", onAction: actions.resumeUpload });
  }
  const missing = [
    source.incompleteTakes?.length && captureGapMessage(source.incompleteTakes),
    state === "stopped" && source.incompleteProblems?.trim(),
  ]
    .filter(Boolean)
    .join(" ");
  if (missing) alerts.push({ kind: "take-incomplete", message: missing });
  if (source.recoverable && actions.recover) {
    alerts.push({ kind: "recovery", onAction: actions.recover });
  }
  if (source.videoStopped) {
    alerts.push({ kind: "video-stopped", message: source.videoStopped });
  }
  if (source.monitorError && LIVE_LOCKS.has(source.monitorError)) {
    // A page that can't hear an encrypted room says why; Retry wouldn't help.
    alerts.push({ kind: "live-locked", message: source.monitorError });
  } else if (source.monitorError) {
    alerts.push({ kind: "monitor-failed", onAction: actions.retryMonitor });
  }
  if (source.staleLinks?.length) {
    // They record fine; only the host can send a link that works.
    alerts.push({
      kind: "guest-stale-link",
      message: staleLinkCopy(source.staleLinks),
    });
  }
  for (const group of source.cantHear ?? []) {
    if (group.names.length === 0) continue;
    // Only the host can help: a new link, or a word about their browser.
    alerts.push({
      kind: "guest-cant-hear",
      subject: group.reason,
      message: cantHearCopy(group.reason, group.names, group.recorded),
    });
  }
  if (source.clipping && state === "recording") {
    alerts.push({ kind: "clipping" });
  }
  if (source.mutedSpeech && onAir) {
    alerts.push({ kind: "muted" });
  }
  const message = source.transportError ?? source.hydrateError;
  if (message) {
    alerts.push({ kind: "generic", message, onAction: actions.dismiss });
  }
  return alerts;
}
