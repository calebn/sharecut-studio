import type { CoverProps } from "../system/Cover";
import type { JoinMic } from "../system/joinSheetModel";
import {
  CONNECTION_LOST_PAUSED_COPY,
  type RoomAlertInput,
} from "../system/roomAlertModel";
import { clockText, type RoomPhase } from "../system/roomPhase";
import type { RoomPerson } from "../system/roomViewModel";
import { AVAILABLE_AUDIO } from "./audioConfirmation";
import { participantName } from "./participantName";

export { lostTakeDockLine } from "../system/roomViewModel";

import type { TakeInput } from "../system/takesTrayModel";
import { dbToFraction } from "../ui/metering";
import { NETWORK_COVER_COPY } from "./bootCopy";
import {
  downloadedCover,
  page,
  removedSendCover,
  runningLabel,
  unsentRecordingCover,
} from "./guestDeviceCovers";
import {
  coversLocalTakes,
  type OwnTakeOutcome,
  serverTake,
  shortTakesOf,
} from "./guestTakeOutcome";
import { onTakeRoster } from "./guestTakeRoster";
import { hostRoomPhase } from "./hostRoomPhase";
import type { TakeClipping } from "./keeper/clipRegions";
import type { MicPermissionStatus } from "./micPermission";
import type { BootFailure } from "./recordBootstrap";
import { shortfallSentence } from "./recoveryShortfall";
import {
  captureGapMessage,
  type RoomAlertActions,
  type RoomAlertSource,
  roomAlerts,
} from "./roomAlerts";
import {
  expectedSegments,
  ownTakeSaveLine,
  type SegmentAckRow,
  type SegmentSave,
} from "./saveStatus";
import { consentBounds, takeCoverage, takeLengthMs } from "./takeCoverage";
import type { RecordParticipant, RecordSnapshot } from "./types";
import type { KeeperRecoveryActions } from "./upload/useKeeperRecoveryActions";
import type { LocalKeeper } from "./upload/useLocalKeeper";
import type { RecordUploadProgress } from "./upload/useRecordUpload";
import type { GuestRoom } from "./useGuestRoom";
import type { RemovedSend } from "./useRemovedSend";

const LOST_STATUSES: readonly MicPermissionStatus[] = [
  "lost",
  "unavailable",
  "error",
];

const DEFAULT_HOST_NAME = "Host";

export function guestHostName(snapshot: RecordSnapshot | null): string {
  const host = snapshot?.participants.find(
    (participant) => participant.role === "host" && !participant.removed,
  );
  return host ? participantName(host) : "";
}

export function storageSeenBy(
  snapshot: RecordSnapshot | null,
  me: RecordParticipant | null | undefined,
): string | undefined {
  const host = snapshot?.participants.find(
    (participant) => participant.role === "host" && !participant.removed,
  );
  return me?.storage_blocked === true && host?.connected
    ? participantName(host)
    : undefined;
}

function hasOwnUpload(upload: RecordUploadProgress | null | undefined) {
  return Boolean(
    upload &&
      (upload.fileAck ||
        upload.pending ||
        upload.uploading ||
        upload.recoverable ||
        upload.total > 0 ||
        upload.retrying ||
        upload.error),
  );
}

type SheetHold = {
  state: RecordSnapshot["state"] | undefined;
  consented: boolean | null;
  snapshot: RecordSnapshot | null;
  me: RecordParticipant | null;
  upload: Pick<RecordUploadProgress, "takes">;
  local: LocalKeeper;
};

export function holdsJoinSheet(input: SheetHold): boolean {
  if (
    input.state !== "stopped" ||
    input.consented !== null ||
    !onTakeRoster(input.snapshot, input.me)
  ) {
    return false;
  }
  if (input.local.kind === "unknown") {
    return true;
  }
  return (
    input.local.kind === "read" &&
    input.local.found &&
    !coversLocalTakes(input.upload, input.local)
  );
}

/**
 * The guest's Takes tray: the finished takes in which their own mic clipped or
 * recorded nothing, each with only their own line. A clean take is not listed,
 * and nobody else's clipping is ever read here.
 */
