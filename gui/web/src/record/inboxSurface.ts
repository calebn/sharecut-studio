/**
 * What the recovery page says once the guest inbox is on. Pure: it joins the
 * direct route's phase with the inbox's rows. The two can be a poll apart, so
 * the page says a tab can close only on evidence for every file; every doubt
 * says keep it.
 */

import type { InboxItem, InboxSnapshot } from "./inbox/inbox";
import { ROOM_TONE_TAKE_INDEX } from "./inbox/wire";
import type { LocalSegment } from "./upload/recoveryEvidence";
import type { RecoveryPhase } from "./upload/useRecoveryUpload";

export type Surface = {
  heading: string;
  /** Null keeps the page's own status line. */
  statusLine: string | null;
  body: string;
  showPause: boolean;
};

export function formatMegabytes(bytes: number): string {
  const safe = Math.max(0, bytes);
  if (safe === 0) return "0.0";
  const mb = safe / (1024 * 1024);
  return mb < 0.1 ? "0.1" : mb.toFixed(1);
}

/**
 * True while the inbox must not send: the direct route may be reaching the
 * host, or the guest paused. A hidden tab that has come to rest holds nothing.
 */
export function nextHold(
  previous: boolean,
  phase: RecoveryPhase,
  visible: boolean,
): boolean {
  switch (phase) {
    case "host-offline":
      return false;
    case "waiting-connection":
      return previous;
    case "sending":
    case "verifying":
    case "paused":
      return true;
    default:
      return visible;
  }
}

/** The host is away as far as the page knows, so the inbox's words apply. */
export function hostAway(phase: RecoveryPhase, hold: boolean): boolean {
  return phase === "host-offline" || (phase === "waiting-connection" && !hold);
}

/** Rows the page shows without contradicting the direct route's headline. */
export function rowsFor(
  phase: RecoveryPhase,
  items: readonly InboxItem[],
): readonly InboxItem[] {
  if (phase === "saved") return items.filter((row) => row.kind !== "keeper");
  /* Here the inbox is held: a row still "Uploading" is from before it was. */
  const still =
    phase === "sending" || phase === "verifying" || phase === "paused"
      ? items.filter((row) => row.receipt.phase !== "uploading")
      : items;
  if (phase === "sending" || phase === "verifying") {
    return still.filter(
      (row) =>
        row.kind !== "keeper" ||
        row.receipt.phase !== "waiting_for_host" ||
        !row.receipt.offersLocalSave,
    );
  }
  return still;
}

export function rowLabel(row: InboxItem, rows: readonly InboxItem[]): string {
  if (row.kind === "room_tone") return "Room tone";
  const several =
    row.segmentIndex > 0 ||
    rows.some(
      (other) =>
        other.takeIndex === row.takeIndex &&
        other.segmentIndex !== row.segmentIndex,
    );
  const take = `Take ${row.takeIndex + 1}`;
  return several ? `${take}, part ${row.segmentIndex + 1}` : take;
}

const stored = (row: InboxItem): boolean =>
  row.receipt.phase === "waiting_for_host" || row.receipt.phase === "saved";

const holds = (row: InboxItem): boolean => row.current && !row.lapsed;

/**
 * Each file has a row for what it holds now, and every row for it is waiting or
 * saved: replaced audio can give one file two, and the old one says nothing of
 * the new. No files at all counts only when there are rows.
 */
export function covers(
  rows: readonly InboxItem[],
  files: readonly LocalSegment[],
): boolean {
  if (!files.length) return rows.length > 0 && !rows.some((row) => row.lapsed);
  return files.every((file) => {
    const mine = rows.filter(
      (row) =>
        row.takeIndex === file.takeIndex &&
        row.segmentIndex === file.segmentIndex,
    );
    return mine.some(holds) && mine.every(stored);
  });
}

/** Every file here is waiting or saved, so the page may say the tab can close. */
export function allStored(
  snapshot: InboxSnapshot,
  files: readonly LocalSegment[],
): boolean {
  const rows = snapshot.items;
  return !snapshot.blocked && covers(rows, files) && rows.every(stored);
}

export const HELD_ELSEWHERE =
  "Another tab for this recording is holding sending, so this tab is not sending to temporary storage. If another tab is sending, let it finish. If none is, close your other tabs for this recording so this tab can send.";

