import type { ShortTake } from "../system/roomPhase";
import type { RoomSaving } from "../system/roomTileModel";
import type { TakeShortfall } from "./recoveryShortfall";
import {
  expectedSegments,
  noFileExpected,
  type SegmentAckRow,
  segmentCoverage,
} from "./saveStatus";
import {
  consentBounds,
  type Span,
  spansFromRows,
  takeCoverage,
  takeLengthMs,
} from "./takeCoverage";
import {
  discardedTakes,
  type RecordParticipant,
  type RecordSnapshot,
  type TakeState,
} from "./types";
import type { LocalKeeper } from "./upload/useLocalKeeper";
import type { RecordUploadProgress } from "./upload/useRecordUpload";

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

export type ServerTake =
  | { kind: "none" }
  | { kind: "arriving"; fileAcked: number }
  | { kind: "held"; spans: Span[] };

/**
 * What the host holds for this guest's take, whatever this device holds: its
 * saved rows once every reported segment is acknowledged, or that more is still
 * on its way when rows or a nonzero report say so.
 */
export function serverTake(
  remote: readonly SegmentAckRow[],
  take: TakeState,
  me: RecordParticipant,
): ServerTake {
  const participantId = me.participant_id;
  const rows = remote.filter(
    (row) =>
      row.take_index === take.take_index &&
      row.participant_id === participantId,
  );
  const reported = expectedSegments(take, participantId, me) ?? 0;
  const fileAcked = rows.filter((row) => row.file_ack).length;
  if (rows.length === 0) {
    return (reported > 0 || take.excluded_segments?.[participantId]?.length) &&
      !noFileExpected(take, participantId, me)
      ? { kind: "arriving", fileAcked }
      : { kind: "none" };
  }
  return segmentCoverage(
    rows,
    reported,
    take.excluded_segments?.[participantId],
  ).fileAck
    ? { kind: "held", spans: spansFromRows(rows) }
    : { kind: "arriving", fileAcked };
}

export type OwnTakeOutcome =
  | { kind: "finishing" }
  | { kind: "saving"; percent?: number }
  | { kind: "needs-finish" }
  | { kind: "failed" }
  | { kind: "saved" }
  | {
      kind: "partly-saved";
      take: number;
      keptSec: number;
      takeSec: number;
      missingSec: number;
      /** Every short take, in take order, this one among them. */
      shortfalls?: TakeShortfall[];
    }
  | { kind: "not-recorded"; take: number; shortfalls?: TakeShortfall[] };

/** The outcome as a short take, for listing beside the others. */
function asShortfall(outcome: OwnTakeOutcome): TakeShortfall | null {
  if (outcome.kind === "not-recorded") {
    return { kind: "not-recorded", take: outcome.take };
  }
  if (outcome.kind === "partly-saved") {
    const { take, keptSec, takeSec } = outcome;
    return { kind: "partly-saved", take, keptSec, takeSec };
  }
  return null;
}

/**
 * The worst outcome, carrying every short take when more than one take came up
 * short, so the guest hears about each one and not only the worst.
 */
function withShortfalls(
  worst: OwnTakeOutcome | null,
  settled: readonly OwnTakeOutcome[],
): OwnTakeOutcome | null {
  if (worst?.kind !== "partly-saved" && worst?.kind !== "not-recorded") {
    return worst;
  }
  const shortfalls = settled
    .map(asShortfall)
    .filter((entry): entry is TakeShortfall => entry !== null)
    .sort((a, b) => a.take - b.take);
  return shortfalls.length > 1 ? { ...worst, shortfalls } : worst;
}

function uploadNeedsFinish(upload: RecordUploadProgress): boolean {
  return upload.recoverable && !upload.uploading && !upload.pending;
}

function uploadStuck(upload: RecordUploadProgress): boolean {
  return Boolean(upload.error) || uploadNeedsFinish(upload);
}