export function guestTakes(
  snapshot: RecordSnapshot | null,
  me: RecordParticipant | null,
  saves: readonly SegmentSave[],
  clippings: Readonly<Record<number, TakeClipping>>,
  local: LocalKeeper,
  remote: readonly SegmentAckRow[],
): TakeInput[] {
  if (!snapshot || me?.consented !== true) {
    return [];
  }
  const colorIndex = Math.max(
    0,
    snapshot.participants.findIndex(
      (person) => person.participant_id === me.participant_id,
    ),
  );
  const takes: TakeInput[] = [];
  for (const take of snapshot.takes ?? []) {
    if (take.discarded) continue;
    const clipping = clippings[take.take_index];
    const open =
      take.take_index === snapshot.take_index && snapshot.state !== "stopped";
    const clipped = clipping !== undefined && clipping.regions.length > 0;
    const server = serverTake(remote, take, me);
    const notRecorded =
      local.kind === "read" &&
      local.settled &&
      !local.takes.has(take.take_index) &&
      server.kind === "none";
    const heldTake =
      local.kind === "read" && local.settled
        ? local.takes.get(take.take_index)
        : undefined;
    const spans =
      heldTake?.spans ?? (server.kind === "held" ? server.spans : null);
    const consent = consentBounds(
      take,
      me.participant_id,
      me.consented_wall_ms,
    );
    const coverage = takeCoverage(
      spans ?? [],
      takeLengthMs(take, snapshot),
      consent.leadMs,
      consent.declined,
    );
    const partial = spans !== null && coverage.kind === "partial";
    if (
      open ||
      !(clipped || notRecorded || partial) ||
      !take.consented_participant_ids.includes(me.participant_id)
    ) {
      continue;
    }
    const end = take.stopped_wall_ms ?? take.session_start_wall_ms;
    const paused = take.pauses.reduce(
      (sum, pause) =>
        sum + Math.max(0, (pause.resume_wall_ms ?? end) - pause.pause_wall_ms),
      0,
    );
    takes.push({
      id: `take-${take.take_index}`,
      number: take.take_index + 1,
      lengthSec: Math.max(
        0,
        (end - take.session_start_wall_ms - paused) / 1000,
      ),
      people: [
        {
          person: { name: participantName(me), colorIndex },
          line: notRecorded
            ? ({ kind: "not-recorded" } as const)
            : coverage.kind === "partial"
              ? ({
                  kind: "partly-saved",
                  keptSec: Math.round(coverage.keptMs / 1000),
                  takeSec: Math.round(coverage.takeMs / 1000),
                } as const)
              : ownTakeSaveLine(
                  saves.filter((save) => save.take === take.take_index),
                  expectedSegments(take, me.participant_id, me),
                  take.excluded_segments?.[me.participant_id],
                ),
          ...(clipped
            ? {
                clipTimes: clipping.regions.map((region) =>
                  clockText(region.startMs / 1000),
                ),
                clipTruncated: clipping.truncated,
              }
            : {}),
        },
      ],
    });
  }
  return takes;
}