const HEADING = "Recordings to send";
const UNCONFIRMED =
  "This page can't confirm that everything on this device was sent.";
const MISSING_ELSEWHERE =
  "The host is still missing part of your recording. If you also recorded in another browser or on another device, open this link there.";
const WAITING_HOST = "Waiting for host to come online";

function offline(
  snapshot: InboxSnapshot,
  files: readonly LocalSegment[],
): Surface | null {
  const rows = snapshot.items;
  if (!rows.length) return null;
  const surface = (
    heading: string,
    statusLine: string,
    body: string,
    showPause = false,
  ): Surface => ({ heading, statusLine, body, showPause });
  if (snapshot.blocked) {
    return surface(
      HEADING,
      "Browser storage couldn't be read",
      "What happened to each upload can't be checked right now. Keep this tab open and keep this browser's data.",
    );
  }
  if (rows.some((row) => row.receipt.phase === "uploading")) {
    return surface(
      HEADING,
      "Uploading",
      "Your recording is being sent, encrypted, to temporary storage. The host does not need to be online. Keep this tab open until it finishes. If you close it, this page may not open again until the host is online.",
      true,
    );
  }
  const covered = allStored(snapshot, files);
  if (covered && rows.every((row) => row.receipt.phase === "saved")) {
    return surface(
      "Nothing to send",
      "Everything on this device is saved to the project",
      "You can close this tab.",
    );
  }
  if (rows.every(stored)) {
    return covered
      ? surface(
          HEADING,
          "Waiting for host to pick up",
          "Everything on this device has been sent to temporary storage. The host has not saved all of it yet. You can close this tab. Do not clear this browser's data. To check later, open this link when the host is online.",
        )
      : surface(
          HEADING,
          WAITING_HOST,
          `${UNCONFIRMED} Keep this browser's data and keep this tab open.`,
        );
  }
  return surface(
    HEADING,
    WAITING_HOST,
    "Each recording below says where it stands. Keep this tab open and keep this browser's data.",
  );
}

/** The saved page while it cannot say the tab may close. */
export function unconfirmedSaved(savedLead: string): Surface {
  return {
    heading: "Saved to project",
    statusLine: null,
    body: `${savedLead} ${UNCONFIRMED} Keep this browser's data.`,
    showPause: false,
  };
}

type SurfaceInput = {
  phase: RecoveryPhase;
  hold: boolean;
  snapshot: InboxSnapshot;
  localSegments: readonly LocalSegment[];
  /** The saved page's own sentences, before it says the tab can close. */
  savedLead: string;
};

/** Null keeps today's copy. */
export function surfaceOf({
  phase,
  hold,
  snapshot,
  localSegments,
  savedLead,
}: SurfaceInput): Surface | null {
  if (hostAway(phase, hold)) return offline(snapshot, localSegments);
  const rows = snapshot.items;
  if (phase === "paused") {
    if (snapshot.needsAcceptance && !rows.length) return null;
    return {
      heading: HEADING,
      statusLine: null,
      body: "Sending is paused. Nothing is sent from this tab until you resume. Keep this browser's data.",
      showPause: false,
    };
  }
  if (phase === "different-browser") {
    const unsent = localSegments.some(
      (file) =>
        file.takeIndex !== ROOM_TONE_TAKE_INDEX && !covers(rows, [file]),
    );
    if (unsent) {
      return {
        heading: HEADING,
        statusLine: "Can't confirm everything was sent",
        body: `${UNCONFIRMED} Keep this browser's data. ${MISSING_ELSEWHERE}`,
        showPause: false,
      };
    }
    const sent = rows.some((row) => row.kind === "keeper" && stored(row));
    if (!sent || snapshot.blocked || !covers(rows, localSegments)) return null;
    return {
      heading: HEADING,
      statusLine: "Nothing waiting to send",
      body: `This browser has sent everything it holds. ${MISSING_ELSEWHERE}`,
      showPause: false,
    };
  }
  if (phase === "saved") {
    /* What the direct route did not take: room tone, which it never sends. */
    if (
      !localSegments.length ||
      (!snapshot.blocked && covers(rows, localSegments))
    ) {
      return null;
    }
    return unconfirmedSaved(savedLead);
  }
  return null;
}
