import type { StatusState } from "./statusText";

/** A take that came up short: one-based, and whether none of it was recorded. */
export type ShortTake = { take: number; notRecorded: boolean };

export type RoomPhase =
  | { kind: "waiting"; host?: string }
  /** Whole seconds of the room-tone round left, up to a minute. */
  | { kind: "countdown"; secondsLeft: number }
  /** The first take's "Quiet please" countdown: 3, 2, 1, then null for the hold until the take starts. */
  | { kind: "preroll"; secondsLeft: 1 | 2 | 3 | null }
  /** The Stage bar's badge has no take to name; the pill then reads the clock alone. */
  | { kind: "live"; take?: number; clockSec: number }
  | { kind: "paused"; clockSec: number }
  | {
      kind: "saving";
      savedPeople: number;
      totalPeople: number;
      /** 0 to 100, the viewer's own upload; the pill and dock then read it instead of the people count. */
      percent?: number;
      /** The viewer's own upload stopped: the pill reads failed and Leave is not held. */
      failed?: boolean;
      /** The viewer can recover an unsent part by pressing Finish saving. */
      needsFinish?: boolean;
      /** Connected guests in a stopped room who still need to press Finish saving. */
      needsFinishNames?: readonly string[];
    }
  | { kind: "saved" }
  /** Every upload settled, but a person's take holds no audio. The host's view of the room only. */
  | {
      kind: "incomplete";
      savedPeople: number;
      totalPeople: number;
      /** Who and what, "Ava: nothing recorded, Ben: part missing". */
      problems: string;
    }
  /** A confirmed local gap has no reliable whole-second duration. */
  | { kind: "partly-saved"; take: number; shortTakes?: readonly ShortTake[] }
  /** The host holds part of the take; the mic was off for the rest. Times are whole seconds. */
  | {
      kind: "partly-saved";
      take: number;
      keptSec: number;
      takeSec: number;
      missingSec: number;
      /** Every take that came up short, in order, when more than one did. */
      shortTakes?: readonly ShortTake[];
    }
  /** Nothing of this guest's take reached the project. `take` is one-based. */
  | { kind: "not-recorded"; take: number; shortTakes?: readonly ShortTake[] }
  | { kind: "recording-ended" }
  /** This page's room socket dropped on a live take. Recording goes on. */
  | { kind: "reconnecting"; paused: false; clockSec: number }
  /** This page's room socket dropped on a paused take. */
  | { kind: "reconnecting"; paused: true };

/** A successful transfer cannot restore missing input. Leave pending transfers and failures alone. */
export function withCaptureGaps(
  phase: RoomPhase,
  incompleteTakes?: readonly number[],
): RoomPhase {
  const first = incompleteTakes?.[0];
  if (!incompleteTakes || first === undefined) return phase;
  if (
    phase.kind !== "saved" &&
    phase.kind !== "partly-saved" &&
    phase.kind !== "not-recorded"
  )
    return phase;
  const merged = new Map<number, ShortTake>();
  for (const index of incompleteTakes)
    merged.set(index + 1, { take: index + 1, notRecorded: false });
  if (phase.kind !== "saved") {
    const reported = phase.shortTakes ?? [
      { take: phase.take, notRecorded: phase.kind === "not-recorded" },
    ];
    for (const entry of reported) merged.set(entry.take, entry);
  }
  const result =
    phase.kind === "saved"
      ? { kind: "partly-saved" as const, take: first + 1 }
      : phase;
  return merged.size === 1
    ? result
    : {
        ...result,
        shortTakes: [...merged.values()].sort((a, b) => a.take - b.take),
      };
}

export const RECORDING_ENDED_LABEL = "Recording ended.";

export type Rendering = {
  state: StatusState;
  text: string;
  progress?: number;
  /** The reason behind the text, for the pill's title and accessible name. */
  hint?: string;
};

/** 754 s is "12:34", an hour or more "1:02:03". */
export function clockText(totalSec: number): string {
  const sec = Math.max(0, Math.floor(totalSec));
  const hours = Math.floor(sec / 3600);
  const minutes = Math.floor((sec % 3600) / 60);
  const seconds = String(sec % 60).padStart(2, "0");
  return hours > 0
    ? `${hours}:${String(minutes).padStart(2, "0")}:${seconds}`
    : `${minutes}:${seconds}`;
}

