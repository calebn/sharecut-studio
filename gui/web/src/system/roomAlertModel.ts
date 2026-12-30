import type { StatusRowState } from "./StatusRow";

/**
 * Most urgent first. The slot shows one of these and counts the rest. Every kind
 * renders in the same polite status region and none switches to role="alert":
 * urgency shows in the wording, the glyph and the action, not in the live region.
 */
export const ROOM_ALERT_PRIORITY = [
  "mic-lost",
  "mic-missing",
  "no-audio",
  "storage-failed",
  "saving-failed",
  "take-incomplete",
  "notice",
  "recovery",
  "connection-lost",
  "host-offline",
  "video-stopped",
  "guest-cant-record",
  "guest-stale-link",
  "guest-cant-hear",
  "monitor-failed",
  "room-tone",
  "room-tone-capturing",
  "clipping",
  "muted",
  "connecting",
  "generic",
  "live-locked",
] as const;

export type RoomAlertKind = (typeof ROOM_ALERT_PRIORITY)[number];

type RoomAlertText = {
  state: StatusRowState;
  title: string;
  nobody?: string;
  /** The one action's label. Absent when the alert has none. */
  action?: string;
  /** A second action beside it, offered when the caller passes `onSecondaryAction`. */
  secondary?: string;
};

export const CONNECTION_LOST_PAUSED_COPY =
  "Lost connection to the room. Your recording is kept on this device.";

/**
 * Why a page can't hear a room whose live media is end-to-end encrypted
 * (#6557): its link has no keys, or its browser can't encrypt. A producer
 * isn't recorded, so theirs don't say "Recording is fine."
 */
export const LIVE_NO_LINK_KEYS_COPY =
  "This link is incomplete, so you can't hear the room. Recording is fine. Ask the host for the link again.";
export const LIVE_NO_LINK_KEYS_LISTENER_COPY =
  "This link is incomplete, so you can't hear the room. Ask the host for the link again.";
export const LIVE_UNSUPPORTED_COPY =
  "You can't hear the room in this browser. Recording is fine. To hear it, use a current Chrome, Edge, Firefox or Safari.";
export const LIVE_UNSUPPORTED_LISTENER_COPY =
  "You can't hear the room in this browser. To hear it, use a current Chrome, Edge, Firefox or Safari.";
/**
 * The host's app or browser can't encrypt live media (#6557). Studio is served
 * on this computer, so a current browser opens it beside the app (on Linux the
 * desktop app's WebKitGTK has WebRTC off, so its hosts always need one). That
 * browser keeps its own room keys, so links copied in the app don't open there.
 */
export const LIVE_UNSUPPORTED_HOST_COPY =
  "You can't hear the room here, because this app or browser can't encrypt live audio. Recording is fine. To hear it, open ShareCut Studio in a current Chrome, Edge, Firefox or Safari on this computer, send everyone's link again from Invite there, and record from there.";
/** The host's keys for the room last only until a reload (#6557). */
export const LIVE_KEYS_TEMPORARY_COPY =
  "The room's encryption keys can't be saved here. If this page reloads or closes, copy everyone's link again and send it.";

/** "Maya", "Maya and Bo", "Maya, Bo and Ade", then "Maya, Bo and 3 others". */
function namesText(names: readonly string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  if (names.length > 3)
    return `${names[0]}, ${names[1]} and ${names.length - 2} others`;
  return `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
}

/** The host's row for guests whose link is out of date, so they can't hear the room (#6557). */
export function staleLinkCopy(names: readonly string[]): string {
  const who = namesText(names);
  return names.length === 1
    ? `${who} can't hear the room: their link is out of date. Copy it from Invite and send it again.`
    : `${who} can't hear the room: their links are out of date. Copy them from Invite and send them again.`;
}

/**
 * Why a person's page can't hear an encrypted room (#6557): its browser can't
 * encrypt, or its link has no keys (both known before Join), or its browser
 * refused to encrypt a track once in the room (`encrypt-failed`). The page
 * tells the host (`cant`).
 */
export type CantHearReason = "unsupported" | "no-link-keys" | "encrypt-failed";

