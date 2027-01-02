import type { ShellBreakpoint } from "../state/types";
import { type NoteItem, noteSnippet, sortNotes } from "./notesRailModel";
import type { PersonData } from "./Person";
import type { RecordFace } from "./RecordButton";
import type { DockSeat, LeaveExit, RecordDockMode } from "./RecordDock";
import type { CantHearReason, RoomAlertInput } from "./roomAlertModel";
import { isGone, isRecorded } from "./roomGone";
import {
  clockText,
  guestFinishActionSentence,
  type RoomPhase,
  savingPercent,
  takeNumbersText,
} from "./roomPhase";
import {
  effectiveLive,
  type RoomConnection,
  type RoomSaving,
  type RoomTileProps,
} from "./roomTileModel";

export type RoomRole = DockSeat;
export type ViewerWidth = "desktop" | "phone" | "phone-landscape";

/** One person in the room as the viewer's client knows them. */
export type RoomPerson = {
  /** The participant's id; keys the tile so two people with one name stay apart. */
  id?: string;
  role: RoomRole;
  person: PersonData;
  /** The viewer's own entry. */
  you?: boolean;
  leavesNoTile?: boolean;
  presence:
    | "live"
    | "joining"
    | "notInTake"
    | "declined"
    | "left"
    | "cantRecord";
  level?: number;
  speaking?: boolean;
  muted?: boolean;
  notWearingHeadphones?: boolean;
  /** The host's view only: their link is out of date (its keys are for another copy of the room), so they can't hear it. */
  staleLink?: boolean;
  /** The host's view only: their page says it can't hear the room, and why (#6557). */
  cantHear?: CantHearReason;
  connection?: RoomConnection;
  clipped?: number;
  alert?: boolean;
  saving?: RoomSaving | null;
};

export type RoomViewInput = {
  role: RoomRole;
  people: RoomPerson[];
  phase: RoomPhase;
  viewerWidth: ViewerWidth;
  /** The viewer's Comments choice. Undefined keeps the role's default. */
  notesOpen?: boolean;
  /** Alerts the caller already knows about. The slot sorts and de-duplicates them. */
  alerts?: RoomAlertInput[];
  /** Whether the host can invite. Without a handler the host gets no Invite slots. */
  invite?: boolean;
  /** How many recorded people the room holds, the host included (4, or 10 through a media server). */
  recordedCap?: number;
  canRecord?: boolean;
  notes?: NoteItem[];
  /** A guest's own work that leaving would cut off. */
  device?: DeviceWork;
};

export type DeviceWork = {
  hostGoneLong?: boolean;
  uploading?: boolean;
  verifying?: boolean;
  /** The keeper is still writing the take. */
  finishing?: boolean;
  capturingTone?: boolean;
  videoLine?: string;
  videoLineSpoken?: boolean;
};

export type NotePeek = {
  author: string;
  text: string;
  time: string | null;
  /** Set once the room has had a second take: the strip names it to a screen reader. */
  take?: number;
};

export type RoomRecord = {
  face: RecordFace;
  disabledReason?: string;
  /** The countdown face's numeral; null in the hold after 1. */
  numeral?: 1 | 2 | 3 | null;
};

type RoomListener = { key: string; person: PersonData; label?: string };

/** A person's tile, or an Invite slot the host can fill. */
type RoomTileEntry =
  | { key: string; kind: "person"; props: RoomTileProps }
  | { key: string; kind: "invite" };

type RoomViewModel = {
  tiles: RoomTileEntry[];
  columns: 1 | 2 | 3 | 4 | 5;
  listeners: RoomListener[];
  dockSeat: DockSeat;
  /** A guest or producer on the portrait phone layout: the peek is their one door to Comments. */
  phoneDock: boolean;
  labelledDock: boolean;
  showComment: boolean;
  railOpen: boolean;
  sheetOpen: boolean;
  notesOpen: boolean;
  peek: NotePeek | null;
  record: RoomRecord | null;
  dock: RecordDockMode;
  alerts: RoomAlertInput[];
};

const LEAVE_DURING_TAKE_REASON = "You can leave after this take.";
const LEAVE_WARNING =
  "Leaving stops recording on this device. Keep this page open so it can reach the host.";
