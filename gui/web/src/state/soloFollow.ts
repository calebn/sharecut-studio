import type { DawStore } from "./types";

/** The patch that ends the solo of a track that *next* no longer has, so the others play again. */
export function soloFollowPatch(
  state: Pick<DawStore, "historyPreviewLive" | "project" | "soloTracks">,
  next: DawStore["project"],
): Partial<Pick<DawStore, "soloTracks">> {
  const { soloTracks } = state;
  // While an older version is on show, the episode itself waits in historyPreviewLive.
  const project = state.historyPreviewLive ?? state.project;
  const removed = Object.keys(soloTracks).filter(
    (id) =>
      next !== null &&
      project?.tracks.some((track) => track.id === id) &&
      !next.tracks.some((track) => track.id === id),
  );
  if (removed.length === 0) return {};
  return {
    soloTracks: Object.fromEntries(
      Object.entries(soloTracks).filter(([id]) => !removed.includes(id)),
    ),
  };
}
