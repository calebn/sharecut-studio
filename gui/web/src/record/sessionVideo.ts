import { clockText } from "../system/roomPhase";
import type {
  HeldVideo,
  RecordedUntil,
  SessionVideo,
} from "../types/api.generated";
import { participantName } from "./participantName";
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

/** What became of a person's camera video, or the host's `own`, one plain sentence each; empty when there was none. */
export function sessionVideoLines(
  video: SessionVideo | null | undefined,
  own = false,
): string[] {
  if (!video) return [];
  const lines: string[] = [];
  const parts = [
    video.saved_sec > 0 ? `${length(video.saved_sec)} saved` : null,
    video.arriving_sec > 0
      ? `${length(video.arriving_sec)} still to arrive`
      : null,
  ].filter((part) => part !== null);
  if (parts.length > 0) lines.push(`Camera video: ${parts.join(", ")}.`);
  for (const { reason, sec } of video.held) {
    lines.push(HOLD_COPY[reason](`${length(sec)} of camera video`, own));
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
  return lines;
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
