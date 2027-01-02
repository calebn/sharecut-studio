import type { CoverProps } from "../system/Cover";
import type { JoinBlocker } from "../system/joinSheetModel";
import type { RoomAlertInput } from "../system/roomAlertModel";
import { type RoomPhase, withCaptureGaps } from "../system/roomPhase";
import { lookingInCount, type RoomPerson } from "../system/roomViewModel";
import { dbToFraction } from "../ui/metering";
import { clippingGate } from "./alertGates";
import { AVAILABLE_AUDIO } from "./audioConfirmation";
import type { GuestCoverRecoveryNotice } from "./GuestCovers";
import {
  guestCoverProps,
  guestHostName,
  guestRoomAlerts,
  guestRoomPhase,
  holdsJoinSheet,
  lostTakeDockLine,
  storageSeenBy,
} from "./guestRoomModel";
import { guestTabTitle } from "./guestTabTitle";
import { coversLocalTakes, type OwnTakeOutcome } from "./guestTakeOutcome";
import { tookPart } from "./guestTakeRoster";
import {
  COMMENTS_CLOSED_REASON,
  COMMENTS_NOT_IN_ROOM_REASON,
  liveTakeOpen,
} from "./liveCommentQueue";
import {
  copyForMicStatus,
  MIC_SAVED_DEVICE_MISSING_COPY,
} from "./micPermission";
import { roomPeople } from "./roomPeople";
import { roomToneCapturingAlert } from "./roomTone";
import {
  type CaptureHealth,
  guestStorageBlocker,
  type RecordParticipant,
  type RecordSnapshot,
  resolveCaptureHealth,
} from "./types";
import type { GuestRoom, KeeperIdentity } from "./useGuestRoom";
import { ownTileSaving } from "./useGuestVideoSend";
import { recordSyncErrorCopy } from "./useRecordSync";
import type { RemovedSendPhase } from "./useRemovedSend";
import {
  type VideoSendSummary,
  videoAllowsClose,
  videoCover,
  videoDockLine,
  videoRoomPhase,
  videoSettledLine,
} from "./videoSendStatus";

const SPEAKING_FRACTION = 0.2;

export function buildMicLostDetail(
  mic: Pick<GuestRoom["mic"], "status" | "error">,
): string | undefined {
  return mic.status === "lost" ||
    mic.status === "unavailable" ||
    mic.status === "error"
    ? (mic.error ?? copyForMicStatus(mic.status) ?? undefined)
    : undefined;
}

export function buildMicNotes(
  room: Pick<GuestRoom, "staleMic" | "mic">,
): string[] {
  return [
    room.staleMic ? MIC_SAVED_DEVICE_MISSING_COPY : null,
    room.mic.settingsWarning,
    room.mic.status === "denied" ? copyForMicStatus("denied") : null,
  ].filter((note): note is string => !!note);
}

export function buildSheetOpenState(
  room: Pick<
    GuestRoom,
    | "producer"
    | "producerDismissed"
    | "consented"
    | "snapshot"
    | "me"
    | "upload"
    | "local"
  >,
  options: {
    rejoinOpen: boolean;
    carried: KeeperIdentity | null;
  },
): boolean {
  const {
    snapshot,
    producer,
    producerDismissed,
    consented,
    me,
    upload,
    local,
  } = room;
  const state = snapshot?.state;
  const producerOutside = producer && !me;
  const recovering =
    state === "stopped" &&
    (upload.pending ||
      upload.total > 0 ||
      upload.retrying ||
      !!upload.error ||
      upload.recoverable);
  const sheetHeld = holdsJoinSheet({
    state,
    consented,
    snapshot,
    me,
    upload,
    local,
  });
  const awaitingRejoin = options.carried !== null && snapshot === null;
  const guestSheet =
    !producer &&
    ((consented === null && !recovering && !sheetHeld && !awaitingRejoin) ||
      (options.rejoinOpen && consented !== true));
  const producerSheet = producerOutside && !producerDismissed;
  return guestSheet || producerSheet;
}

export function buildGuestRoomVideoState({
  phase,
  videoSummary,
  host,
}: {
  phase: RoomPhase;
  videoSummary: VideoSendSummary;
  host: string;
}) {
  const roomPhase = videoRoomPhase(phase, videoSummary);
  const videoLine =
    roomPhase === phase ? undefined : videoDockLine(videoSummary, host);
  const spokenVideoLine =
    videoSummary.phase === "held" || videoSummary.phase === "stopped"
      ? videoLine
      : undefined;
  const spokenSettledLine =
    roomPhase === phase ? undefined : videoSettledLine(videoSummary, host);
  const dockSpoken =
    videoLine !== undefined &&
    (videoLine === spokenVideoLine || videoLine === spokenSettledLine);
  return {
    roomPhase,
    videoLine,
    spokenVideoLine,
    spokenSettledLine,
    dockSpoken,
  };
}