export function guestRoomPhase(
  snapshot: RecordSnapshot | null,
  options: {
    elapsedSinceSnapshotMs?: number;
    producer?: boolean;
    upload?: RecordUploadProgress | null;
    outcome: OwnTakeOutcome | null;
    /** False for a guest who is not in the take: nothing of theirs is saving. */
    tookPart?: boolean;
    /** This page's room socket is open. Defaults to true. False on air reads reconnecting. */
    connected?: boolean;
  },
): RoomPhase {
  const phase = hostRoomPhase(snapshot, {
    elapsedSinceSnapshotMs: options.elapsedSinceSnapshotMs,
    dropped: options.connected === false,
  });
  const takeStopped =
    phase.kind === "saving" ||
    phase.kind === "saved" ||
    phase.kind === "incomplete";
  if (takeStopped && options.producer) {
    return { kind: "recording-ended" };
  }
  const { upload, outcome } = options;
  if (snapshot?.state === "stopped" && outcome) {
    switch (outcome.kind) {
      case "saved":
        return { kind: "saved" };
      case "partly-saved":
        return {
          kind: "partly-saved",
          take: outcome.take,
          keptSec: outcome.keptSec,
          takeSec: outcome.takeSec,
          missingSec: outcome.missingSec,
          ...shortTakesOf(outcome),
        };
      case "not-recorded":
        return {
          kind: "not-recorded",
          take: outcome.take,
          ...shortTakesOf(outcome),
        };
      case "needs-finish":
        return {
          kind: "saving",
          savedPeople: 0,
          totalPeople: 1,
          needsFinish: true,
        };
      case "failed":
        return { kind: "saving", savedPeople: 0, totalPeople: 1, failed: true };
      case "saving":
        return {
          kind: "saving",
          savedPeople: 0,
          totalPeople: 1,
          percent: outcome.percent,
        };
      case "finishing":
        return { kind: "saving", savedPeople: 0, totalPeople: 1 };
    }
  }
  const idle =
    snapshot?.state === "stopped" &&
    options.tookPart === false &&
    !hasOwnUpload(upload);
  if (phase.kind === "waiting" || idle) {
    const host = guestHostName(snapshot);
    return host ? { kind: "waiting", host } : { kind: "waiting" };
  }
  if (takeStopped) {
    return upload
      ? { kind: "saving", savedPeople: 0, totalPeople: 1 }
      : { kind: "saved" };
  }
  return phase;
}

export function joinMic(
  mic: {
    status: MicPermissionStatus;
    stream: MediaStream | null;
    devices: readonly MediaDeviceInfo[];
  },
  options: {
    deviceId: string;
    levelDb: number;
    clipped?: boolean;
    inputLocked?: boolean;
    switching?: boolean;
    detail?: string;
    slow?: boolean;
  },
): JoinMic {
  const switching =
    !!options.switching &&
    !mic.stream &&
    (mic.status === "prompting" ||
      mic.status === "idle" ||
      mic.status === "granted") &&
    mic.devices.length > 1;
  if ((mic.status === "granted" && mic.stream) || switching) {
    const device =
      mic.devices.find((entry) => entry.deviceId === options.deviceId) ??
      mic.devices[0];
    const ready: JoinMic = {
      status: "ready",
      input: device?.label || "Microphone",
      level: dbToFraction(options.levelDb),
      clipped: options.clipped,
      switching: switching || undefined,
    };
    if (mic.devices.length > 1) {
      ready.devices = mic.devices.map((entry) => ({
        id: entry.deviceId,
        label: entry.label || "Microphone",
      }));
      ready.inputId = options.deviceId;
      ready.inputLocked = options.inputLocked;
    }
    return ready;
  }
  if (mic.status === "prompting") {
    return options.slow
      ? { status: "prompting", slow: true }
      : { status: "prompting" };
  }
  if (mic.status === "denied") {
    return { status: "denied" };
  }
  if (LOST_STATUSES.includes(mic.status)) {
    const lost: JoinMic = { status: "lost" };
    if (options.detail) lost.detail = options.detail;
    if (mic.devices.length > 0) {
      lost.devices = mic.devices.map((entry) => ({
        id: entry.deviceId,
        label: entry.label || "Microphone",
      }));
      lost.inputId = options.deviceId;
      lost.inputLocked = options.inputLocked;
    }
    return lost;
  }
  return { status: "idle" };
}

export function guestRoomAlerts(
  source: Omit<RoomAlertSource, "hydrateError"> & {
    phase: RoomPhase;
    inTake: boolean;
    uploadRetrying?: boolean;
    notice?: string | null;
  },
  actions: RoomAlertActions = {},
): RoomAlertInput[] {
  const { phase, inTake, uploadRetrying, notice, ...rest } = source;
  const alerts = roomAlerts({ ...rest, hydrateError: null }, actions);
  const connectionLost =
    inTake &&
    phase.kind === "reconnecting" &&
    (!phase.paused || uploadRetrying) &&
    !alerts.some((alert) => alert.kind === "saving-failed");
  if (connectionLost) {
    alerts.push(
      phase.paused
        ? { kind: "connection-lost", message: CONNECTION_LOST_PAUSED_COPY }
        : { kind: "connection-lost" },
    );
  }
  if (notice) {
    alerts.push({ kind: "notice", message: notice });
  }
  return alerts;
}

