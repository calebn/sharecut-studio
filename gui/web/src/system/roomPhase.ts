import type { StatusState } from "./statusText";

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
  /** The host holds part of the take; the mic was off for the rest. Times are whole seconds. */
  | {
      kind: "partly-saved";
      take: number;
      keptSec: number;
      takeSec: number;
      missingSec: number;
      /** Every take that came up short, one-based in order, when more than one did. */
      shortTakes?: readonly number[];
    }
  /** Nothing of this guest's take reached the project. `take` is one-based. */
  | { kind: "not-recorded"; take: number; shortTakes?: readonly number[] }
  | { kind: "recording-ended" }
  /** This page's room socket dropped on a live take. Recording goes on. */
  | { kind: "reconnecting"; paused: false; clockSec: number }
  /** This page's room socket dropped on a paused take. */
  | { kind: "reconnecting"; paused: true };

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
      return {
        state: "needs-you",
        text: phase.shortTakes ? "Parts missing" : "Part missing",
      };
    case "not-recorded":
      return {
        state: "failed",
        text: phase.shortTakes ? "Parts missing" : "Not recorded",
      };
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
export function takeNumbersText(takes: readonly number[]): string {
  if (takes.length < 2) {
    return takes.join("");
  }
  return `${takes.slice(0, -1).join(", ")} and ${takes.at(-1)}`;
}