export function buildGuestRoomAlerts(
  room: GuestRoom,
  options: {
    captureHealth: CaptureHealth;
    micNeedsAttention: boolean;
    sheetOpen: boolean;
    recorded: boolean;
    savedUnreadable: boolean;
    recoverable: boolean;
    saved: boolean;
    mutedSpeech: boolean;
    phase: RoomPhase;
    inTake: boolean;
    lateRoomTone: RoomAlertInput | null;
  },
): RoomAlertInput[] {
  const state = room.snapshot?.state;
  const producerOutside = room.producer && !room.me;
  const alerts = guestRoomAlerts(
    {
      state,
      captureHealth: options.captureHealth,
      keeperError: room.keeper.error,
      incompleteTakes: room.keeper.incompleteTakes,
      micLost: options.micNeedsAttention,
      sinkError:
        options.sheetOpen || !options.recorded || options.savedUnreadable
          ? null
          : room.sinkError,
      uploadError:
        room.producer || options.recoverable || options.saved
          ? null
          : room.upload.error,
      recoverable: options.recoverable,
      monitorError: room.monitor.error,
      transportError: producerOutside ? null : recordSyncErrorCopy(room.error),
      clipping:
        !room.producer && clippingGate(room.takeClipping?.regions ?? []),
      mutedSpeech: options.mutedSpeech,
      phase: options.phase,
      inTake: options.inTake,
      uploadRetrying: room.upload.retrying,
      micCheckFailed: room.keeper.micCheckFailed,
      notice: room.keeperActions.notice,
    },
    {
      retryMic: room.mic.retry,
      checkMic: room.keeper.checkMic,
      retryStorage: room.retryStorage,
      retryKeeper: state === "recording" ? room.keeper.retry : undefined,
      retryMonitor: room.monitor.retry,
      resumeUpload: room.resumeUpload,
      recover: room.keeperActions.recover,
      dismiss: room.clearError,
    },
  ).map((alert) =>
    alert.kind === "saving-failed" && room.keeperActions.download
      ? {
          ...alert,
          onSecondaryAction: room.keeperActions.download,
          ...(room.keeperActions.limited
            ? { secondaryLabel: AVAILABLE_AUDIO }
            : {}),
        }
      : alert,
  );
  if (options.lateRoomTone) {
    alerts.push(options.lateRoomTone);
  }
  const capturingTone = roomToneCapturingAlert({
    status: room.roomTone.status,
    clock: room.roomTone.clock,
    endEarly: room.roomTone.endEarly,
    cancel: room.roomTone.cancel,
  });
  if (capturingTone) alerts.push(capturingTone);
  if (room.keeperActions.error) {
    alerts.push({ kind: "generic", message: room.keeperActions.error });
  }
  return alerts;
}

export function buildGuestRoomPeople(
  room: Pick<
    GuestRoom,
    | "snapshot"
    | "me"
    | "producer"
    | "socketMode"
    | "connected"
    | "counted"
    | "monitor"
  >,
  options: {
    levelDb: number;
    clipped: number;
    outcome: OwnTakeOutcome | null;
    phase: RoomPhase;
    roomPhase: RoomPhase;
    videoPercent: number;
  },
): {
  people: RoomPerson[];
  lookingIn: number;
  seenByRoom: boolean;
} {
  const { snapshot, me, producer, socketMode, connected, counted, monitor } =
    room;
  const meId = me?.participant_id;
  const producerOutside = producer && !me;
  const watchers = lookingInCount(snapshot?.watchers);
  const ownLook = producerOutside && watchers > 0 ? 1 : 0;
  const lookingIn = watchers - ownLook;
  const seenByRoom =
    producer && socketMode === "watch" && connected && counted && ownLook > 0;
  const level = dbToFraction(options.levelDb, -60);
  const people = roomPeople(snapshot, {
    youId: meId ?? null,
    youLevel: level,
    youSpeaking: level > SPEAKING_FRACTION && !me?.muted,
    dropped: !connected,
    clipped: options.clipped,
    peerLevels: monitor.levels,
    seesHeadphones: producer,
    saving:
      meId && snapshot?.state === "stopped" && !producer
        ? {
            [meId]: ownTileSaving(
              options.outcome,
              options.phase,
              options.roomPhase,
              options.videoPercent,
            ),
          }
        : undefined,
  });
  return { people, lookingIn, seenByRoom };
}