const LEAVE_WARNING_SHORT =
  "Leaving stops recording here. Keep this page open to send it.";
const LEAVE_WHILE_SAVING_REASON = "Your recording is still saving";
const LEAVE_WHILE_FINISHING_REASON = "Your recording is still finishing";
const LEAVE_DURING_TONE_REASON = "Finish or cancel the room tone first";
export const SAVED_DOCK_LINE = "Saved to project. You can close this page.";

export const isPhoneWidth = (width: ViewerWidth) => width !== "desktop";

/**
 * The room's width class for a viewer: only the phone shell takes a phone room, and
 * a landscape phone takes the right-edge dock layout. Guest and host share this.
 */
export function roomViewerWidth(
  shell: ShellBreakpoint,
  landscape: boolean,
): ViewerWidth {
  if (shell !== "phone") {
    return "desktop";
  }
  return landscape ? "phone-landscape" : "phone";
}

/** A room browser to browser holds four recorded people, the host included. */
const RECORDED_CAP = 4;

export { isGone, isRecorded };

/** The id when the caller has one; otherwise role and name, which collide for two guests called "Guest". */
const personKey = (entry: RoomPerson) =>
  entry.id ?? `${entry.role}-${entry.person.name}`;

/** The viewer's own tile leads the grid. */
function ownFirst(people: RoomPerson[]): RoomPerson[] {
  return [
    ...people.filter((person) => person.you),
    ...people.filter((person) => !person.you),
  ];
}

/**
 * The person tile's props. A live person goes through effectiveLive, so the
 * ring and the speaking flag match what the tile itself would draw.
 */
export function tileProps(
  entry: RoomPerson,
  numeral?: 1 | 2 | 3,
): RoomTileProps {
  const host = entry.role === "host";
  if (entry.presence !== "live") {
    return { presence: entry.presence, person: entry.person, host, numeral };
  }
  const flags = {
    presence: "live" as const,
    person: entry.person,
    host,
    level: entry.level,
    speaking: entry.speaking,
    muted: entry.muted,
    notWearingHeadphones: entry.notWearingHeadphones,
    staleLink: entry.staleLink,
    cantHear: entry.cantHear,
    connection: entry.connection,
    listener: entry.role === "producer",
    clipped: entry.clipped,
    alert: entry.alert,
    isMe: entry.you,
    saving: entry.saving,
    numeral,
  };
  const { level, speaking } = effectiveLive(flags);
  return { ...flags, level, speaking };
}

/**
 * Host-offline is the guest's alert: the host has left, or their connection
 * dropped while they are on air. Only a guest's view shows it, and only while a
 * take is live, paused or reconnecting: outside a take nothing is being
 * recorded here, and the host's tile already reads Left. A producer's room has
 * no recording of its own to fall back on.
 */
function hostOffline(people: RoomPerson[], phase: RoomPhase): RoomAlertInput[] {
  if (
    phase.kind !== "live" &&
    phase.kind !== "paused" &&
    phase.kind !== "reconnecting"
  ) {
    return [];
  }
  const host = people.find((person) => person.role === "host");
  if (!host) return [];
  const dropped =
    host.presence === "left" ||
    (host.presence === "live" && host.connection === "lost");
  return dropped ? [{ kind: "host-offline", name: host.person.name }] : [];
}

function guestsCantRecord(people: RoomPerson[]): RoomAlertInput[] {
  return people
    .filter((person) => person.presence === "cantRecord")
    .map((person) => ({
      kind: "guest-cant-record" as const,
      name: person.person.name,
      subject: personKey(person),
    }));
}

export function notePeek(notes: readonly NoteItem[]): NotePeek | null {
  const latest = sortNotes(notes).at(-1);
  if (!latest) return null;
  return {
    author: latest.author.name,
    text: noteSnippet(latest),
    time: latest.time,
    ...(latest.take === undefined ? {} : { take: latest.take }),
  };
}

function hostRecord(phase: RoomPhase): RoomRecord {
  if (phase.kind === "preroll") {
    return { face: "countdown", numeral: phase.secondsLeft };
  }
  if (phase.kind === "live") return { face: "live" };
  if (phase.kind === "paused") return { face: "paused" };
  if (phase.kind === "reconnecting") {
    return { face: "idle", disabledReason: "Reconnecting" };
  }
  return { face: "idle" };
}

