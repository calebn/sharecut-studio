import { clockText } from "../system/roomPhase";
import type { SegmentAckRow } from "./saveStatus";
import { rowsHoldNoAudio, spansFromRows, takeCoverage } from "./takeCoverage";

/** A take the host holds every segment of, but not all of the take. */
export type TakeShortfall =
  | { kind: "not-recorded"; take: number }
  | { kind: "partly-saved"; take: number; keptSec: number; takeSec: number };

/**
 * What the host's saved files leave out of each take, for the recovery page.
 * A take whose files hold only a header recorded nothing. A take whose files
 * leave a hole reads kept against take length, as the room does, counted
 * from the take's `consent_lead_ms`. Where that can't be told, time before
 * the guest's first saved audio is not counted; later holes are. A row with
 * no size says nothing, so a take with one is never called short.
 */
export function takeShortfalls(
  takes: readonly {
    take_index: number;
    recording_ms: number;
    consent_lead_ms?: number | null;
    declined_spans?: { start_ms: number; duration_ms: number }[];
  }[],
  rows: readonly SegmentAckRow[],
  participantId: string,
): TakeShortfall[] {
  return takes
    .toSorted((a, b) => a.take_index - b.take_index)
    .flatMap((take): TakeShortfall[] => {
      const own = rows.filter(
        (row) =>
          row.take_index === take.take_index &&
          row.participant_id === participantId,
      );
      if (own.length === 0 || own.some((row) => row.byte_length == null)) {
        return [];
      }
      const number = take.take_index + 1;
      if (rowsHoldNoAudio(own)) {
        return [{ kind: "not-recorded", take: number }];
      }
      const coverage = takeCoverage(
        spansFromRows(own),
        Math.max(0, take.recording_ms),
        take.consent_lead_ms ?? Number.POSITIVE_INFINITY,
        (take.declined_spans ?? []).map((span) => ({
          startMs: span.start_ms,
          durationMs: span.duration_ms,
        })),
      );
      if (coverage.kind !== "partial") {
        return [];
      }
      return [
        {
          kind: "partly-saved",
          take: number,
          keptSec: Math.round(coverage.keptMs / 1000),
          takeSec: Math.round(coverage.takeMs / 1000),
        },
      ];
    });
}

/** One sentence per short take, in take order. */
export function shortfallSentence(shortfall: TakeShortfall): string {
  return shortfall.kind === "not-recorded"
    ? `Take ${shortfall.take} wasn't recorded on this device.`
    : `Part of take ${shortfall.take} is missing: ${clockText(shortfall.keptSec)} of ${clockText(shortfall.takeSec)} is saved.`;
}