export function hostGoneMidTake(
  people: readonly RoomPerson[],
  phase: RoomPhase,
  connected: boolean,
): boolean {
  if (!connected || (phase.kind !== "live" && phase.kind !== "paused")) {
    return false;
  }
  return people.some(
    (person) => person.role === "host" && person.presence === "left",
  );
}

type GuestStake = "finishing" | "saved" | "unsent" | "none";

function guestStake(
  phase: RoomPhase,
  device: {
    producer: boolean;
    captureSettled: boolean;
    keeperActions: Pick<KeeperRecoveryActions, "download" | "recover">;
  },
): GuestStake {
  if (device.producer) {
    return "none";
  }
  if (!device.captureSettled) {
    return "finishing";
  }
  if (phase.kind === "saved" || phase.kind === "partly-saved") {
    return "saved";
  }
  return device.keeperActions.download || device.keeperActions.recover
    ? "unsent"
    : "none";
}

type CoverSource = {
  bootError: BootFailure | null;
  error: string | null;
  accessEnded: boolean;
  inviteClosed: boolean;
  left: boolean;
  stake: GuestStake;
  outcome?: OwnTakeOutcome | null;
  keeperActions: KeeperRecoveryActions;
  host?: string;
  localUnreadable?: boolean;
  leaseFresh?: boolean;
  leaseStillFresh?: () => boolean;
  onRetry?: () => void;
  removedSend?: RemovedSend;
  recordingSaved?: boolean;
  incompleteTakes?: readonly number[];
};

function guardedJoinAgain(
  join: () => void,
  stillFresh: (() => boolean) | undefined,
): () => void {
  return () => {
    if (stillFresh?.() ?? true) {
      join();
    }
  };
}

type BootCover = Pick<CoverProps, "glyph" | "title" | "children"> & {
  retry: boolean;
};

const BOOT_COVERS: Record<BootFailure, BootCover> = {
  "not-found": {
    glyph: "octagon-alert",
    title: "This link doesn't open a room",
    children: "Ask the person who invited you for a new link.",
    retry: false,
  },
  network: { ...NETWORK_COVER_COPY, retry: true },
  server: {
    glyph: "triangle-alert",
    title: "The room didn't answer",
    children:
      "Try again in a minute. If it keeps happening, let the person who invited you know.",
    retry: true,
  },
};