function savingLine(phase: Extract<RoomPhase, { kind: "saving" }>): string {
  if (phase.needsFinishNames?.length) {
    return `Saving · ${phase.savedPeople} of ${phase.totalPeople} · ${guestFinishActionSentence(phase.needsFinishNames)}`;
  }
  const percent = savingPercent(phase);
  return percent === null
    ? `Saving · ${phase.savedPeople} of ${phase.totalPeople} · keep this page open`
    : savingPercentLine(percent);
}

export function savingPercentLine(percent: number): string {
  return `Saving · ${percent}% · keep this page open`;
}

function guestExit(
  phase: RoomPhase,
  device: DeviceWork,
  viewerWidth: ViewerWidth,
): LeaveExit {
  const onAir =
    phase.kind === "live" ||
    phase.kind === "paused" ||
    phase.kind === "reconnecting";
  if (onAir && !device.hostGoneLong) {
    return { leaveHeld: LEAVE_DURING_TAKE_REASON };
  }
  if (device.finishing && !onAir) {
    return { leaveHeld: LEAVE_WHILE_FINISHING_REASON };
  }
  if (
    (device.uploading || device.verifying) &&
    phase.kind === "saving" &&
    !phase.failed &&
    !phase.needsFinish
  ) {
    return { leaveHeld: LEAVE_WHILE_SAVING_REASON };
  }
  if (device.capturingTone) return { leaveHeld: LEAVE_DURING_TONE_REASON };
  if (!onAir) return {};
  return isPhoneWidth(viewerWidth)
    ? { leaveWarning: LEAVE_WARNING_SHORT, leaveConfirm: true }
    : { leaveWarning: LEAVE_WARNING };
}

function roomDock(
  role: RoomRole,
  host: string,
  phase: RoomPhase,
  device: DeviceWork,
  viewerWidth: ViewerWidth,
): RecordDockMode {
  const saving =
    phase.kind === "saving" && !phase.failed && !phase.needsFinish
      ? phase
      : null;
  if (role !== "guest") {
    return saving
      ? { kind: "status", text: savingLine(saving) }
      : { kind: "controls" };
  }
  const exit = guestExit(phase, device, viewerWidth);
  if (device.videoLine) {
    return {
      kind: "status",
      text: device.videoLine,
      spoken: device.videoLineSpoken,
      ...exit,
    };
  }
  if (saving) {
    return { kind: "status", text: savingLine(saving), ...exit };
  }
  if (phase.kind === "saved") {
    return { kind: "done", text: SAVED_DOCK_LINE, ...exit };
  }
  const lost = lostTakeDockLine(phase, host);
  if (lost) {
    return { kind: "done", text: lost, ...exit };
  }
  return { kind: "controls", ...exit };
}

/**
 * The guest dock's line for a take that came up short, or null. The guest
 * room speaks it through its own polite region, which is mounted before the
 * line arrives; a region that mounts with its text is often not announced.
 */
export function lostTakeDockLine(
  phase: RoomPhase,
  hostName: string,
): string | null {
  const host = hostName || "the host";
  if (
    (phase.kind === "partly-saved" || phase.kind === "not-recorded") &&
    phase.shortTakes
  ) {
    const takes = takeNumbersText(phase.shortTakes);
    return phase.shortTakes.every((entry) => entry.notRecorded)
      ? `Takes ${takes} weren't recorded on this device. Let ${host} know.`
      : `Some of your recording is missing from takes ${takes}. Let ${host} know.`;
  }
  if (phase.kind === "partly-saved") {
    if (!("keptSec" in phase))
      return `Let ${host} know about the gap in take ${phase.take}.`;
    return `Part of take ${phase.take} is missing. ${clockText(phase.keptSec)} of ${clockText(phase.takeSec)} is saved to the project. Let ${host} know.`;
  }
  if (phase.kind === "not-recorded") {
    return `Take ${phase.take} wasn't recorded on this device. Let ${host} know.`;
  }
  return null;
}

