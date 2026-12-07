import type { CoverProps } from "../system/Cover";
import type { JoinMic } from "../system/joinSheetModel";
import type { RoomAlertInput } from "../system/roomAlertModel";
import { clockText, type RoomPhase } from "../system/roomPhase";
import type { RoomSaving } from "../system/roomTileModel";
import type { RoomPerson, RoomRole } from "../system/roomViewModel";
import type { TakeInput } from "../system/takesTrayModel";
import { dbToFraction } from "../ui/metering";
import { NETWORK_COVER_COPY } from "./bootCopy";
import { hostRoomPhase } from "./hostRoomPhase";
import type { TakeClipping } from "./keeper/clipRegions";
import type { MicPermissionStatus } from "./micPermission";
import type { BootFailure } from "./recordBootstrap";
import {
  type RoomAlertActions,
  type RoomAlertSource,
  roomAlerts,
} from "./roomAlerts";
import {
  ownTakeSaveLine,
  type SegmentAckRow,
  type SegmentSave,
  segmentCoverage,
} from "./saveStatus";
import {
  consentLeadMs,
  type Span,
  spansFromRows,
  takeCoverage,
  takeLengthMs,
} from "./takeCoverage";
import type { RecordParticipant, RecordSnapshot, TakeState } from "./types";
import type { KeeperRecoveryActions } from "./upload/useKeeperRecoveryActions";
import type { LocalKeeper } from "./upload/useLocalKeeper";
import type { RecordUploadProgress } from "./upload/useRecordUpload";
import type { GuestRoom } from "./useGuestRoom";

const LOST_STATUSES: readonly MicPermissionStatus[] = [
  "lost",
  "unavailable",
  "error",
];

export function guestHostName(snapshot: RecordSnapshot | null): string {
  return (
    snapshot?.participants.find(
      (participant) => participant.role === "host" && !participant.removed,
    )?.display_name ?? ""
  );
}

function hasOwnUpload(upload: RecordUploadProgress | null | undefined) {
  return Boolean(
    upload &&
      (upload.fileAck ||
        upload.pending ||
        upload.uploading ||
        upload.recoverable ||
        upload.total > 0 ||
        upload.error),
  );
}

/** Whether this guest is on the current take's roster, as far as it is known. */
export function tookPart(
  snapshot: RecordSnapshot | null,
  me: RecordParticipant | null,
): boolean {
  if (!snapshot || me?.consented !== true) {
    return false;
  }
  const roster =
    snapshot.takes?.find((take) => take.take_index === snapshot.take_index)
      ?.consented_participant_ids ?? [];
  return roster.length === 0 || roster.includes(me.participant_id);
}

/** Whether the server's roster puts this guest in any take so far, so it survives a reload. */
export function onTakeRoster(
  snapshot: RecordSnapshot | null,
  me: RecordParticipant | null,
): boolean {
  if (!snapshot || !me) {
    return false;
  }
  return (snapshot.takes ?? []).some(
    (take) =>
      take.take_index <= snapshot.take_index &&
      take.consented_participant_ids.includes(me.participant_id),
  );
}