export function buildLeaveAsk(
  room: Pick<
    GuestRoom,
    "producer" | "consented" | "localRecording" | "upload" | "local"
  >,
  options: {
    onAir: boolean;
    saved: boolean;
    videoAsks: boolean;
  },
): "audio" | "video" | null {
  const unsentLocalOnLeave =
    !room.producer &&
    !options.onAir &&
    room.consented !== false &&
    !options.saved &&
    (room.localRecording ||
      room.upload.recoverable ||
      (room.local.kind === "read" &&
        !coversLocalTakes(room.upload, room.local)));
  return unsentLocalOnLeave ? "audio" : options.videoAsks ? "video" : null;
}

export function buildEndedRecoveryNotice(
  room: Pick<
    GuestRoom,
    | "accessEnded"
    | "removed"
    | "producer"
    | "keeperActions"
    | "localRecording"
    | "upload"
    | "localUnreadable"
  >,
  saved: boolean,
): GuestCoverRecoveryNotice | null {
  if (
    !room.accessEnded ||
    room.removed ||
    room.producer ||
    saved ||
    room.keeperActions.downloaded ||
    room.keeperActions.limited ||
    !(room.localRecording || room.upload.recoverable || room.localUnreadable)
  ) {
    return null;
  }
  return {
    heading: "Recordings to send",
    detail: room.localUnreadable
      ? "Browser storage couldn't be read on this device. Ask the host for a fresh recovery link and open it in the browser and device you recorded on."
      : "Ask the host for a fresh recovery link and open it in this same browser and device to finish sending, or save a local copy now.",
  };
}

export function buildGuestRoomCoverState(
  room: GuestRoom,
  options: {
    onRetry: () => void;
    phase: RoomPhase;
    outcome: OwnTakeOutcome | null;
    videoSummary: VideoSendSummary;
    host: string;
    removedPhase: RemovedSendPhase;
    removedVideoLeft: boolean;
  },
): {
  cover: CoverProps | null;
  showCoverVideoCopies: boolean;
} {
  const { incompleteTakes } = room.keeper;
  const recordingSaved =
    incompleteTakes === undefined &&
    options.outcome?.kind === "saved" &&
    !room.snapshot?.takes?.some((take) => take.discarded) &&
    room.captureSettled &&
    room.local.kind === "read" &&
    coversLocalTakes(room.upload, room.local) &&
    videoAllowsClose(options.videoSummary);
  const baseCover = guestCoverProps(room, {
    onRetry: options.onRetry,
    phase: options.phase,
    outcome: options.outcome,
    recordingSaved,
    incompleteTakes,
  });
  const audioSaved =
    incompleteTakes === undefined &&
    options.outcome?.kind === "saved" &&
    room.captureSettled &&
    !room.inviteClosed;
  const cover =
    baseCover &&
    (room.left || room.accessEnded) &&
    options.removedPhase.kind === "none"
      ? videoCover(baseCover, options.videoSummary, options.host, audioSaved)
      : baseCover;
  const showCoverVideoCopies =
    (room.left || room.accessEnded) &&
    (options.removedPhase.kind === "none"
      ? !videoAllowsClose(options.videoSummary)
      : options.removedVideoLeft);
  return { cover, showCoverVideoCopies };
}

export function buildStorageBlocker(
  room: Pick<
    GuestRoom,
    "snapshot" | "me" | "storageRequired" | "sinkError" | "sink"
  >,
): JoinBlocker | undefined {
  if (!room.storageRequired) {
    return undefined;
  }
  return guestStorageBlocker(
    room.sinkError,
    room.sink !== null,
    storageSeenBy(room.snapshot, room.me),
  );
}

export function buildNotesDisabledReason(
  me: RecordParticipant | null,
  state: RecordSnapshot["state"] | undefined,
): string | undefined {
  if (!me) {
    return COMMENTS_NOT_IN_ROOM_REASON;
  }
  return liveTakeOpen(state) ? undefined : COMMENTS_CLOSED_REASON;
}

