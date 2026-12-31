import type { SessionState } from "../types/session";
import type { DawState } from "./types";

type Hearing = Pick<
  DawState,
  "auditionMode" | "editedAudition" | "viewerMute" | "soloTracks"
>;

export interface AgentAudition {
  /** What the person listened to, which comes back when the play is over. */
  before: Hearing;
  during: Hearing;
  untilSec: number;
}

const HEARING = [
  "auditionMode",
  "editedAudition",
  "viewerMute",
  "soloTracks",
] as const;

/** The patch that puts the person's own listening back, but for what they changed since. */
export function endAgentAuditionPatch(s: DawState): Partial<DawState> {
  const held = s.agentAudition;
  if (!held) return {};
  const back = HEARING.filter((key) => s[key] === held.during[key]);
  return {
    agentAudition: null,
    ...Object.fromEntries(back.map((key) => [key, held.before[key]])),
  };
}

/** What the person themselves chose to listen to, without an agent's play on top. */
export function ownHearing(s: DawState): Hearing {
  const own = { ...s, ...endAgentAuditionPatch(s) };
  return {
    auditionMode: own.auditionMode,
    editedAudition: own.editedAudition,
    viewerMute: own.viewerMute,
    soloTracks: own.soloTracks,
  };
}

/** Over once it stops or ends, and when the person plays something else. */
export function agentAuditionIsOver(s: DawState): boolean {
  return (
    s.agentAudition !== null &&
    (!s.isPlaying ||
      s.sourcePreview !== null ||
      s.playUntilSec !== s.agentAudition.untilSec)
  );
}

const chosen = (map: Record<string, boolean>) =>
  Object.keys(map)
    .filter((id) => map[id])
    .sort()
    .join("\0");

/** How a host tab listens after *state*: an agent's play is laid on top, for as long as it lasts. */
export function sessionHearingPatch(
  s: DawState,
  state: SessionState,
  playing: boolean,
): Partial<DawState> {
  const own = ownHearing(s);
  const audition = state.agent_audition;
  if (
    playing &&
    audition &&
    state.region &&
    audition.seq > s.lastAppliedAgentAuditionSeq
  ) {
    const mode = audition.audition_mode;
    const during: Hearing = {
      auditionMode: mode,
      editedAudition: mode === "raw" ? own.editedAudition : mode,
      viewerMute: {},
      soloTracks: audition.track_id ? { [audition.track_id]: true } : {},
    };
    return {
      ...during,
      lastAppliedAgentAuditionSeq: audition.seq,
      agentAudition: { before: own, during, untilSec: state.region.end_sec },
    };
  }
  const asked = {
    auditionMode: state.audition_mode,
    viewerMute: state.viewer_mute ?? {},
    soloTracks: state.solo_tracks ?? {},
  };
  // Another tab only repeats what the person listened to before: the play goes on.
  if (
    s.agentAudition &&
    asked.auditionMode === own.auditionMode &&
    chosen(asked.viewerMute) === chosen(own.viewerMute) &&
    chosen(asked.soloTracks) === chosen(own.soloTracks)
  ) {
    return {};
  }
  return {
    ...asked,
    agentAudition: null,
    ...(asked.auditionMode === "raw"
      ? {}
      : { editedAudition: asked.auditionMode }),
  };
}

/** The track an agent is playing that a saved mute keeps silent. */
export function silentAgentTrack(s: DawState): string | null {
  const [id] = Object.keys(s.agentAudition?.during.soloTracks ?? {});
  const track = s.project?.tracks.find((t) => t.id === id);
  return track?.muted ? track.label || track.id : null;
}
