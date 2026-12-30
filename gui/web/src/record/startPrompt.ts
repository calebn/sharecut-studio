import {
  guestAccepted,
  hostRecordsMic,
  someoneAccepted,
} from "./hostRecording";
import { tookPartInAnyTake } from "./takePart";
import type { RecordSnapshot } from "./types";

export const MIC_OFF_NO_GUEST_REASON =
  "Your mic is off. Start is available when a guest has accepted.";
export const MIC_MISSING_NO_GUEST_REASON =
  "Your mic isn't ready. Start is available when it is, or when a guest has accepted.";

/** Why a take started now would record nobody, or null when it would record someone. */
export function nobodyRecordedReason(
  snapshot: RecordSnapshot,
  micMissing: boolean,
): string | null {
  if (!hostRecordsMic(snapshot)) {
    return someoneAccepted(snapshot) ? null : MIC_OFF_NO_GUEST_REASON;
  }
  return micMissing && !guestAccepted(snapshot)
    ? MIC_MISSING_NO_GUEST_REASON
    : null;
}

export type StartPrompt = {
  ids: string[];
  text: string;
  actionLabel: string;
};

type Pending = { id: string; name: string };

function pendingGuests(snapshot: RecordSnapshot): Pending[] {
  return (snapshot.start_blockers ?? []).flatMap((blocker) =>
    blocker.code === "consent_pending"
      ? [{ id: blocker.participant_id, name: blocker.display_name }]
      : [],
  );
}

export function hasHardBlocker(snapshot: RecordSnapshot): boolean {
  return (snapshot.start_blockers ?? []).some(
    (blocker) => blocker.code === "no_recorder",
  );
}

export function uncoveredPendingIds(
  snapshot: RecordSnapshot,
  without: readonly string[] = [],
): string[] {
  return pendingGuests(snapshot)
    .map((pending) => pending.id)
    .filter((id) => !without.includes(id));
}

function isUnnamed(name: string): boolean {
  const trimmed = name.trim();
  return trimmed === "" || /^Guest( \((?:[2-9]|[1-9]\d)\))?$/.test(trimmed);
}

function joinWords(parts: string[]): string {
  return parts.length < 2
    ? (parts[0] ?? "")
    : `${parts.slice(0, -1).join(", ")} and ${parts.at(-1)}`;
}

function describe(pending: Pending[]): {
  subject: string;
  parts: string[];
  unnamed: number;
} {
  const parts = pending
    .filter((guest) => !isUnnamed(guest.name))
    .map((guest) => guest.name.trim());
  const unnamed = pending.length - parts.length;
  if (unnamed === 1) {
    parts.push(parts.length === 0 ? "A guest" : "a guest");
  } else if (unnamed > 1) {
    parts.push(`${unnamed} guests`);
  }
  return { subject: joinWords(parts), parts, unnamed };
}

export function startPromptFor(snapshot: RecordSnapshot): StartPrompt | null {
  const pending = pendingGuests(snapshot);
  if (pending.length === 0 || hasHardBlocker(snapshot)) {
    return null;
  }
  const { subject, parts, unnamed } = describe(pending);
  const verb = pending.every((guest) => tookPartInAnyTake(snapshot, guest.id))
    ? "rejoined"
    : "joined";
  const namesFit = unnamed === 0 && parts.length <= 2;
  return {
    ids: pending.map((guest) => guest.id),
    text: `${subject} ${pending.length === 1 ? "hasn't" : "haven't"} ${verb} and won't be recorded.`,
    actionLabel: namesFit ? `Start without ${subject}` : "Start without them",
  };
}

export const COUNTDOWN_ENDED_REASON =
  "The countdown ended before the take could start. Press Record again.";

export function refusedAtCountdownCopy(snapshot: RecordSnapshot): string {
  const counted = snapshot.pre_roll?.participant_ids ?? [];
  const again = pendingGuests(snapshot).filter((guest) =>
    counted.includes(guest.id),
  );
  if (again.length === 0) {
    return COUNTDOWN_ENDED_REASON;
  }
  const { subject } = describe(again);
  return `${subject} ${again.length === 1 ? "needs" : "need"} to join again, so the take didn't start.`;
}
