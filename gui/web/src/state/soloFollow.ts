import type { AgentAudition } from "./agentAudition";
import type { DawStore } from "./types";

type Soloed = Pick<DawStore, "agentAudition" | "soloTracks">;

/** The patch that ends the solo of a track that *next* no longer has, so the others play again. */
export function soloFollowPatch(
  state: Pick<DawStore, "historyPreviewLive" | "project"> & Soloed,
  next: DawStore["project"],
): Partial<Soloed> {
  if (next === null) return {};
  const { soloTracks, agentAudition } = state;
  // While an older version is on show, the episode itself waits in historyPreviewLive.
  const project = state.historyPreviewLive ?? state.project;
  const gone = (id: string) =>
    project?.tracks.some((track) => track.id === id) === true &&
    !next.tracks.some((track) => track.id === id);
  const kept = (solo: Record<string, boolean>) =>
    Object.keys(solo).some(gone)
      ? Object.fromEntries(Object.entries(solo).filter(([id]) => !gone(id)))
      : solo;

  const patch: Partial<Soloed> = {};
  const now = kept(soloTracks);
  if (now !== soloTracks) patch.soloTracks = now;
  if (agentAudition) {
    const { before, during } = agentAudition;
    const held: AgentAudition = {
      ...agentAudition,
      before: { ...before, soloTracks: kept(before.soloTracks) },
      // The same map as on show, so that the play still counts as the assistant's.
      during: {
        ...during,
        soloTracks: during.soloTracks === soloTracks ? now : during.soloTracks,
      },
    };
    patch.agentAudition = held;
  }
  return patch;
}
