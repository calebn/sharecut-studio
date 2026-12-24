import type { PointerKind } from "../state/types";
import type { PersonData } from "./Person";
import type { RoomPhase } from "./roomPhase";
import { lookingInLine, type RoomRole } from "./roomViewModel";
import type { StatusRowState } from "./StatusRow";

/** Where the microphone is, from the first look to a working input. */
export type JoinMic =
  | { status: "idle" }
  | {
      status: "prompting";
      slow?: boolean;
    }
  | { status: "denied" }
  | {
      status: "lost";
      /** Why, in the caller's words: "Microphone disconnected." */
      detail?: string;
      /** The inputs to pick from, kept so a failing pick can be changed. */
      devices?: JoinInput[];
      /** The failing pick's id. */
      inputId?: string;
      /** A take is running, so the input cannot change now. */
      inputLocked?: boolean;
    }
  | {
      status: "ready";
      /** The input's name, as the browser reports it. */
      input: string;
      /** 0 to 1, the self level during the check. */
      level: number;
      /** A clip in the last 2 s. */
      clipped?: boolean;
      /** The inputs to pick from; the chip shows for one or more. */
      devices?: JoinInput[];
      /** The picked input's id; empty is the default input. */
      inputId?: string;
      /** A take is running, so the input cannot change now. */
      inputLocked?: boolean;
      /** The picked input is opening; the menu stays so focus is not lost. */
      switching?: boolean;
    };

export type JoinInput = { id: string; label: string };

export type JoinStep = "storage" | "name" | "mic" | "headphones";

export type JoinMicAction = "allow" | "how-to" | "retry";

/** What keeps the sheet from joining before any row: the device cannot keep a recording. */
export type JoinBlocker = {
  text: string;
  /** Absent while the check is still running. */
  action?: { label: string; name?: string };
  unavailable?: boolean;
  seenBy?: string;
};

/** A row's control. `busy` holds its place, disabled, while the browser asks. */
export type JoinRowAction = {
  label: string;
  name: string;
  kind: JoinMicAction | "blocker";
  busy?: boolean;
};

export type JoinRow = {
  key: JoinStep;
  state: StatusRowState;
  title: string;
  detail?: string;
  /** 0 to 1, a bar under a running row (the room-tone take's time used). */
  progress?: number;
  action?: JoinRowAction;
};

export type JoinNote = { tone: "warning"; text: string };

/** `required`: headphones must be on to join. `choice`: either answer joins. */
export type HeadphonesRule = "required" | "choice";

/** What the guest said about headphones; `unset` until they press. */
export type HeadphonesChoice = "unset" | "on" | "off";

type JoinGuestInput = {
  name: string;
  mic: JoinMic;
  headphones: HeadphonesChoice;
  headphonesRule: HeadphonesRule;
  /** The device is short on space. */
  lowStorage?: boolean;
  /** Lines the caller adds to the mic row, such as a missing saved input. */
  micNotes?: string[];
  /** Becomes the first unmet reason, before the name. */
  blocker?: JoinBlocker;
  joining?: boolean;
};

export type JoinPrimary = {
  label: string;
  /** What is missing, first row first. Absent when the button works or is busy. */
  reason: string | null;
  busy: boolean;
};

export type JoinGuestModel = {
  /** The blocker row first when there is one, then name, mic and headphones. */
  rows: JoinRow[];
  /** The mic row's lines under the meter: the caller's, too loud, low space. */
  micNotes: JoinNote[];
  headphonesNote: JoinNote | null;
  /** The first row still to do, so a ready sheet has none. */
  next: JoinStep | null;
  ready: boolean;
  primary: JoinPrimary;
};

export type JoinProducerModel = {
  row: JoinRow;
  next: JoinStep | null;
  ready: boolean;
  primary: JoinPrimary;
};

export const JOIN_TEXT = {
  guestPrimary: "Join and record",
  producerPrimary: "Join to listen",
  joining: "Joining…",
  producerSlow: "Still connecting to the room. Choose Not now to stop trying.",
  decline: "Not now",
  producerLine: "You'll listen and comment. You won't be recorded.",
  producerSeen: "The room can see that someone is looking in.",
  headphones: "I'm wearing headphones",
  notWearingHeadphones: "I'm not wearing headphones",
  wearingShort: "Wearing",
  notWearingShort: "Not wearing",
  headphonesGroup: "Wearing headphones",
  noHeadphonesNote:
    "Others may hear their own echo and be heard in your recording. Keep your volume low.",
  tooLoud: "Too loud. Move back a little.",
  defaultInput: "Default",
  inputLocked: "Can't change while a take is running.",
  switching: "Wait for your microphone first",
  lowStorage: "Low space on this device. Close other tabs.",
  micStillWaiting: "Still waiting. Check your browser's permission prompt.",
} as const;