/** The producer link holds a handful of sockets; a count past this is not one the server sent. */
export const LOOKING_IN_MAX = 99;

/** A snapshot's `watchers` crosses the wire unchecked: only 1 to `LOOKING_IN_MAX` counts. */
export function lookingInCount(raw: unknown): number {
  return typeof raw === "number" &&
    Number.isInteger(raw) &&
    raw >= 1 &&
    raw <= LOOKING_IN_MAX
    ? raw
    : 0;
}

/** The line for people looking in through the producer link, or null for nobody. */
export function lookingInLine(count: number): string | null {
  const people = lookingInCount(count);
  if (people === 0) return null;
  return people === 1
    ? "Someone with the producer link is looking in"
    : `${people} people with the producer link are looking in`;
}

export function gridColumns(
  viewerWidth: ViewerWidth,
  tiles: number,
): 1 | 2 | 3 | 4 | 5 {
  if (viewerWidth === "desktop") {
    // A media server room holds up to 10: 3 across from 5 tiles, 4 across from 10.
    return tiles > 9 ? 4 : tiles > 4 ? 3 : tiles > 1 ? 2 : 1;
  }
  if (viewerWidth === "phone-landscape") {
    // One row up to 4, then two rows: 5 across holds a media server room's 10.
    return tiles > 8 ? 5 : (Math.min(4, Math.max(1, tiles)) as 1 | 2 | 3 | 4);
  }
  return 2;
}

export function roomViewModel(input: RoomViewInput): RoomViewModel {
  const { role, people, phase, viewerWidth } = input;

  const hostInvites = role === "host" && input.invite !== false;
  const recorded = people.filter(
    (person) =>
      isRecorded(person) &&
      !(hostInvites && isGone(person, phase)) &&
      !person.leavesNoTile,
  );
  // The host leads with their own tile everywhere; a guest only on the phone.
  const ordered =
    role === "host" || isPhoneWidth(viewerWidth)
      ? ownFirst(recorded)
      : recorded;
  // The countdown's numeral sits over every tile, the viewer's own included.
  const numeral =
    phase.kind === "preroll" && phase.secondsLeft !== null
      ? phase.secondsLeft
      : undefined;
  const tiles: RoomTileEntry[] = ordered.map((entry) => ({
    key: personKey(entry),
    kind: "person",
    props: tileProps(entry, numeral),
  }));
  if (hostInvites) {
    const open = Math.max(
      0,
      (input.recordedCap ?? RECORDED_CAP) - tiles.length,
    );
    for (let slot = 1; slot <= open; slot += 1) {
      tiles.push({ key: `invite-${slot}`, kind: "invite" });
    }
  }

  const listeners = people
    .filter(
      (person) =>
        person.role === "producer" &&
        (person.you || person.presence === "live"),
    )
    .map((person) => ({
      key: personKey(person),
      person: person.person,
      label: person.you ? "You" : undefined,
    }));

  const desktop = viewerWidth === "desktop";
  const railOpen = desktop && (input.notesOpen ?? role === "producer");
  const sheetOpen = !desktop && (input.notesOpen ?? false);
  const peek =
    viewerWidth === "phone" ||
    (viewerWidth === "phone-landscape" && role === "host")
      ? notePeek(input.notes ?? [])
      : null;
  const columns = gridColumns(viewerWidth, tiles.length);

  const derived =
    role === "guest"
      ? hostOffline(people, phase)
      : role === "host"
        ? guestsCantRecord(people)
        : [];
  return {
    tiles,
    columns,
    listeners,
    dockSeat: role,
    phoneDock: viewerWidth === "phone" && role !== "host",
    labelledDock: viewerWidth === "phone",
    showComment:
      phase.kind === "live" ||
      phase.kind === "paused" ||
      phase.kind === "reconnecting",
    railOpen,
    sheetOpen,
    notesOpen: railOpen || sheetOpen,
    peek,
    record:
      role === "host" && input.canRecord === true ? hostRecord(phase) : null,
    dock: roomDock(
      role,
      people.find((person) => person.role === "host")?.person.name ??
        "the host",
      phase,
      input.device ?? {},
      viewerWidth,
    ),
    alerts: [...derived, ...(input.alerts ?? [])],
  };
}