export function guestCovers(source: CoverSource): CoverProps | null {
  const named = source.host?.trim();
  const host = named && named !== DEFAULT_HOST_NAME ? named : "the host";
  if (source.bootError) {
    const { retry, ...copy } = BOOT_COVERS[source.bootError];
    return {
      ...page,
      ...copy,
      primary:
        retry && source.onRetry
          ? { label: "Try again", onClick: source.onRetry }
          : undefined,
    };
  }
  if (
    source.accessEnded &&
    source.stake !== "finishing" &&
    source.removedSend &&
    source.removedSend.phase.kind !== "none"
  ) {
    return removedSendCover(
      source,
      source.removedSend,
      host,
      source.recordingSaved,
    );
  }
  if (
    source.accessEnded &&
    source.stake !== "finishing" &&
    source.keeperActions.downloaded
  ) {
    return downloadedCover(source.keeperActions, host);
  }
  if (source.accessEnded) {
    const { download, recover } = source.keeperActions;
    if (source.inviteClosed) {
      const hasLocal = source.stake === "unsent";
      return {
        ...page,
        glyph: "door-open",
        title: "Invite link closed",
        children:
          hasLocal && source.keeperActions.limited
            ? `${capitalized(host)} closed this invite link. Ask for a new link.`
            : hasLocal
              ? source.localUnreadable
                ? `${capitalized(host)} closed this invite link. We couldn't check this device. Try saving it again, or save a copy, or ask for a new link.`
                : `${capitalized(host)} closed this invite link. Your recording is safe on this device. Save it and send it to ${host}, or ask for a new link.`
              : `${capitalized(host)} closed this invite link. Ask for a new link.`,
        primary:
          hasLocal && download
            ? {
                label: source.keeperActions.limited
                  ? AVAILABLE_AUDIO
                  : "Save my recording",
                onClick: download,
                busy: source.keeperActions.busy,
                busyLabel: runningLabel(source.keeperActions, "download"),
              }
            : undefined,
        secondary:
          hasLocal && recover
            ? {
                label: "Try saving again",
                onClick: recover,
                busy: source.keeperActions.busy,
                busyLabel: runningLabel(source.keeperActions, "recover"),
              }
            : undefined,
      };
    }
    if (source.stake === "unsent") {
      return unsentRecordingCover(source, host, undefined);
    }
    return {
      ...page,
      glyph: "door-open",
      title: "This session has ended",
      children:
        source.stake === "finishing"
          ? "Finishing your full-quality recording… Keep this page open."
          : (lostTakeNote(source.outcome, host, source.incompleteTakes) ??
            (source.outcome?.kind === "saving"
              ? `Checking what reached ${host}'s project…`
              : "Thanks for recording.")),
    };
  }
  if (source.left) {
    if (source.stake === "unsent") {
      return unsentRecordingCover(
        source,
        host,
        source.leaseFresh && source.onRetry
          ? guardedJoinAgain(source.onRetry, source.leaseStillFresh)
          : undefined,
      );
    }
    const finishing = source.stake === "finishing";
    return {
      ...page,
      glyph: "door-open",
      title: "You left the room",
      children: finishing
        ? "Finishing your full-quality recording… Keep this page open."
        : (lostTakeNote(source.outcome, host, source.incompleteTakes) ??
          (source.stake === "saved"
            ? `Your recording is saved to ${host}'s project. You can close this page.`
            : "You can close this page.")),
      primary:
        source.onRetry && !finishing
          ? { label: "Join again", onClick: source.onRetry }
          : undefined,
    };
  }
  if (source.error === "room_full") {
    return {
      ...page,
      glyph: "user",
      title: "The room is full",
      children: `Ask ${host} to make space or send you a new link.`,
      primary: source.onRetry
        ? { label: "Try again", onClick: source.onRetry }
        : undefined,
    };
  }
  return null;
}

function lostTakeNote(
  outcome: OwnTakeOutcome | null | undefined,
  host: string,
  incompleteTakes?: readonly number[],
): string | undefined {
  if (outcome?.kind === "saved" && incompleteTakes?.length) {
    return `${captureGapMessage(incompleteTakes)} Let ${host} know.`;
  }
  const reported =
    outcome?.kind === "partly-saved" || outcome?.kind === "not-recorded"
      ? (outcome.shortfalls ?? [outcome])
      : [];
  const additional = incompleteTakes?.filter(
    (index) => !reported.some((row) => row.take === index + 1),
  );
  const extra = additional?.length ? ` ${captureGapMessage(additional)}` : "";
  if (
    (outcome?.kind === "partly-saved" || outcome?.kind === "not-recorded") &&
    outcome.shortfalls &&
    outcome.shortfalls.length > 1
  ) {
    const each = outcome.shortfalls.map(shortfallSentence).join(" ");
    return `Some of your recording is missing from ${host}'s project. ${each}${extra} Let ${host} know.`;
  }
  if (outcome?.kind === "partly-saved") {
    return `Part of take ${outcome.take} is missing from ${host}'s project (${clockText(outcome.keptSec)} of ${clockText(outcome.takeSec)} is saved).${extra} Let ${host} know.`;
  }
  if (outcome?.kind === "failed") {
    return `Your recording didn't all reach ${host}'s project. Let ${host} know.`;
  }
  if (outcome?.kind === "not-recorded") {
    return `Take ${outcome.take} wasn't recorded on this device, so nothing from it reached ${host}'s project.${extra} Let ${host} know.`;
  }
  return undefined;
}