const REASON: Record<JoinStep, string> = {
  storage: "Fix storage first",
  name: "Add your name first",
  mic: "Allow your microphone first",
  headphones: "Put on headphones first",
};

export const HEADPHONES_CHOICE_REASON =
  "Say if you're wearing headphones first";

const MIC_REASON: Record<Exclude<JoinMic["status"], "ready">, string> = {
  idle: REASON.mic,
  prompting: "Answer your browser first",
  denied: "Unblock your microphone first",
  lost: "Reconnect your microphone first",
};

const STORAGE_PENDING_REASON = "Wait for the storage check first";
const STORAGE_UNAVAILABLE_REASON = "This browser can't record";

export const STORAGE_BLOCKED_TEXT = {
  title: `${STORAGE_UNAVAILABLE_REASON}.`,
  line: "Guests join by recording on their own device, so you can't join from this browser and the room won't hear you.",
  declined: "This browser can't record, so you can't join the take.",
  live: "This take is running without you. This browser can't record.",
  label: "Can't record on this device",
} as const;

/** "Maya Okafor" reads "Maya" in a sentence. */
function firstName(name: string): string {
  return name.trim().split(/\s+/)[0] ?? "";
}

function nameList(names: string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  if (names.length <= 3) {
    return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
  }
  const rest = names.length - 2;
  return `${names.slice(0, 2).join(", ")} and ${rest} others`;
}

type HereName = { person: PersonData; given?: string };

function clashes(names: string[], index: number): boolean {
  const name = names[index]?.toLowerCase();
  return names.some(
    (other, at) => at !== index && other.toLowerCase() === name,
  );
}

function withInitial(name: string): string {
  const [first = "", ...rest] = name.trim().split(/\s+/);
  const last = rest.at(-1);
  if (!last) return first;
  const initial = last.match(/^\p{L}/u)?.[0];
  return initial ? `${first} ${initial.toUpperCase()}.` : name.trim();
}

function shortNames(here: HereName[]): string[] {
  const first = here.map((entry) =>
    firstName(entry.given ?? entry.person.name),
  );
  const initialed = here.map((entry, index) =>
    clashes(first, index)
      ? withInitial(entry.given ?? entry.person.name)
      : (first[index] ?? ""),
  );
  return here.map((entry, index) =>
    clashes(initialed, index) ? entry.person.name : (initialed[index] ?? ""),
  );
}

/** The sheet's title: who is already in the room. */
export function joinHeadline(here: HereName[]): string {
  const names = shortNames(here).filter((name) => name !== "");
  if (names.length === 0) return "Join the room";
  return `${nameList(names)} ${names.length === 1 ? "is" : "are"} here`;
}

/** "Rosa is listening and won't be recorded", for the Details disclosure. */
export function listenersLine(
  here: (HereName & { role: RoomRole })[],
  lookingIn = 0,
): string | null {
  const short = shortNames(here);
  const names = short.filter(
    (name, index) => name !== "" && here[index]?.role === "producer",
  );
  const listening =
    names.length === 0
      ? null
      : `${nameList(names)} ${names.length === 1 ? "is" : "are"} listening and won't be recorded`;
  const looking = lookingInLine(lookingIn);
  if (looking === null) return listening;
  const cannotHear = `${looking}. They can see the room but can't hear it.`;
  return listening === null ? cannotHear : `${listening}. ${cannotHear}`;
}

/** The host's first name, or "the host" when the room has not named one. */
function hostName(host: string): string {
  return firstName(host) || "the host";
}

const possessive = (name: string) => `${name}'s`;

export function storageSeenLine(seenBy: string | undefined): string | null {
  if (seenBy === undefined) return null;
  return `${firstName(seenBy) || "The host"} can see that this browser can't record.`;
}

export function consentLine(host: string, videoCapable = false): string {
  const owner = possessive(hostName(host));
  if (videoCapable) {
    return `Your audio and camera (when on) are recorded in full quality on this device. It saves to ${owner} project when the take ends, and you can stay audio-only or turn your camera off at any time.`;
  }
  return `You'll be recorded in full quality on this device. It saves to ${owner} project when the take ends.`;
}

/**
 * In a media server room (#6557), for the Details disclosure: live media goes
 * through the server encrypted end to end (`LIVE_E2EE_ON`), so it can't see
 * or hear it.
 */
export function mediaServerLine(host: string, videoCapable = false): string {
  const server = `Cloudflare, the media server ${possessive(hostName(host))} room uses`;
  const live = videoCapable
    ? `the room's live audio and video go through ${server}. They're encrypted end to end, so Cloudflare can't see or hear them`
    : `the room's live audio goes through ${server}. It's encrypted end to end, so Cloudflare can't hear it`;
  return `While you're in the room, ${live}. Your full-quality recording never goes through the media server.`;
}

