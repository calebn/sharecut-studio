import type { TakeClipping } from "./keeper/clipRegions";
import { HOST_PARTICIPANT_ID } from "./roomPeople";
import { type SegmentAckRow, segmentCoverage } from "./saveStatus";
import { clippingFromRows } from "./takeClippingRows";
import { takeLengthMs } from "./takeCoverage";
import type { RecordSnapshot } from "./types";

export type TakePersonStatus =
  | "waiting"
  | "saving"
  | "saving-indeterminate"
  | "saved"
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
    clipping?: TakeClipping;
  }[];
  landed: boolean;
};

function statusOf(
  rows: readonly SegmentAckRow[],
  reportedCount?: number,
): TakePersonStatus {
  if (rows.some((row) => row.land_failed)) {
    return "failed";
  }
  const coverage = segmentCoverage(rows, reportedCount);
  if (!coverage.complete) return "saving-indeterminate";
  if (rows.length === 0) return "waiting";
  return coverage.fileAck ? "saved" : "saving";
}

export function takeInputs(
  snapshot: RecordSnapshot | null,
  segments: readonly SegmentAckRow[] = [],
  clipping: TakeClipping | null = null,
): TakeInput[] {
  if (!snapshot) {
    return [];
  }
  const names = new Map(
    snapshot.participants.map((person) => [
      person.participant_id,
      person.display_name,
    ]),
  );
  return (snapshot.takes ?? []).map((take) => {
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
      return {
        id,
        name: names.get(id) ?? id,
        status: statusOf(rowsOf(id), take.segment_reports?.[id]),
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
          const coverage = segmentCoverage(ownRows, take.segment_reports?.[id]);
          return coverage.complete && (ownRows.length === 0 || coverage.landed);
        }),
    };
  });
}
