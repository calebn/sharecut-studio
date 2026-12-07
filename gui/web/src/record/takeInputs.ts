import type { TakeClipping } from "./keeper/clipRegions";
import { HOST_PARTICIPANT_ID } from "./roomPeople";
import { type SegmentAckRow, segmentCoverage } from "./saveStatus";
import { clippingFromRows } from "./takeClippingRows";
import {
  consentLeadMs,
  spansFromRows,
  takeCoverage,
  takeLengthMs,
} from "./takeCoverage";
import type { RecordSnapshot, TakeState } from "./types";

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
): TakePersonStatus {
  if (rows.some((row) => row.land_failed)) {
    return "failed";
  }
  const coverage = segmentCoverage(rows, reportedCount);
  if (!coverage.complete) return "saving-indeterminate";
  if (rows.length === 0) {
    return stopped && reportedCount === 0 ? "not-recorded" : "waiting";
  }
  return coverage.fileAck ? "saved" : "saving";
}

/** Set only for a person whose every segment is saved but whose mic left a hole. */
function partialCoverage(
  rows: readonly SegmentAckRow[],
  take: TakeState,
  snapshot: RecordSnapshot,
  consentedWallMs: number | null | undefined,
): { keptSec: number; takeSec: number } | null {
  const coverage = takeCoverage(
    spansFromRows(rows),
    takeLengthMs(take, snapshot),
    consentLeadMs(take, consentedWallMs),
  );
  return coverage.kind === "partial"
    ? {
        keptSec: Math.round(coverage.keptMs / 1000),
        takeSec: Math.round(coverage.takeMs / 1000),
      }
    : null;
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
      const person = roster.get(id);
      const ownRows = rowsOf(id);
      const status = statusOf(ownRows, take.segment_reports?.[id], !open);
      const partial =
        status === "saved"
          ? partialCoverage(ownRows, take, snapshot, person?.consented_wall_ms)
          : null;
      return {
        id,
        name: person?.display_name ?? id,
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
          const coverage = segmentCoverage(ownRows, take.segment_reports?.[id]);
          return coverage.complete && (ownRows.length === 0 || coverage.landed);
        }),
    };
  });
}
