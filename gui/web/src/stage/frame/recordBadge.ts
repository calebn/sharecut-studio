import {
  type CaptureHealth,
  cantHearIdGroups,
  clippingGate,
  type HostRoom,
  hostRoomPhase,
  recordingClockMs,
  roomAlerts,
} from "../../record";
import type { CantHearReason } from "../../system/roomAlertModel";
import type { RecordBadge } from "../../system/StageBadgeViews";

type RecordBadgeRoom = Pick<
  HostRoom,
  | "snapshot"
  | "state"
  | "capture"
  | "host"
  | "sinkError"
  | "upload"
  | "transportError"
  | "hydrateError"
  | "takeClipping"
  | "hostSegments"
  | "micLive"
>;

type RecordBadgeSource = {
  captureHealth: CaptureHealth;
  /** `performance.now()` when the snapshot arrived; the live clock counts on from it. */
  receivedAtMs: number | null;
  /** The record socket closed after being open; a local clock is no longer the room's. */
  dropped: boolean;
  /** The host mic has heard 10 s of speech while muted (`useMutedSpeech`). */
  mutedSpeech: boolean;
  /** The host's camera is on (#6042). */
  cameraOn: boolean;
  /** The open take has lost the host's video (`useHostVideoTrouble`). */
  videoTrouble: boolean;
  /** Alerts are the Record stage's own to show; away from it they earn a dot. */
  away: boolean;
  /** Guests whose link is out of date, so they can't hear the room (#6557). */
  staleLinks?: readonly string[];
  /** People whose page says it can't hear the room, and why, by id (#6557). */
  cantHear?: Readonly<Record<string, CantHearReason>>;
};

const IDLE: RecordBadge = { kind: "idle" };

const NO_ACTION = () => {};

function waitingCount(room: RecordBadgeRoom): number {
  if (room.state !== "lobby") {
    return 0;
  }
  return (
    room.snapshot?.participants.filter(
      (person) =>
        person.role !== "host" &&
        person.role !== "producer" &&
        !person.removed &&
        person.connected &&
        person.consented !== false,
    ).length ?? 0
  );
}

/**
 * What the Record item says without being opened. A take outranks saving,
 * saving outranks people waiting; any active alert adds a dot to those, and
 * stands alone when nothing else is going on. When none of that applies and
 * the host mic is live in an open room, the badge away from Record says
 * "Mic on": the mic follows the room, not the stage (#2478). So does the
 * camera, and away from Record the badge says so beside anything else.
 */
export function recordBadge(
  room: RecordBadgeRoom,
  source: RecordBadgeSource,
): RecordBadge {
  const badge = roomBadge(room, source);
  return source.away && source.cameraOn ? { ...badge, camera: true } : badge;
}

function roomBadge(
  room: RecordBadgeRoom,
  source: RecordBadgeSource,
): RecordBadge {
  const { snapshot, state } = room;
  if (!snapshot) {
    return IDLE;
  }
  const alert =
    source.away &&
    (source.videoTrouble ||
      roomAlerts(
        {
          state,
          captureHealth: source.captureHealth,
          keeperError: room.capture.keeperError ?? null,
          micLost: room.capture.micLost ?? false,
          sinkError: room.sinkError,
          uploadError: room.upload.error,
          recoverable: room.upload.recoverable && state === "stopped",
          monitorError: room.capture.monitorError ?? null,
          transportError: room.transportError,
          hydrateError: room.hydrateError,
          clipping: clippingGate(room.takeClipping?.regions ?? []),
          mutedSpeech: source.mutedSpeech,
          micCheckFailed: room.capture.micCheckFailed,
          // Only whether there are any counts here, so ids stand in for names.
          staleLinks: source.staleLinks,
          cantHear: source.cantHear && cantHearIdGroups(source.cantHear),
        },
        { recover: NO_ACTION },
        // A live-locked row only informs (why the host can't hear the room, or that
        // its keys won't last a reload); it asks nothing of the host. A guest whose
        // link is out of date, or whose page can't hear the room, does, so those dot.
      ).some((row) => row.kind !== "live-locked"));
  if (source.dropped && (state === "recording" || state === "paused")) {
    return { kind: "reconnecting", alert };
  }
  if (state === "recording") {
    return {
      kind: "live",
      clockMs: recordingClockMs(snapshot),
      receivedAtMs: source.receivedAtMs,
      alert,
    };
  }
  if (state === "paused") {
    return { kind: "paused", alert };
  }
  const phase = hostRoomPhase(snapshot, { segments: room.hostSegments });
  if (phase.kind === "saving") {
    return {
      kind: "saving",
      progress: phase.totalPeople ? phase.savedPeople / phase.totalPeople : 0,
      alert,
    };
  }
  if (alert || phase.kind === "incomplete") {
    return { kind: "alert" };
  }
  const count = waitingCount(room);
  if (count > 0) {
    return { kind: "waiting", count };
  }
  return source.away && room.micLive ? { kind: "mic" } : IDLE;
}