function capitalized(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

type CoverRoom = Pick<
  GuestRoom,
  | "bootError"
  | "error"
  | "accessEnded"
  | "inviteClosed"
  | "left"
  | "leaseFresh"
  | "producer"
  | "captureSettled"
  | "keeperActions"
  | "localRecording"
  | "local"
  | "localUnreadable"
  | "recordedHere"
  | "snapshot"
> & {
  removedSend?: RemovedSend;
  upload: Pick<RecordUploadProgress, "takes">;
  keeperIdentity?: { takeIndex: number } | null;
  leaseStillFresh?: () => boolean;
};

/** The page-sized Cover this room needs instead of the room, or null. */
export function guestCoverProps(
  room: CoverRoom,
  options: {
    onRetry: () => void;
    phase: RoomPhase;
    outcome: OwnTakeOutcome | null;
    /** Everything this page knows this guest recorded is in the project. */
    recordingSaved?: boolean;
    incompleteTakes?: readonly number[];
  },
): CoverProps | null {
  // Before the first take, or once the server has acknowledged every segment
  // the device holds, there is nothing here to save: whatever the device still
  // holds (a copy kept for the reclaim grace after a download) is a duplicate.
  const hasLocalCopy =
    (room.snapshot?.take_index ?? room.keeperIdentity?.takeIndex ?? -1) >= 0 &&
    options.outcome?.kind !== "saved" &&
    options.outcome?.kind !== "partly-saved" &&
    !(
      room.local.kind === "read" &&
      room.local.takes.size > 0 &&
      coversLocalTakes(room.upload, room.local)
    ) &&
    (room.localRecording || (room.local.kind !== "read" && room.recordedHere));
  const sendHoldsDeviceFile =
    (room.removedSend?.phase.kind === "closed" &&
      room.removedSend.phase.audio) ||
    room.removedSend?.phase.kind === "sending" ||
    room.removedSend?.phase.kind === "unsent";
  const keeperActions =
    hasLocalCopy || sendHoldsDeviceFile
      ? room.keeperActions
      : {
          ...room.keeperActions,
          download: undefined,
          recover: undefined,
          downloaded: false,
        };
  return guestCovers({
    bootError: room.bootError,
    error: room.error,
    accessEnded: room.accessEnded,
    inviteClosed: room.inviteClosed,
    left: room.left,
    stake: guestStake(options.phase, {
      producer: room.producer,
      captureSettled: room.captureSettled,
      keeperActions,
    }),
    outcome: options.outcome,
    keeperActions,
    host: guestHostName(room.snapshot),
    localUnreadable: room.localUnreadable,
    leaseFresh: room.leaseFresh,
    leaseStillFresh: room.leaseStillFresh,
    onRetry: options.onRetry,
    removedSend: room.removedSend,
    recordingSaved: options.recordingSaved,
    incompleteTakes: options.incompleteTakes,
  });
}

export function bootRecoveryNotice(
  failure: BootFailure,
  hasUnsentFiles: boolean,
  unreadable: boolean,
  removal: { refused: boolean } | null = null,
): { readonly heading: string; readonly detail: string } | null {
  if (failure !== "not-found") return null;
  if (removal) {
    // The host refuses a removed guest a recovery link.
    if (hasUnsentFiles) {
      return {
        heading: "Your recording is in this browser",
        detail: removal.refused
          ? "You can save it to your device."
          : "If the host doesn't have it, save it and send it to them.",
      };
    }
    return unreadable
      ? {
          heading: "Check browser storage",
          detail: "Browser storage couldn't be read on this device.",
        }
      : null;
  }
  if (hasUnsentFiles) {
    // A browser that never heard of a removal lands here too, and the host
    // can't make a removed guest a recovery link, so the copy comes first.
    return {
      heading: "Recordings to send",
      detail:
        "Your recording is still on this device. Save a local copy now and send it to the host, or ask the host for a fresh recovery link and open it in this same browser and device.",
    };
  }
  if (!unreadable) return null;
  return {
    heading: "Check browser storage",
    detail:
      "Browser storage couldn't be read in this browser or profile. If you recorded in this room, ask the host for a fresh recovery link and open it in the browser and device you recorded on.",
  };
}
