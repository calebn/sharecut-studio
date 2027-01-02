import type { TakeClipping } from "./keeper/clipRegions";
import { participantName } from "./participantName";
import { HOST_PARTICIPANT_ID } from "./roomPeople";
import {
  expectedSegments,
  type SegmentAckRow,
  segmentCoverage,
} from "./saveStatus";
import { clippingFromRows } from "./takeClippingRows";
import { partialCoverage, rowsHoldNoAudio, takeLengthMs } from "./takeCoverage";
import type { RecordSnapshot } from "./types";

export type TakePersonStatus =
  | "waiting"
  | "saving"
  | "saving-indeterminate"
  | "saved"
  | "partly-saved"
  | "not-recorded"
  | "failed";

export type TakeInput = {
  take: number;
  takeIndex: number;
  lengthSec: number;
  open: boolean;
  people: {
    id: string;
    name: string;
    status: TakePersonStatus;
    /** Whole seconds kept and expected, for a partly saved person. */
    coverage?: { keptSec: number; takeSec: number };
    clipping?: TakeClipping;
  }[];
  landed: boolean;
};

function statusOf(
  rows: readonly SegmentAckRow[],
  reportedCount: number | undefined,
  stopped: boolean,
  excluded?: readonly number[],
): TakePersonStatus {
  if (rows.some((row) => row.land_failed)) {
    return "failed";
  }
  const coverage = segmentCoverage(rows, reportedCount, excluded);
  if (!coverage.complete) return "saving-indeterminate";
  if (rows.length === 0) {
    return stopped && (reportedCount !== undefined || excluded?.length)
      ? "not-recorded"
      : "waiting";
  }
  if (!coverage.fileAck) return "saving";
  return rowsHoldNoAudio(rows) ? "not-recorded" : "saved";
}

export function takeInputs(
  snapshot: RecordSnapshot | null,
  segments: readonly SegmentAckRow[] = [],
  clipping: TakeClipping | null = null,
): TakeInput[] {
  if (!snapshot) {
    return [];
  }
  const roster = new Map(
    snapshot.participants.map((person) => [person.participant_id, person]),
  );
  const kept = (snapshot.takes ?? []).filter((take) => !take.discarded);
  return kept.map((take) => {
    const open =
      take.take_index === snapshot.take_index && snapshot.state !== "stopped";
    const rows = segments.filter((row) => row.take_index === take.take_index);
    const rowsOf = (id: string) =>
      rows.filter((row) => row.participant_id === id);
    const people = take.consented_participant_ids.map((id) => {
      const own =
        id === HOST_PARTICIPANT_ID &&
        clipping?.takeIndex === take.take_index &&
        clipping.regions.length > 0
          ? clipping
          : null;
      const found = own ?? clippingFromRows(segments, take.take_index, id);
      const person = roster.get(id);
      const ownRows = rowsOf(id);
      const status = statusOf(
        ownRows,
        expectedSegments(take, id, roster.get(id)),
        !open,
        take.excluded_segments?.[id],
      );
      const partial =
        status === "saved"
          ? partialCoverage(ownRows, take, snapshot, id)
          : null;
      return {
        id,
        name: person ? participantName(person) : id,
        status: partial ? "partly-saved" : status,
        ...(partial ? { coverage: partial } : {}),
        ...(found ? { clipping: found } : {}),
      };
    });
    const participantIds = new Set([
      ...take.consented_participant_ids,
      ...rows.map((row) => row.participant_id),
    ]);
    return {
      take: take.take_index + 1,
      takeIndex: take.take_index,
      lengthSec: takeLengthMs(take, snapshot) / 1000,
      open,
      people,
      landed:
        rows.length > 0 &&
        [...participantIds].every((id) => {
          const ownRows = rowsOf(id);
          const coverage = segmentCoverage(
            ownRows,
            expectedSegments(take, id, roster.get(id)),
            take.excluded_segments?.[id],
          );
          return coverage.complete && (ownRows.length === 0 || coverage.landed);
        }),
    };
  });
}
