import type { RecordSnapshot } from "./types";

export function tookPartInAnyTake(
  snapshot: Pick<RecordSnapshot, "takes">,
  participantId: string,
): boolean {
  return (snapshot.takes ?? []).some(
    (take) =>
      take.consented_participant_ids.includes(participantId) ||
      (take.consent_windows?.[participantId]?.length ?? 0) > 0,
  );
}
