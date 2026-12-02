import { episodeTransportBlocked } from "./transportSlice";
import type { DawState, DawStore } from "./types";

export const RECORD_NO_PLAYER_REASON = "Record has no player.";
export const FOLLOW_ON_RECORD_REASON = "Leave Record to follow.";

export type TransportAvailability = Readonly<{
  togglePlay: string | undefined;
  stop: string | undefined;
}>;

export function transportAvailability(
  state: Readonly<
    Pick<DawState, "project" | "isPlaying" | "playStartSec"> &
      Pick<DawStore, "stage">
  >,
): TransportAvailability {
  if (episodeTransportBlocked(state)) {
    const reason = RECORD_NO_PLAYER_REASON;
    return { togglePlay: reason, stop: reason };
  }
  if (state.project === null) {
    const reason = "Loading…";
    return { togglePlay: reason, stop: reason };
  }
  if (state.project.tracks.length > 0 || state.isPlaying) {
    return { togglePlay: undefined, stop: undefined };
  }
  const reason = "Import audio to play.";
  return {
    togglePlay: reason,
    stop: state.playStartSec !== null ? undefined : reason,
  };
}