/**
 * Why this page won't hear a room whose live media is end-to-end encrypted
 * (#6557): the link it was opened from has no keys, or this browser can't
 * encrypt. Known before Join, from the room's bootstrap and the link.
 */
export type JoinLiveLock = "no-link-keys" | "unsupported";

/**
 * The line before Join that says so. A guest can still record; a producer
 * isn't recorded, so theirs leaves that out. The link comes first: a new
 * browser wouldn't help a link without keys.
 */
export function liveLockLine(
  lock: JoinLiveLock,
  seat: "guest" | "producer",
): string {
  const record = seat === "guest" ? " You can still record." : "";
  if (lock === "no-link-keys") {
    return `This link is incomplete, so you won't hear the room.${record} Ask the host for the link again.`;
  }
  return `You won't hear the room in this browser.${record} To hear it, update this browser or switch to a current Chrome, Edge, Firefox or Safari.`;
}

export type JoinTake = "recording" | "paused";

export function lateTakeLine(host: string, take: JoinTake): string {
  if (take === "paused") {
    return "The take is paused. You'll be recorded when it resumes.";
  }
  const owner = hostName(host);
  return `${owner.charAt(0).toUpperCase()}${owner.slice(1)} is already recording. You'll be recorded from the moment you join.`;
}

function recordingStarts(owner: string, take?: JoinTake): string {
  if (take === "recording") {
    return "Recording starts when you join and stops when the take ends.";
  }
  if (take === "paused") {
    return `Recording starts when ${owner} resumes the take and stops when the take ends.`;
  }
  return `Recording starts when ${owner} starts a take and stops when the take ends.`;
}

export function consentDetails(
  host: string,
  videoCapable = false,
  take?: JoinTake,
): string {
  const owner = hostName(host);
  const starts = recordingStarts(owner, take);
  if (videoCapable) {
    return `${starts} Your audio and camera video (when your camera is on) are saved on this device first, then sent to ${possessive(owner)} project. You can stay audio-only or turn your camera off at any time. Joining means you agree to be recorded.`;
  }
  return `${starts} Your audio is saved on this device first, then sent to ${possessive(owner)} project. Joining means you agree to be recorded.`;
}

/**
 * Where the sheet puts focus: on open, on Enter in the name field, and when a
 * waited-on row resolves. There is no Close variant, and `primary` exists only
 * when the primary is enabled (a disabled button cannot take focus).
 */
export type JoinFocus =
  | { kind: "name-field" }
  | { kind: "row"; step: JoinStep }
  | { kind: "primary" };

export function joinFocus(
  next: JoinStep | null,
  pointer: PointerKind,
): JoinFocus {
  if (next === null) return { kind: "primary" };
  if (next === "name" && pointer === "fine") return { kind: "name-field" };
  return { kind: "row", step: next };
}

function nameRow(name: string): JoinRow {
  return {
    key: "name",
    state: name.trim() === "" ? "queued" : "done",
    title: "Your name",
  };
}

export const MIC_ROW_TITLE = "Microphone";

export function micRow(mic: JoinMic): JoinRow {
  switch (mic.status) {
    case "idle":
      return {
        key: "mic",
        state: "queued",
        title: MIC_ROW_TITLE,
        action: {
          label: "Allow microphone",
          name: "Allow microphone",
          kind: "allow",
        },
      };
    case "prompting":
      if (mic.slow) {
        return {
          key: "mic",
          state: "needs-you",
          title: MIC_ROW_TITLE,
          detail: JOIN_TEXT.micStillWaiting,
          action: { label: "Retry", name: "Retry microphone", kind: "retry" },
        };
      }
      return {
        key: "mic",
        state: "running",
        title: MIC_ROW_TITLE,
        detail: "Waiting for your browser…",
        action: {
          label: "Allow microphone",
          name: "Allow microphone",
          kind: "allow",
          busy: true,
        },
      };
    case "denied":
      return {
        key: "mic",
        state: "needs-you",
        title: "Microphone blocked",
        action: {
          label: "How to allow",
          name: "How to allow the microphone",
          kind: "how-to",
        },
      };
    case "lost":
      return {
        key: "mic",
        state: "failed",
        title: "Your microphone isn't available.",
        detail: mic.detail,
        action: { label: "Retry", name: "Retry microphone", kind: "retry" },
      };
    case "ready":
      return {
        key: "mic",
        state: mic.switching ? "running" : "done",
        title: MIC_ROW_TITLE,
        detail: mic.input,
      };
  }
}

