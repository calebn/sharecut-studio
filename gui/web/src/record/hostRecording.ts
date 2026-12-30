import type { RecordParticipant, RecordSnapshot } from "./types";

const HOST_ID = "p_host";

/** Whether the host's own mic is part of the session. Off once the host declined their own recording. */
export function hostRecordsMic(snapshot: RecordSnapshot | null): boolean {
  const host = snapshot?.participants.find((p) => p.participant_id === HOST_ID);
  return host?.consented !== false;
}

function accepted(
  snapshot: RecordSnapshot,
  roles: readonly RecordParticipant["role"][],
): boolean {
  return snapshot.participants.some(
    (p) =>
      roles.includes(p.role) &&
      p.connected &&
      !p.removed &&
      p.consented === true,
  );
}

/** Whether anyone who records has accepted, so a take could start; the server holds the same rule. */
export function someoneAccepted(snapshot: RecordSnapshot): boolean {
  return accepted(snapshot, ["host", "guest"]);
}

export function guestAccepted(snapshot: RecordSnapshot): boolean {
  return accepted(snapshot, ["guest"]);
}