/**
 * The host's row for people whose page says it can't hear the room (#6557),
 * one row per reason. `recorded`: every one of them is recorded, so they can
 * still record; a producer only listens.
 */
export function cantHearCopy(
  reason: CantHearReason,
  names: readonly string[],
  recorded: boolean,
): string {
  const who = namesText(names);
  const one = names.length === 1;
  if (reason === "no-link-keys") {
    return one
      ? `${who} can't hear the room: their link is incomplete. Copy it from Invite and send it again.`
      : `${who} can't hear the room: their links are incomplete. Copy them from Invite and send them again.`;
  }
  const still = recorded ? " They can still record." : "";
  if (reason === "encrypt-failed") {
    // Either way round: their audio to the room, or the room's to them.
    return one
      ? `Live audio or video with ${who} stopped: their browser couldn't encrypt it.${still} Ask them to update it or switch to a current Chrome, Edge, Firefox or Safari.`
      : `Live audio or video with ${who} stopped: their browsers couldn't encrypt it.${still} Ask them to update or switch to a current Chrome, Edge, Firefox or Safari.`;
  }
  return one
    ? `${who} can't hear the room: their browser can't encrypt live audio.${still} Ask them to update it or switch to a current Chrome, Edge, Firefox or Safari.`
    : `${who} can't hear the room: their browsers can't encrypt live audio.${still} Ask them to update or switch to a current Chrome, Edge, Firefox or Safari.`;
}

export const MIC_CHECK_FAILED_COPY =
  "Still no audio: unmute or reconnect your microphone, then Check mic again.";

export const ROOM_ALERT_TEXT: Record<RoomAlertKind, RoomAlertText> = {
  "mic-lost": {
    state: "failed",
    title: "Your mic stopped.",
    action: "Reconnect mic",
  },
  "mic-missing": {
    state: "failed",
    title: "Your mic isn't being recorded.",
    action: "Reconnect mic",
  },
  "no-audio": {
    state: "needs-you",
    title: "No sound is reaching the recorder.",
    action: "Check mic",
  },
  "storage-failed": {
    state: "failed",
    title: "This device couldn't save the recording.",
    action: "Retry recording",
  },
  "saving-failed": {
    state: "failed",
    title: "Saving stopped.",
    action: "Resume saving",
    secondary: "Save a copy",
  },
  "take-incomplete": {
    state: "needs-you",
    title: "Some audio from this take wasn't recorded.",
  },
  recovery: {
    state: "needs-you",
    title: "We found part of your recording.",
    action: "Finish saving",
  },
  "connection-lost": {
    state: "running",
    title:
      "Lost connection to the room. You're still recording on this device.",
  },
  "host-offline": {
    state: "needs-you",
    title: "{name} dropped. You're still recording on this device.",
    nobody: "The host",
  },
  "video-stopped": {
    state: "needs-you",
    title: "Your video stopped recording.",
  },
  "guest-cant-record": {
    state: "unavailable",
    title:
      "{name} can't record on this device, so they can't join the take and you won't hear them.",
    nobody: "A guest",
  },
  "guest-stale-link": {
    state: "needs-you",
    title:
      "A guest can't hear the room: their link is out of date. Copy it from Invite and send it again.",
  },
  "guest-cant-hear": {
    state: "needs-you",
    title: "Someone can't hear the room.",
  },
  "monitor-failed": {
    state: "failed",
    title: "You can't hear the room. Recording is fine.",
    action: "Retry",
  },
  "live-locked": {
    state: "unavailable",
    title: "You can't hear the room on this page. Recording is fine.",
  },
  "room-tone": {
    state: "needs-you",
    title: "Record 1 minute of room tone.",
    action: "Record room tone",
    secondary: "Skip",
  },
  "room-tone-capturing": {
    state: "running",
    title: "Stay quiet",
    action: "End early",
    secondary: "Cancel",
  },
  clipping: {
    state: "needs-you",
    title: "You're clipping. Move back a little.",
  },
  muted: {
    state: "needs-you",
    title: "You're muted.",
  },
  notice: {
    state: "done",
    title: "Done.",
  },
  connecting: {
    state: "running",
    title: "Still connecting…",
    action: "Retry",
  },
  generic: {
    state: "needs-you",
    title: "Something went wrong in the room.",
    action: "Dismiss",
  },
};

