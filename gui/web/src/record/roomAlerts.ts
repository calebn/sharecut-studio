import {
  LIVE_KEYS_TEMPORARY_COPY,
  LIVE_NO_LINK_KEYS_COPY,
  LIVE_NO_LINK_KEYS_LISTENER_COPY,
  LIVE_UNSUPPORTED_COPY,
  LIVE_UNSUPPORTED_HOST_COPY,
  LIVE_UNSUPPORTED_LISTENER_COPY,
  type RoomAlertInput,
  staleLinkCopy,
} from "../system/roomAlertModel";
import {
  type CaptureHealth,
  captureAttention,
  type RecordRoomState,
  storageRetryCanHelp,
} from "./types";

export type RoomAlertSource = {
  state: RecordRoomState | undefined;
  captureHealth: CaptureHealth;
  keeperError: string | null;
  micLost: boolean;
  sinkError: string | null;
  uploadError: string | null;
  recoverable: boolean;
  monitorError: string | null;
  transportError: string | null;
  hydrateError: string | null;
  clipping: boolean;
  mutedSpeech: boolean;
  micCheckFailed?: boolean;
  /** The host only: names of guests whose link is out of date, so they can't hear the room. */
  staleLinks?: readonly string[];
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
  const micLostShown = onAir && source.micLost;
  const { noAudio } = captureAttention(
    state,
    source.keeperError ? "failed" : source.captureHealth,
    micLostShown,
  );
  const alerts: RoomAlertInput[] = [];
  if (micLostShown) {
    alerts.push({ kind: "mic-lost", onAction: actions.retryMic });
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
  if (source.recoverable && actions.recover) {
    alerts.push({ kind: "recovery", onAction: actions.recover });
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
      kind: "live-locked",
      subject: "stale-links",
      message: staleLinkCopy(source.staleLinks),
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
