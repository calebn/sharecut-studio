import { isLocalOriginProject } from "../document/applyDocumentUpdate";
import { hasDocumentDrafts } from "../document/pendingDrafts";
import { documentActivityBusy } from "../state/documentSendOrder";
import { noteGuestManifestUpdating } from "../state/liveReviewSync";
import type { FeedbackToast } from "../state/types";
import type { ProjectView } from "../types/project";

export const WAITING_FOR_SNAPSHOT =
  "Audio is waiting for a matching project snapshot.";

export const MISMATCH_GRACE_MS = 10_000;

function hasActionableToast(toast: FeedbackToast | null): boolean {
  return (
    toast !== null &&
    (toast.undo !== null ||
      toast.reverse !== null ||
      toast.reopen !== undefined ||
      toast.action !== null ||
      toast.gesture)
  );
}

export function audibleSnapshotKey(
  project: ProjectView,
  clipsByTrack: Readonly<Record<string, readonly unknown[]>>,
  volumeByTrack: Readonly<Record<string, readonly unknown[]>>,
): string {
  return JSON.stringify([
    clipsByTrack,
    volumeByTrack,
    project.tracks.map((track) => [
      track.id,
      track.gain_db,
      track.fader_db ?? 0,
      track.muted,
    ]),
  ]);
}

export function mayAnnounceEpisodeUpdate(
  state: {
    isPlaying: boolean;
    sourcePreview: unknown;
    feedbackToast: FeedbackToast | null;
  },
  project: ProjectView,
  projectPath: string,
): boolean {
  return (
    state.isPlaying &&
    state.sourcePreview === null &&
    !isLocalOriginProject(project) &&
    !hasDocumentDrafts() &&
    !documentActivityBusy(projectPath) &&
    !hasActionableToast(state.feedbackToast)
  );
}

export function updatingMark(
  shareToken: string | null,
): (updating: boolean) => void {
  let marked = false;
  return (updating) => {
    if (!shareToken || marked === updating) return;
    marked = updating;
    noteGuestManifestUpdating(shareToken, updating);
  };
}
