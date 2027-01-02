import type { CoverProps } from "../system/Cover";
import { RECORDING_ENDED_LABEL, type RoomPhase } from "../system/roomPhase";

const PHASE_TAB: Record<RoomPhase["kind"], string> = {
  waiting: "Waiting",
  countdown: "Stay quiet",
  preroll: "Quiet please",
  live: "Recording",
  paused: "Paused",
  saving: "Saving to project…",
  saved: "Saved to project",
  incomplete: "A take is missing",
  "partly-saved": "Part of take missing",
  "not-recorded": "Take not recorded",
  "recording-ended": RECORDING_ENDED_LABEL,
  reconnecting: "Reconnecting…",
};

/** The /rec tab title. A shown cover supplies its own title. */
export function guestTabTitle(input: {
  cover: CoverProps | null;
  bootstrapped: boolean;
  seat: "guest" | "producer";
  /** What the viewer is doing about the room, as the sheet and the scrim show it. */
  stance: "joining" | "declined" | "in";
  phase: RoomPhase;
  episode: string;
}): string {
  const { cover, bootstrapped, seat, stance, phase, episode } = input;
  const state = cover
    ? cover.title
    : !bootstrapped
      ? "Joining the room"
      : stance === "joining"
        ? seat === "producer"
          ? "Join to listen"
          : "Join the room"
        : stance === "declined"
          ? seat === "producer"
            ? "Not in the room"
            : "Not being recorded"
          : phase.kind === "saving" && phase.failed
            ? "Saving stopped"
            : phase.kind === "saving" && phase.needsFinish
              ? "Finish saving"
              : (phase.kind === "partly-saved" ||
                    phase.kind === "not-recorded") &&
                  phase.shortTakes
                ? phase.shortTakes.every((entry) => entry.notRecorded)
                  ? "Takes not recorded"
                  : "Some recording missing"
                : PHASE_TAB[phase.kind];
  return `${state} | ${episode.trim() || "ShareCut Studio"}`;
}
