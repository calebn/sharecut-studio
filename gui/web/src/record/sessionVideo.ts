import { clockText } from "../system/roomPhase";
import type {
  HeldVideo,
  RecordedUntil,
  RefusedVideo,
  SessionVideo,
  UnusedVideo,
} from "../types/api.generated";
import { participantName } from "./participantName";
import { takeNames } from "./takeNames";
import type { RecordSessionSummary } from "./types";

type HoldReason = HeldVideo["reason"];

/** Why camera video that reached the host's side waits, and what the host can do about it. */
const HOLD_COPY = {
  disk_full: (time) =>
    `${time} waits for free space on this computer. Free some up and it continues by itself.`,
  probe_tool_missing: (time) =>
    `${time} can't be checked, because this computer's audio tools are missing. Models in Settings says how to get them.`,
  store_unreachable: (time) =>
    `${time} can't be fetched right now. ShareCut keeps trying.`,
  probe_unreadable: (time) =>
    `${time} can't be read yet. ShareCut keeps trying.`,
  waiting_audio: (time, own) =>
    `${time} goes on the timeline once ${own ? "your" : "their"} audio is there.`,
} as const satisfies Record<HoldReason, (time: string, own: boolean) => string>;

type RefusalReason = RefusedVideo["reason"];

/**
 * Why the upload routes refused video, in the past tense: the fact is what
 * happened when the page last asked. ``what`` is the length, left out where
 * only part of what is missing may have been offered.
 */
const REFUSAL_COPY = {
  host_away: () =>
    "Some camera video hasn't arrived, because your page wasn't in the live room to take it.",
  store_unreachable: () =>
    "Some camera video hasn't arrived, because sending it didn't work.",
  session_full: (what) =>
    `${what} hasn't arrived, because it went over a video limit for this session.`,
  too_large: (what) => `${what} hasn't arrived, because the file is too large.`,
  rejected: (what) => `This computer couldn't accept ${what}.`,
} as const satisfies Record<RefusalReason, (what: string) => string>;

/** Waits that end by themselves or by something the host does here; the others may never end. */
const HOLD_ENDS: Readonly<Record<HoldReason, boolean>> = {
  disk_full: true,
  probe_tool_missing: true,
  store_unreachable: true,
  probe_unreadable: false,
  waiting_audio: false,
};

/** A length of video as a clock; anything shorter than a second still reads as one. */
function length(sec: number): string {
  return clockText(Math.max(1, Math.round(sec)));
}

/** The refused lines, then once what may still happen to that video. */
function refusalLines(
  refused: readonly RefusedVideo[],
  takes: number,
  removed: boolean,
): string[] {
  const line = ({ reason, sec, takes: of }: RefusedVideo) => {
    const from = takes > 1 ? ` from ${takeNames(of)}` : "";
    return REFUSAL_COPY[reason](`${length(sec)} of camera video${from}`);
  };
  const retried = refused.filter((one) => one.may_arrive);
  const kept = refused.filter((one) => !one.may_arrive);
  const lines: string[] = [];
  if (retried.length > 0) {
    lines.push(
      ...retried.map(line),
      removed
        ? "It may still arrive while their page and this room stay open."
        : "It can still arrive while they stay in the room.",
    );
  }
  if (kept.length > 0) {
    lines.push(
      ...kept.map(line),
      "If it is still on their device, they can save a copy and send it to you.",
    );
  }
  return lines;
}

type UnusedKind = UnusedVideo["kind"];

/** Video this computer holds that the project does not use. */
const UNUSED_COPY = {
  not_added: (time) =>
    `${time} is saved on this computer but isn't on the timeline.`,
  discarded: (time) =>
    `${time} from a discarded take is still on this computer.`,
  // Nothing of the host's own was sent: it was recorded on this computer.
  damaged: (time, own) =>
    `A damaged copy of ${time} is still on this computer. It doesn't match what ${own ? "was recorded" : "they sent"}, so it isn't used.`,
  unreadable: (time) =>
    `${time} can't be read as video, so it wasn't added. The file is still on this computer.`,
} as const satisfies Record<UnusedKind, (time: string, own: boolean) => string>;

const UNUSED_KINDS: readonly UnusedKind[] = [
  "not_added",
  "discarded",
  "damaged",
  "unreadable",
];

/** One person's unused segments of one kind, which one line and its actions cover. */
export type UnusedGroup = {
  kind: UnusedKind;
  /** The kind's length as a clock. */
  time: string;
  sizeBytes: number;
  segments: { take_index: number; segment_index: number }[];
  line: string;
};

