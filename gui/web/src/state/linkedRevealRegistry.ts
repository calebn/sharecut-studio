import type { Surface } from "../types/project";
import { handScrollRegistry } from "./handScrollRegistry";
import type { DawStore, LinkedRevealRequest } from "./types";

const SURFACES: readonly Surface[] = ["script", "timeline"];

const PIN: Record<
  Surface,
  "transcriptFollowPlayhead" | "timelineFollowPlayhead"
> = {
  script: "transcriptFollowPlayhead",
  timeline: "timelineFollowPlayhead",
};

type Judged = Pick<
  DawStore,
  | "linkedReveal"
  | "projectEpoch"
  | "stage"
  | "selection"
  | "followingClientId"
  | "isPlaying"
  | "playheadSec"
  | "transcriptFollowPlayhead"
  | "timelineFollowPlayhead"
>;

let seen: Record<Surface, number> = { script: 0, timeline: 0 };
let epoch: number | null = null;

function align(projectEpoch: number): void {
  if (epoch === projectEpoch) return;
  epoch = projectEpoch;
  seen = { script: 0, timeline: 0 };
}

function verdict(
  surface: Surface,
  state: Judged,
  now: number,
): "none" | "drop" | "run" {
  const request = state.linkedReveal;
  if (!request || request.shownOn.includes(surface)) return "none";
  align(state.projectEpoch);
  if (request.revision <= seen[surface]) return "none";
  if (request.stage !== "edit" || state.stage !== "edit") return "drop";
  if (state.followingClientId) return "drop";
  if (request.subject === "selection" && request.selection !== state.selection)
    return "drop";
  if (state.isPlaying && state[PIN[surface]]) return "drop";
  if (!state.isPlaying && state.playheadSec !== request.playheadSec)
    return "drop";
  if (!request.force && handScrollRegistry.recent(surface, now)) return "drop";
  return "run";
}

export const linkedRevealRegistry = {
  take: (
    surface: Surface,
    state: Judged,
    ready: boolean,
    now: number,
  ): LinkedRevealRequest | null => {
    const judged = verdict(surface, state, now);
    const request = state.linkedReveal;
    if (judged === "none" || !request || !ready) return null;
    seen[surface] = request.revision;
    return judged === "run" ? request : null;
  },
  owed: (surface: Surface, state: Judged, now: number) =>
    verdict(surface, state, now) === "run",
  consumed: (request: LinkedRevealRequest, projectEpoch: number) => {
    align(projectEpoch);
    return SURFACES.filter((s) => !request.shownOn.includes(s)).every(
      (s) => request.revision <= seen[s],
    );
  },
  reset: () => {
    seen = { script: 0, timeline: 0 };
    epoch = null;
  },
};
