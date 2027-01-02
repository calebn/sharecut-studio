import type { RoomPhase } from "../system/roomPhase";
import { recordingClockMs } from "./clock";
import { participantName } from "./participantName";
import { connectedPendingFinishNames } from "./participantPresence";
import {
  PRE_ROLL_HOLD_MS,
  preRollLeftMs,
  preRollNumeral,
} from "./preRollClock";
import {
  expectedSegments,
  noFileExpected,
  type SegmentAckRow,
  segmentCoverage,
} from "./saveStatus";
import { partialCoverage, rowsHoldNoAudio } from "./takeCoverage";
import { discardedTakes, type RecordSnapshot } from "./types";

type PhaseOptions = {
  elapsedSinceSnapshotMs?: number;
  dropped?: boolean;
  segments?: readonly SegmentAckRow[];
};

function takeSaveFold(
  snapshot: RecordSnapshot,
  segments: readonly SegmentAckRow[],
) {
  const take = snapshot.takes?.find(
    (take) => take.take_index === snapshot.take_index,
  );
  const roster = new Set(take?.consented_participant_ids ?? []);
  const rows = segments.filter(
    (row) =>
      row.take_index === snapshot.take_index &&
      (roster.size === 0 || roster.has(row.participant_id)),
  );
  const people = new Set(rows.map((row) => row.participant_id));
  const rowsOf = (id: string) =>
    rows.filter((row) => row.participant_id === id);
  const personOf = (id: string) =>
    snapshot.participants.find((person) => person.participant_id === id);
  const acked = [...people].filter(
    (id) =>
      segmentCoverage(
        rowsOf(id),
        expectedSegments(take, id, personOf(id)),
        take?.excluded_segments?.[id],
      ).fileAck,
  );
  const silent = acked.filter((id) => rowsHoldNoAudio(rowsOf(id)));
  const done = new Set(acked.filter((id) => !silent.includes(id)));
  const partial = new Set(
    take
      ? [...done].filter(
          (id) =>
            partialCoverage(
              rows.filter((row) => row.participant_id === id),
              take,
              snapshot,
              id,
            ) !== null,
        )
      : [],
  );
  const empty = [...roster].filter(
    (id) => !people.has(id) && noFileExpected(take, id, personOf(id)),
  );
  return {
    saved: done.size - partial.size,
    partialIds: [...partial],
    notRecordedIds: [...empty, ...silent],
    total: Math.max(roster.size, people.size),
  };
}

export function takeSaveCounts(
  snapshot: RecordSnapshot,
  segments: readonly SegmentAckRow[],
): { saved: number; partial: number; notRecorded: number; total: number } {
  const fold = takeSaveFold(snapshot, segments);
  return {
    saved: fold.saved,
    partial: fold.partialIds.length,
    notRecorded: fold.notRecordedIds.length,
    total: fold.total,
  };
}

function problemsText(
  snapshot: RecordSnapshot,
  fold: ReturnType<typeof takeSaveFold>,
): string {
  const nameOf = (id: string) => {
    const found = snapshot.participants.find(
      (person) => person.participant_id === id,
    );
    return found ? participantName(found) : id;
  };
  return [
    ...fold.notRecordedIds.map((id) => `${nameOf(id)}: nothing recorded`),
    ...fold.partialIds.map((id) => `${nameOf(id)}: part missing`),
  ].join(", ");
}

export function hostRoomPhase(
  snapshot: RecordSnapshot | null,
  options: PhaseOptions = {},
): RoomPhase {
  if (!snapshot) {
    return { kind: "waiting" };
  }
  const clockSec =
    recordingClockMs(snapshot, options.elapsedSinceSnapshotMs ?? 0) / 1000;
  if (options.dropped && snapshot.state === "paused") {
    return { kind: "reconnecting", paused: true };
  }
  if (options.dropped && snapshot.state === "recording") {
    return { kind: "reconnecting", paused: false, clockSec };
  }
  switch (snapshot.state) {
    case "lobby": {
      const preLeft = preRollLeftMs(snapshot, options.elapsedSinceSnapshotMs);
      if (preLeft !== null && preLeft > 0) {
        return { kind: "preroll", secondsLeft: preRollNumeral(preLeft) };
      }
      if (preLeft !== null && preLeft > -PRE_ROLL_HOLD_MS) {
        return { kind: "preroll", secondsLeft: null };
      }
      const left =
        (snapshot.countdown_left_ms ?? 0) -
        Math.max(0, options.elapsedSinceSnapshotMs ?? 0);
      if (snapshot.room_tone && left > 0) {
        const secondsLeft = Math.max(1, Math.ceil(left / 1000));
        return { kind: "countdown", secondsLeft };
      }
      return { kind: "waiting" };
    }
    case "recording":
      return { kind: "live", take: snapshot.take_index + 1, clockSec };
    case "paused":
      return { kind: "paused", clockSec };
    case "stopped": {
      if (
        snapshot.take_index < 0 ||
        !snapshot.takes?.length ||
        // Nothing of a discarded take is uploaded, so there is no save to wait for.
        discardedTakes(snapshot).has(snapshot.take_index)
      ) {
        return { kind: "waiting" };
      }
      const fold = takeSaveFold(snapshot, options.segments ?? []);
      const { saved, total } = fold;
      const problems = fold.partialIds.length + fold.notRecordedIds.length;
      const needsFinishNames = connectedPendingFinishNames(snapshot);
      if (
        total === 0 ||
        saved + problems < total ||
        needsFinishNames.length > 0
      ) {
        return {
          kind: "saving",
          savedPeople: saved,
          totalPeople: total,
          ...(needsFinishNames.length > 0 ? { needsFinishNames } : {}),
        };
      }
      return problems > 0
        ? {
            kind: "incomplete",
            savedPeople: saved,
            totalPeople: total,
            problems: problemsText(snapshot, fold),
          }
        : { kind: "saved" };
    }
  }
}