export function unusedVideoGroups(
  video: SessionVideo | null | undefined,
  { own = false }: { own?: boolean } = {},
): UnusedGroup[] {
  return UNUSED_KINDS.flatMap((kind) => {
    const held = (video?.unused ?? []).filter((one) => one.kind === kind);
    if (held.length === 0) return [];
    const sec = held.reduce((sum, one) => sum + one.sec, 0);
    return [
      {
        kind,
        time: length(sec),
        sizeBytes: held.reduce((sum, one) => sum + one.size_bytes, 0),
        segments: held.map(({ take_index, segment_index }) => ({
          take_index,
          segment_index,
        })),
        line: UNUSED_COPY[kind](`${length(sec)} of camera video`, own),
      },
    ];
  });
}

/** What is saved and what is still coming, with sent and to-send apart in an open room. */
function progressLine(
  video: SessionVideo,
  live: boolean,
  own: boolean,
): string | null {
  const amount = (sec: number, what: string) =>
    sec > 0 ? `${length(sec)} ${what}` : null;
  const parts = [
    amount(video.saved_sec, "saved"),
    ...(live && !own
      ? [
          amount(video.arriving_sec - video.sending_sec, "sent"),
          amount(video.sending_sec, "still to send"),
        ]
      : [
          // Nothing of the host's own is sent: it is on this computer already.
          amount(
            video.arriving_sec,
            own ? "still to go on the timeline" : "still to arrive",
          ),
        ]),
  ].filter((part) => part !== null);
  return parts.length > 0 ? `Camera video: ${parts.join(", ")}.` : null;
}

/**
 * What became of a person's camera video, one plain sentence each; empty when
 * there was none. ``takes`` is how many the session has, ``live`` an open room,
 * ``removed`` someone the host took out of it, ``own`` the host themselves.
 * ``unused`` false leaves out the video the project does not use, for a caller
 * that shows it with its actions.
 */
export function sessionVideoLines(
  video: SessionVideo | null | undefined,
  {
    takes = 1,
    live = false,
    removed = false,
    own = false,
    unused = true,
  }: {
    takes?: number;
    live?: boolean;
    removed?: boolean;
    own?: boolean;
    unused?: boolean;
  } = {},
): string[] {
  if (!video) return [];
  const lines: string[] = [];
  const progress = progressLine(video, live, own);
  if (progress) lines.push(progress);
  if (unused) {
    lines.push(...unusedVideoGroups(video, { own }).map((group) => group.line));
  }
  for (const { reason, sec } of video.held) {
    const time = `${length(sec)} of camera video`;
    // In an open room the free space that is short is the one kept for the recording.
    lines.push(
      live && reason === "disk_full"
        ? `${time} is waiting, to keep space free for your recording. Free up space and it continues by itself.`
        : HOLD_COPY[reason](time, own),
    );
  }
  if (video.not_agreed_sec > 0) {
    lines.push(
      `${length(video.not_agreed_sec)} of camera video was not kept, because it includes time ${own ? "you" : "they"} had not agreed to be recorded.`,
    );
  }
  if (video.unfinished_sec > 0) {
    lines.push(
      `${length(video.unfinished_sec)} of camera video hasn't finished ${own ? "saving" : "uploading"}.`,
    );
  }
  if (video.failed_sec > 0) {
    lines.push(
      `${length(video.failed_sec)} of camera video couldn't be added to the project.`,
    );
  }
  return [...lines, ...refusalLines(video.refused, takes, removed)];
}

/** When someone declined or was removed mid-take: "Stopped being recorded 12:04 into take 2." */
export function recordedUntilLines(
  takes: readonly RecordedUntil[] | undefined,
): string[] {
  return (takes ?? []).map(
    (take) =>
      `Stopped being recorded ${clockText(take.recording_ms / 1000)} into take ${take.take_index + 1}.`,
  );
}

/** Someone the host removed from the room. */
export function removedPersonLabel(
  person: NonNullable<RecordSessionSummary["removed_people"]>[number],
): string {
  return `${removedName(person)} (removed)`;
}

/** The name a sentence about a removed person uses. */
export function removedName(
  person: NonNullable<RecordSessionSummary["removed_people"]>[number],
): string {
  return participantName(person).trim() || "Guest";
}

/** An ended session with camera video that can still come in, a removed person's included. */
export function sessionOwesVideo(session: RecordSessionSummary): boolean {
  return (
    session.state === "ended" &&
    [...session.participants, ...(session.removed_people ?? [])].some(
      ({ video }) =>
        video != null &&
        (video.arriving_sec > 0 ||
          video.held.some((wait) => HOLD_ENDS[wait.reason])),
    )
  );
}
