import { setTrackMetaCommand, type TrackNamesSeen } from "../api";
import { redisplayDrafts } from "../document/applyDocumentUpdate";
import { currentDocumentSeq } from "../document/cursor";
import { revertOptimisticIfUnchanged } from "../document/optimisticRevert";
import { useDawStore } from "../state/dawStore";
import type { TrackView } from "../types/project";
import { toastCopy } from "../utils/toastCatalog";

export type TrackMetaFields = {
  label?: string;
  role?: string;
  speaker?: string;
};

/** The names among `fields` as `track` shows them, or undefined when `fields` sets none. */
export function namesShown(
  track: Pick<TrackView, "label" | "speaker"> | undefined,
  fields: TrackMetaFields,
): TrackNamesSeen | undefined {
  if (!track) return undefined;
  const seen: TrackNamesSeen = {
    ...(fields.label !== undefined && { label: track.label }),
    ...(fields.speaker !== undefined && { speaker: track.speaker ?? "" }),
  };
  return Object.keys(seen).length > 0 ? seen : undefined;
}

/** `seen` is for a field that was open for a while; without it, the names shown now count. */
export async function sendTrackMeta(
  trackId: string,
  fields: TrackMetaFields,
  seen?: TrackNamesSeen,
): Promise<void> {
  const state = useDawStore.getState();
  const previous = state.projectEditBasis();
  const path = state.projectPath;
  if (!previous) throw new Error("The project is not open.");
  const seqAtStart = currentDocumentSeq();
  const track = previous.tracks.find(({ id }) => id === trackId);
  const sending = setTrackMetaCommand(
    path,
    trackId,
    fields,
    seen ?? namesShown(track, fields),
  );
  redisplayDrafts();
  const optimistic = useDawStore.getState().project;
  try {
    const result = await sending;
    if (result.queued && useDawStore.getState().projectPath === path) {
      useDawStore.getState().announceStatus(toastCopy("trackMeta.queued"));
    }
  } catch (error) {
    if (optimistic) {
      revertOptimisticIfUnchanged(previous, seqAtStart, path, optimistic);
    }
    throw error;
  }
}