export function tookAnyTake(
  snapshot: RecordSnapshot | null,
  me: RecordParticipant | null,
): boolean {
  return me?.consented === true && onTakeRoster(snapshot, me);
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

function takeCovered(
  upload: Pick<RecordUploadProgress, "takes">,
  take: number,
  segments: number,
): boolean {
  const ack = upload.takes.get(take);
  return ack !== undefined && ack.acked && ack.segments >= segments;
}

/** Whether the host holds every segment with audio that this device holds, take by take. */
export function coversLocalTakes(
  upload: Pick<RecordUploadProgress, "takes">,
  local: Extract<LocalKeeper, { kind: "read" }>,
): boolean {
  return [...local.takes].every(([take, held]) =>
    takeCovered(upload, take, held.segments),
  );
}

type ServerTake =
  | { kind: "none" }
  | { kind: "arriving"; fileAcked: number }
  | { kind: "held"; spans: Span[] };

/**
 * What the host holds for this guest's take, whatever this device holds: its
 * saved rows once every reported segment is acknowledged, or that more is still
 * on its way when rows or a nonzero report say so.
 */
function serverTake(
  remote: readonly SegmentAckRow[],
  take: TakeState,
  participantId: string,
): ServerTake {
  const rows = remote.filter(
    (row) =>
      row.take_index === take.take_index &&
      row.participant_id === participantId,
  );
  const reported = take.segment_reports?.[participantId] ?? 0;
  const fileAcked = rows.filter((row) => row.file_ack).length;
  if (rows.length === 0) {
    return reported > 0 ? { kind: "arriving", fileAcked } : { kind: "none" };
  }
  return segmentCoverage(rows, reported).fileAck
    ? { kind: "held", spans: spansFromRows(rows) }
    : { kind: "arriving", fileAcked };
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
    const clipping = clippings[take.take_index];
    const open =
      take.take_index === snapshot.take_index && snapshot.state !== "stopped";
    const clipped = clipping !== undefined && clipping.regions.length > 0;
    const server = serverTake(remote, take, me.participant_id);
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
    const coverage = takeCoverage(
      spans ?? [],
      takeLengthMs(take, snapshot),
      consentLeadMs(take, me.consented_wall_ms),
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
          person: { name: me.display_name, colorIndex },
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
                  take.segment_reports?.[me.participant_id],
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

export type OwnTakeOutcome =
  | { kind: "finishing" }
  | { kind: "saving"; percent?: number }
  | { kind: "failed" }
  | { kind: "saved" }
  | {
      kind: "partly-saved";
      take: number;
      keptSec: number;
      takeSec: number;
      missingSec: number;
    }
  | { kind: "not-recorded"; take: number };

function uploadStuck(upload: RecordUploadProgress): boolean {
  return (
    Boolean(upload.error) ||
    (upload.recoverable && !upload.uploading && !upload.pending)
  );
}

const PENDING = Symbol("pending");

type TakeResult = OwnTakeOutcome | typeof PENDING;

const OUTCOME_SEVERITY: Partial<Record<OwnTakeOutcome["kind"], number>> = {
  saved: 0,
  "partly-saved": 1,
  "not-recorded": 2,
  failed: 3,
};

function coverageOutcome(
  spans: readonly Span[],
  state: TakeState | undefined,
  snapshot: RecordSnapshot,
  me: RecordParticipant,
  takeIndex: number,
): OwnTakeOutcome {
  const coverage = takeCoverage(
    spans,
    state ? takeLengthMs(state, snapshot) : 0,
    state ? consentLeadMs(state, me.consented_wall_ms) : 0,
  );
  if (coverage.kind === "none" && coverage.takeMs > 0) {
    return { kind: "not-recorded", take: takeIndex + 1 };
  }
  if (coverage.kind !== "partial") {
    return { kind: "saved" };
  }
  const keptSec = Math.round(coverage.keptMs / 1000);
  const takeSec = Math.round(coverage.takeMs / 1000);
  return {
    kind: "partly-saved",
    take: takeIndex + 1,
    keptSec,
    takeSec,
    missingSec: takeSec - keptSec,
  };
}

/**
 * What became of the guest's takes, the one answer every guest surface reads:
 * the worst of the takes they were rostered in, so a good later take never
 * hides an earlier one that recorded nothing or kept part. A take is saved
 * when the host holds every segment with audio that this device holds, and
 * every earlier take on this device is covered too. A take this device holds
 * no audio for, once capture has settled, recorded nothing, unless the host
 * holds rows or a report for it.
 */
export function ownTakeOutcome(input: {
  snapshot: RecordSnapshot | null;
  me: RecordParticipant | null;
  upload: RecordUploadProgress | null | undefined;
  local: LocalKeeper;
  captureSettled: boolean;
}): OwnTakeOutcome | null {
  const { snapshot, me, upload, local, captureSettled } = input;
  if (!snapshot || snapshot.state !== "stopped" || !me || !upload) {
    return null;
  }
  const takes = snapshot.takes ?? [];
  const rostered = takes
    .filter(
      (entry) =>
        entry.take_index <= snapshot.take_index &&
        entry.consented_participant_ids.includes(me.participant_id),
    )
    .map((entry) => entry.take_index);
  // A snapshot that lists no roster at all puts everyone on the current take.
  const unlisted = takes.every(
    (entry) => entry.consented_participant_ids.length === 0,
  );
  const indices =
    rostered.length > 0 ? rostered : unlisted ? [snapshot.take_index] : [];
  const allAcked = [...upload.takes.values()].every((ack) => ack.acked);
  if (indices.length === 0) {
    return upload.takes.size > 0 &&
      allAcked &&
      (local.kind !== "read" || coversLocalTakes(upload, local))
      ? { kind: "saved" }
      : null;
  }
  if (!captureSettled) {
    return { kind: "finishing" };
  }
  const allCovered = local.kind === "read" && coversLocalTakes(upload, local);
  const resultOf = (takeIndex: number): TakeResult => {
    const state = takes.find((entry) => entry.take_index === takeIndex);
    const held = local.kind === "read" ? local.takes.get(takeIndex) : undefined;
    if (held) {
      return allCovered && takeCovered(upload, takeIndex, held.segments)
        ? coverageOutcome(held.spans, state, snapshot, me, takeIndex)
        : PENDING;
    }
    const server = state
      ? serverTake(upload.remote, state, me.participant_id)
      : ({ kind: "none" } as const);
    if (server.kind === "held") {
      return coverageOutcome(server.spans, state, snapshot, me, takeIndex);
    }
    if (server.kind === "arriving") {
      // Rows the host never acknowledged and a device with nothing to send:
      // the copy the report promised cannot arrive.
      return server.fileAcked === 0 && local.kind === "read" && local.settled
        ? { kind: "failed" }
        : PENDING;
    }
    if (local.kind === "unreadable") {
      // The upload pass reads the same device store the scan does, so for a
      // device the scan could not read, the host holding every segment the
      // pass saw counts.
      if (upload.takes.get(takeIndex)?.acked && allAcked) {
        return { kind: "saved" };
      }
      return state?.segment_reports?.[me.participant_id] === 0 &&
        !upload.takes.has(takeIndex)
        ? { kind: "not-recorded", take: takeIndex + 1 }
        : PENDING;
    }
    return local.kind === "read" && local.settled
      ? { kind: "not-recorded", take: takeIndex + 1 }
      : PENDING;
  };
  const results = indices.map(resultOf);
  const settled = results.filter((result) => result !== PENDING);
  const worst = settled.reduce<OwnTakeOutcome | null>(
    (acc, result) =>
      acc === null ||
      (OUTCOME_SEVERITY[result.kind] ?? 0) > (OUTCOME_SEVERITY[acc.kind] ?? 0)
        ? result
        : acc,
    null,
  );
  if (
    settled.length === results.length &&
    worst !== null &&
    worst.kind !== "not-recorded"
  ) {
    return worst;
  }
  if (uploadStuck(upload)) {
    return { kind: "failed" };
  }
  if (settled.length === results.length) {
    return worst;
  }
  const latest = indices.at(-1) ?? snapshot.take_index;
  const held = local.kind === "read" ? local.takes.get(latest) : undefined;
  const ack = upload.takes.get(latest);
  return held && ack && ack.segments >= held.segments && upload.total > 0
    ? {
        kind: "saving",
        percent: Math.min(100, Math.floor((upload.acked / upload.total) * 100)),
      }
    : { kind: "saving" };
}

/** What the guest's own device is still doing for Leave to wait on. */
export function deviceWork(
  outcome: OwnTakeOutcome | null,
  upload: RecordUploadProgress | null,
  local: LocalKeeper,
): { uploading: boolean; verifying: boolean } {
  if (outcome?.kind !== "saving" || upload === null) {
    return { uploading: false, verifying: false };
  }
  const verifying = upload.fileAck && local.kind === "unknown";
  return {
    uploading:
      !verifying && (upload.pending || upload.uploading || upload.total > 0),
    verifying,
  };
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
        return { ...outcome };
      case "not-recorded":
        return { kind: "not-recorded", take: outcome.take };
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

export function joinHere(
  snapshot: RecordSnapshot | null,
  me: RecordParticipant | null,
): { person: { name: string; colorIndex: number }; role: RoomRole }[] {
  if (!snapshot) {
    return [];
  }
  return snapshot.participants.flatMap((participant, index) =>
    participant.removed ||
    !participant.connected ||
    participant.participant_id === me?.participant_id
      ? []
      : [
          {
            person: { name: participant.display_name, colorIndex: index },
            role: participant.role,
          },
        ],
  );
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
    notice?: string | null;
  },
  actions: RoomAlertActions = {},
): RoomAlertInput[] {
  const { phase, inTake, notice, ...rest } = source;
  const connectionLost =
    inTake && phase.kind === "reconnecting" && !phase.paused;
  const alerts = roomAlerts({ ...rest, hydrateError: null }, actions).filter(
    (alert) => !(connectionLost && alert.kind === "saving-failed"),
  );
  if (connectionLost) {
    alerts.push({ kind: "connection-lost" });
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
};

const page = { size: "page" } as const;

const SAVING_LABEL = "Saving…";

const JOIN_AGAIN_COPY = "Or join again from this page.";

const UNREADABLE_DEVICE_COPY =
  "We couldn't check this device. Try saving it again, or save a copy.";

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

function unsentRecordingCover(
  source: CoverSource,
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
    children: source.localUnreadable
      ? UNREADABLE_DEVICE_COPY
      : `It's safe on this device. Save it and send it to ${host}.${offerJoinAgain ? ` ${JOIN_AGAIN_COPY}` : ""}`,
    primary: download
      ? {
          label: "Save my recording",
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

function runningLabel(
  actions: KeeperRecoveryActions,
  kind: "download" | "recover",
): string | undefined {
  return actions.running === kind ? SAVING_LABEL : undefined;
}

export function guestCovers(source: CoverSource): CoverProps | null {
  const host = source.host?.trim() || "the host";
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
        children: hasLocal
          ? source.localUnreadable
            ? `${capitalized(host)} closed this invite link. We couldn't check this device. Try saving it again, or save a copy, or ask for a new link.`
            : `${capitalized(host)} closed this invite link. Your recording is safe on this device. Save it and send it to ${host}, or ask for a new link.`
          : `${capitalized(host)} closed this invite link. Ask for a new link.`,
        primary:
          hasLocal && download
            ? {
                label: "Save my recording",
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
          : "Thanks for recording.",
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
        : source.outcome?.kind === "partly-saved"
          ? `Part of take ${source.outcome.take} is missing from ${host}'s project (${clockText(source.outcome.keptSec)} of ${clockText(source.outcome.takeSec)} is saved). Let ${host} know.`
          : source.stake === "saved"
            ? `Your recording is saved to ${host}'s project. You can close this page.`
            : source.outcome?.kind === "not-recorded"
              ? `Take ${source.outcome.take} wasn't recorded on this device, so nothing from it reached ${host}'s project. Let ${host} know.`
              : "You can close this page.",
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

function downloadedCover(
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

function capitalized(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** The guest's own tile after Stop: how far their upload has come. */
export function ownSaving(outcome: OwnTakeOutcome | null): RoomSaving | null {
  switch (outcome?.kind) {
    case undefined:
      return null;
    case "saved":
      return "saved";
    case "partly-saved":
      return "partly-saved";
    case "failed":
      return "failed";
    case "not-recorded":
      return "not-recorded";
    case "finishing":
      return "saving";
    case "saving":
      return outcome.percent === undefined
        ? "saving"
        : { done: outcome.percent, total: 100 };
  }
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
  },
): CoverProps | null {
  // Before the first take, or once the server has acknowledged every segment
  // the device holds, there is nothing here to save: whatever the device still
  // holds (a copy kept for the reclaim grace after a download) is a duplicate.
  const hasLocalCopy =
    (room.snapshot?.take_index ?? room.keeperIdentity?.takeIndex ?? -1) >= 0 &&
    options.outcome?.kind !== "saved" &&
    options.outcome?.kind !== "partly-saved" &&
    (room.localRecording || (room.local.kind !== "read" && room.recordedHere));
  const keeperActions = hasLocalCopy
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
  });
}