function storageRow(blocker: JoinBlocker): JoinRow {
  const { action } = blocker;
  return {
    key: "storage",
    state: blocker.unavailable ? "unavailable" : action ? "failed" : "running",
    title: blocker.unavailable ? STORAGE_BLOCKED_TEXT.title : "Storage",
    detail: blocker.text,
    action: action
      ? {
          label: action.label,
          name: action.name ?? action.label,
          kind: "blocker",
        }
      : undefined,
  };
}

export function headphonesRow(
  choice: HeadphonesChoice,
  rule: HeadphonesRule,
): JoinRow {
  const answered = choice === "on" || (rule === "choice" && choice === "off");
  return {
    key: "headphones",
    state: answered ? "done" : "queued",
    title: "Headphones",
  };
}

export function headphonesNoteFor(
  choice: HeadphonesChoice,
  rule: HeadphonesRule,
): JoinNote | null {
  return rule === "choice" && choice === "off"
    ? { tone: "warning", text: JOIN_TEXT.noHeadphonesNote }
    : null;
}

function primaryFor(
  label: string,
  reason: string | null,
  joining: boolean,
): JoinPrimary {
  if (joining) return { label: JOIN_TEXT.joining, reason: null, busy: true };
  return { label, reason, busy: false };
}

/** The mic row's lines under the meter: the caller's, then too loud. */
export function micNoteList(mic: JoinMic, extra: string[] = []): JoinNote[] {
  const notes: JoinNote[] = extra.map((text) => ({ tone: "warning", text }));
  if (mic.status === "ready" && mic.clipped) {
    notes.push({ tone: "warning", text: JOIN_TEXT.tooLoud });
  }
  return notes;
}

export function joinGuestModel(input: JoinGuestInput): JoinGuestModel {
  const rows = [
    ...(input.blocker ? [storageRow(input.blocker)] : []),
    nameRow(input.name),
    micRow(input.mic),
    headphonesRow(input.headphones, input.headphonesRule),
  ];
  const next = rows.find((row) => row.state !== "done")?.key ?? null;
  const reason =
    next === null
      ? null
      : next === "storage"
        ? input.blocker?.unavailable
          ? STORAGE_UNAVAILABLE_REASON
          : input.blocker?.action
            ? REASON.storage
            : STORAGE_PENDING_REASON
        : next === "mic" && input.mic.status !== "ready"
          ? MIC_REASON[input.mic.status]
          : next === "mic" &&
              input.mic.status === "ready" &&
              input.mic.switching
            ? JOIN_TEXT.switching
            : next === "headphones" && input.headphonesRule === "choice"
              ? HEADPHONES_CHOICE_REASON
              : REASON[next];
  const micNotes = micNoteList(input.mic, input.micNotes);
  if (input.lowStorage) {
    micNotes.push({ tone: "warning", text: JOIN_TEXT.lowStorage });
  }
  return {
    rows,
    micNotes,
    headphonesNote: headphonesNoteFor(input.headphones, input.headphonesRule),
    next,
    ready: next === null,
    primary: primaryFor(JOIN_TEXT.guestPrimary, reason, Boolean(input.joining)),
  };
}

export function joinProducerModel(input: {
  name: string;
  joining?: boolean;
}): JoinProducerModel {
  const row = nameRow(input.name);
  const next = row.state === "done" ? null : "name";
  return {
    row,
    next,
    ready: next === null,
    primary: primaryFor(
      JOIN_TEXT.producerPrimary,
      next === null ? null : REASON[next],
      Boolean(input.joining),
    ),
  };
}

/** The Declined state: tiles dim, a peek bar offers the seat's way back in. */
export const DECLINED_TEXT = {
  guest: {
    line: "You're not being recorded.",
    join: "Join recording",
    label: "Not being recorded",
    glyph: "mic-off",
    wait: "You can join after this take.",
    reconnecting: "You can join once the room reconnects.",
  },
  producer: {
    line: "You're not in the room yet. You won't be recorded.",
    join: JOIN_TEXT.producerPrimary,
    label: "Not in the room",
    glyph: "headphones",
  },
} as const;

export type DeclinedSeat = keyof typeof DECLINED_TEXT;

type DeclinedPeek = { disabledReason: string | null };

/**
 * A guest's Join recording works only while the room waits for a take: not
 * through the countdown, a live or paused take, saving, saved or a reconnect.
 * A producer adds nothing to a take, so Join to listen is never held.
 */
export function declinedPeek(
  phase: RoomPhase,
  seat: DeclinedSeat,
): DeclinedPeek {
  if (seat === "producer") {
    return { disabledReason: null };
  }
  switch (phase.kind) {
    case "waiting":
      return { disabledReason: null };
    case "reconnecting":
      return { disabledReason: DECLINED_TEXT.guest.reconnecting };
    default:
      return { disabledReason: DECLINED_TEXT.guest.wait };
  }
}