export type RoomAlertInput = {
  kind: RoomAlertKind;
  /** A person's name for host-offline and guest-cant-record. Missing or blank reads "The host" or "A guest". */
  name?: string;
  message?: string;
  subject?: string;
  /** No audio only: the last mic check found nothing, so the title says what to try. */
  checkFailed?: boolean;
  /** 0 to 1, drawn as the row's bar: the capturing room-tone take's time used. */
  progress?: number;
  /** Without it the alert shows no action, even when its kind has one. */
  onAction?: () => void;
  actionLabel?: string;
  secondaryLabel?: string;
  /** Keeps the action in place but pressed no more, with this as the reason. */
  actionDisabledReason?: string;
  /** Without it the alert shows no second action, even when its kind has one. */
  onSecondaryAction?: () => void;
};

export function roomAlertKey(alert: {
  kind: string;
  subject?: string;
}): string {
  return alert.subject === undefined
    ? alert.kind
    : `${alert.kind}:${alert.subject}`;
}

function isRoomAlertKind(kind: string): kind is RoomAlertKind {
  return (ROOM_ALERT_PRIORITY as readonly string[]).includes(kind);
}

/** The one sentence an alert prints. */
export function roomAlertTitle({
  kind,
  name,
  message,
  checkFailed,
}: RoomAlertInput): string {
  if (
    kind === "generic" ||
    kind === "connection-lost" ||
    kind === "notice" ||
    kind === "take-incomplete" ||
    kind === "live-locked" ||
    kind === "video-stopped" ||
    kind === "guest-stale-link" ||
    kind === "guest-cant-hear" ||
    kind === "room-tone" ||
    kind === "room-tone-capturing"
  )
    return message?.trim() || ROOM_ALERT_TEXT[kind].title;
  if (kind === "no-audio" && checkFailed)
    return `${ROOM_ALERT_TEXT[kind].title} ${MIC_CHECK_FAILED_COPY}`;
  const subject = name?.trim() || ROOM_ALERT_TEXT[kind].nobody || "";
  // A function replacer keeps "$&" and the like in a name literal.
  return ROOM_ALERT_TEXT[kind].title.replace("{name}", () => subject);
}

/** The one action an alert offers, or undefined when it has none to offer. */
export function roomAlertAction(
  alert: RoomAlertInput,
):
  | { label: string; onAction: () => void; disabledReason?: string }
  | undefined {
  const label = alert.actionLabel ?? ROOM_ALERT_TEXT[alert.kind].action;
  if (!label || !alert.onAction) return undefined;
  return {
    label,
    onAction: alert.onAction,
    disabledReason: alert.actionDisabledReason,
  };
}

/** The second action an alert offers, or undefined when it has none to offer. */
export function roomAlertSecondary(
  alert: RoomAlertInput,
): { label: string; onAction: () => void } | undefined {
  const label = alert.secondaryLabel ?? ROOM_ALERT_TEXT[alert.kind].secondary;
  if (!label || !alert.onSecondaryAction) return undefined;
  return { label, onAction: alert.onSecondaryAction };
}

/**
 * Keeps the first alert of each known kind and subject, orders them by priority and splits
 * off the most urgent. Unknown kinds are dropped, not shown as a guess.
 */
export function sortRoomAlerts<T extends { kind: string; subject?: string }>(
  active: readonly T[],
): { top: T | null; rest: T[] } {
  const seen = new Set<string>();
  const known: T[] = [];
  for (const alert of active) {
    const key = roomAlertKey(alert);
    if (!isRoomAlertKind(alert.kind) || seen.has(key)) continue;
    seen.add(key);
    known.push(alert);
  }
  known.sort(
    (a, b) =>
      ROOM_ALERT_PRIORITY.indexOf(a.kind as RoomAlertKind) -
      ROOM_ALERT_PRIORITY.indexOf(b.kind as RoomAlertKind),
  );
  const [top = null, ...rest] = known;
  return { top, rest };
}