export type GuestRoomSessionView = {
  host: string;
  phase: RoomPhase;
  roomPhase: RoomPhase;
  videoLine: string | undefined;
  spokenVideoLine: string | undefined;
  spokenSettledLine: string | undefined;
  dockSpoken: boolean;
  lostTake: string | null;
  alerts: RoomAlertInput[];
  people: RoomPerson[];
  lookingIn: number;
  seenByRoom: boolean;
  leaveAsk: "audio" | "video" | null;
  endedRecoveryNotice: GuestCoverRecoveryNotice | null;
  cover: CoverProps | null;
  showCoverVideoCopies: boolean;
  tabTitle: string;
  storageBlocker: JoinBlocker | undefined;
  micNotes: string[];
};

export function buildGuestRoomSessionView(
  room: GuestRoom,
  inputs: {
    sheetOpen: boolean;
    onAir: boolean;
    recorded: boolean;
    elapsed: number;
    levelDb: number;
    mutedSpeech: boolean;
    lateRoomTone: RoomAlertInput | null;
    outcome: OwnTakeOutcome | null;
    videoSummary: VideoSendSummary;
    videoAsks: boolean;
    removedPhase: RemovedSendPhase;
    removedVideoLeft: boolean;
    onRetry: () => void;
  },
): GuestRoomSessionView {
  const { snapshot, me, producer, mic, keeper, upload, takeClipping } = room;
  const state = snapshot?.state;
  const host = guestHostName(snapshot);
  const micNeedsAttention =
    inputs.recorded && inputs.onAir && (mic.lost || mic.stream === null);
  const captureHealth = resolveCaptureHealth(
    !!keeper.error,
    micNeedsAttention ? (mic.pending ? "pending" : "failed") : null,
    keeper.noAudio,
  );
  const clipped = takeClipping?.regions.length ?? 0;
  // A partial take's upload error only explains Finish saving; one action is enough.
  const recoverable = !producer && upload.recoverable && state === "stopped";
  const inTake = !producer && tookPart(snapshot, me);
  const saved =
    inputs.outcome?.kind === "saved" || inputs.outcome?.kind === "partly-saved";
  const savedUnreadable = saved && room.local.kind === "unreadable";
  const phase = guestRoomPhase(snapshot, {
    elapsedSinceSnapshotMs: inputs.elapsed,
    producer,
    upload: producer ? null : upload,
    outcome: inputs.outcome,
    tookPart: producer ? undefined : inTake,
    connected: room.connected && !upload.retrying,
  });
  const videoState = buildGuestRoomVideoState({
    phase,
    videoSummary: inputs.videoSummary,
    host,
  });
  const roomPhase = withCaptureGaps(
    videoState.roomPhase,
    keeper.incompleteTakes,
  );
  const lostTake = producer ? null : lostTakeDockLine(roomPhase, host);
  const alerts = buildGuestRoomAlerts(room, {
    captureHealth,
    micNeedsAttention,
    sheetOpen: inputs.sheetOpen,
    recorded: inputs.recorded,
    savedUnreadable,
    recoverable,
    saved,
    mutedSpeech: inputs.mutedSpeech,
    phase,
    inTake,
    lateRoomTone: inputs.lateRoomTone,
  });
  const { people, lookingIn, seenByRoom } = buildGuestRoomPeople(room, {
    levelDb: inputs.levelDb,
    clipped,
    outcome: inputs.outcome,
    phase,
    roomPhase,
    videoPercent: inputs.videoSummary.percent,
  });
  const leaveAsk = buildLeaveAsk(room, {
    onAir: inputs.onAir,
    saved,
    videoAsks: inputs.videoAsks,
  });
  const endedRecoveryNotice = buildEndedRecoveryNotice(room, saved);
  const { cover, showCoverVideoCopies } = buildGuestRoomCoverState(room, {
    onRetry: inputs.onRetry,
    phase,
    outcome: inputs.outcome,
    videoSummary: inputs.videoSummary,
    host,
    removedPhase: inputs.removedPhase,
    removedVideoLeft: inputs.removedVideoLeft,
  });
  const tabTitle = guestTabTitle({
    cover,
    bootstrapped: room.bootstrap !== null,
    seat: producer ? "producer" : "guest",
    stance: inputs.sheetOpen
      ? "joining"
      : room.consented === false || (producer && room.producerDismissed)
        ? "declined"
        : "in",
    phase: roomPhase,
    episode: room.episodeName,
  });
  return {
    host,
    phase,
    ...videoState,
    roomPhase,
    lostTake,
    alerts,
    people,
    lookingIn,
    seenByRoom,
    leaveAsk,
    endedRecoveryNotice,
    cover,
    showCoverVideoCopies,
    tabTitle,
    storageBlocker: buildStorageBlocker(room),
    micNotes: buildMicNotes(room),
  };
}