/** "Stay quiet · 0:42": the room-tone round's pill and the capturing take's line. */
export function quietCountdownText(secondsLeft: number): string {
  return `Stay quiet · ${clockText(secondsLeft)}`;
}

/** 0 to 100 as a whole number, or null when the phase carries none. */
export function savingPercent(
  phase: Extract<RoomPhase, { kind: "saving" }>,
): number | null {
  if (phase.percent === undefined || !Number.isFinite(phase.percent)) {
    return null;
  }
  return Math.round(Math.min(100, Math.max(0, phase.percent)));
}

function joinNames(names: readonly string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  if (names.length === 2) return `${names[0]} and ${names[1]}`;
  return `${names.slice(0, -1).join(", ")}, and ${names.at(-1)}`;
}

/** One plain-English line naming which guests need to press Finish saving. */
export function guestFinishActionSentence(
  names: readonly string[],
  options: { still?: boolean } = {},
): string {
  const verb = names.length === 1 ? "needs" : "need";
  const still = options.still ? "still " : "";
  return `${joinNames(names)} ${still}${verb} to press Finish saving`;
}

/** `compact` is the Stage bar's form: the clock alone while live, the word while paused or reconnecting. */
export function roomPillRendering(
  phase: RoomPhase,
  compact = false,
): Rendering {
  switch (phase.kind) {
    case "waiting":
      return {
        state: "not-yet",
        text: phase.host ? `Waiting for ${phase.host} to start` : "Waiting",
      };
    case "countdown":
      return {
        state: "running",
        text: quietCountdownText(phase.secondsLeft),
      };
    case "preroll":
      return {
        state: "running",
        text:
          phase.secondsLeft === null
            ? "Quiet please"
            : `Quiet please · ${phase.secondsLeft}`,
      };
    case "live":
      return {
        state: "live",
        text:
          compact || phase.take === undefined
            ? clockText(phase.clockSec)
            : `${clockText(phase.clockSec)} · Take ${phase.take}`,
      };
    case "paused":
      return {
        state: "not-yet",
        text: compact ? "Paused" : `Paused · ${clockText(phase.clockSec)}`,
      };
    case "saving": {
      if (phase.failed) {
        return { state: "failed", text: "Saving stopped" };
      }
      if (phase.needsFinish) {
        return { state: "needs-you", text: "Finish saving" };
      }
      if (phase.needsFinishNames?.length) {
        const prompt = guestFinishActionSentence(phase.needsFinishNames);
        return compact
          ? {
              state: "needs-you",
              text: "Waiting on Finish saving",
              hint: prompt,
            }
          : { state: "needs-you", text: prompt };
      }
      const percent = savingPercent(phase);
      if (percent !== null) {
        return {
          state: "running",
          text: `Saving · ${percent}%`,
          progress: percent / 100,
        };
      }
      return {
        state: "running",
        text: `Saving · ${phase.savedPeople} of ${phase.totalPeople}`,
        progress: phase.totalPeople ? phase.savedPeople / phase.totalPeople : 0,
      };
    }
    case "saved":
      return { state: "done", text: "Saved" };
    case "incomplete":
      return {
        state: "needs-you",
        text: `Saved ${phase.savedPeople} of ${phase.totalPeople}`,
        hint: phase.problems,
      };
    case "partly-saved":
      return { state: "needs-you", text: "Part missing" };
    case "not-recorded":
      return { state: "failed", text: "Not recorded" };
    case "recording-ended":
      return { state: "not-yet", text: RECORDING_ENDED_LABEL };
    case "reconnecting":
      return {
        state: "offline",
        text: compact
          ? "Reconnecting…"
          : phase.paused
            ? "Paused · Reconnecting…"
            : `${clockText(phase.clockSec)} · Reconnecting…`,
      };
  }
}

/** "1", "1 and 3", "1, 2 and 4": one-based take numbers for a sentence. */
export function takeNumbersText(takes: readonly ShortTake[]): string {
  const numbers = takes.map((entry) => entry.take);
  if (numbers.length < 2) {
    return numbers.join("");
  }
  return `${numbers.slice(0, -1).join(", ")} and ${numbers.at(-1)}`;
}