function withoutTakes(
  local: LocalKeeper,
  dropped: ReadonlySet<number>,
): LocalKeeper {
  if (local.kind !== "read" || dropped.size === 0) return local;
  return {
    ...local,
    takes: new Map([...local.takes].filter(([take]) => !dropped.has(take))),
  };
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
  const consent = state
    ? consentBounds(state, me.participant_id, me.consented_wall_ms)
    : { leadMs: 0, declined: [] };
  const coverage = takeCoverage(
    spans,
    state ? takeLengthMs(state, snapshot) : 0,
    consent.leadMs,
    consent.declined,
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
 * holds rows or a report for it. Once access has ended nothing more can be
 * sent, so a take the host does not fully hold is failed, never saving,
 * whether this device holds it or could not be read. A device still being
 * scanned stays saving until the scan says what it holds.
 */
export function ownTakeOutcome(input: {
  snapshot: RecordSnapshot | null;
  me: RecordParticipant | null;
  upload: RecordUploadProgress | null | undefined;
  local: LocalKeeper;
  captureSettled: boolean;
  accessEnded: boolean;
}): OwnTakeOutcome | null {
  const { snapshot, me, upload, captureSettled, accessEnded } = input;
  if (!snapshot || snapshot.state !== "stopped" || !me || !upload) {
    return null;
  }
  // A discarded take is owed nothing: its files stay on the device, unsent.
  const discarded = discardedTakes(snapshot);
  const local = withoutTakes(input.local, discarded);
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
  const owed =
    rostered.length > 0 ? rostered : unlisted ? [snapshot.take_index] : [];
  const indices = owed.filter((index) => !discarded.has(index));
  if (owed.length > 0 && indices.length === 0) {
    return null;
  }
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
      if (
        takeCovered(upload, takeIndex, held.segments) &&
        (allCovered || accessEnded)
      ) {
        return coverageOutcome(held.spans, state, snapshot, me, takeIndex);
      }
      return accessEnded ? { kind: "failed" } : PENDING;
    }
    const server = state
      ? serverTake(upload.remote, state, me)
      : ({ kind: "none" } as const);
    if (server.kind === "held") {
      return coverageOutcome(server.spans, state, snapshot, me, takeIndex);
    }
    if (server.kind === "arriving") {
      // Rows the host never acknowledged and a device with nothing to send:
      // the copy the report promised cannot arrive. Once access has ended the
      // rest cannot arrive either, whatever part did, unless the device is
      // still being scanned.
      const readEmpty = local.kind === "read" && local.settled;
      const canFinish = !accessEnded && uploadNeedsFinish(upload);
      return (!canFinish && readEmpty && server.fileAcked === 0) ||
        (accessEnded && (readEmpty || local.kind === "unreadable"))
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
      if (
        noFileExpected(state, me.participant_id, me) &&
        !upload.takes.has(takeIndex)
      ) {
        return { kind: "not-recorded", take: takeIndex + 1 };
      }
      // Nothing more can be sent once access has ended, and a device the scan
      // cannot read will not say otherwise, so the host's missing copy is final.
      return accessEnded ? { kind: "failed" } : PENDING;
    }
    return local.kind === "read" && local.settled
      ? { kind: "not-recorded", take: takeIndex + 1 }
      : PENDING;
  };
  const results = indices.map(resultOf);
  const settled = results.filter(
    (result): result is OwnTakeOutcome => result !== PENDING,
  );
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
    return withShortfalls(worst, settled);
  }
  if (!accessEnded && uploadNeedsFinish(upload)) {
    return { kind: "needs-finish" };
  }
  if (uploadStuck(upload)) {
    return { kind: "failed" };
  }
  if (settled.length === results.length) {
    return withShortfalls(worst, settled);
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

/** The guest's own tile after Stop: how far their upload has come. */
export function ownSaving(outcome: OwnTakeOutcome | null): RoomSaving | null {
  switch (outcome?.kind) {
    case undefined:
      return null;
    case "saved":
      return "saved";
    case "partly-saved":
      return "partly-saved";
    case "needs-finish":
      return "needs-finish";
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

/** Every short take, for the room phase, when the outcome carries more than one. */
export function shortTakesOf(outcome: {
  shortfalls?: readonly TakeShortfall[];
}): {
  shortTakes?: ShortTake[];
} {
  return outcome.shortfalls && outcome.shortfalls.length > 1
    ? {
        shortTakes: outcome.shortfalls.map((entry) => ({
          take: entry.take,
          notRecorded: entry.kind === "not-recorded",
        })),
      }
    : {};
}
