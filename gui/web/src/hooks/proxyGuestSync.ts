import { isLocalOriginProject } from "../document/applyDocumentUpdate";
import { hasDocumentDrafts } from "../document/pendingDrafts";
import { documentActivityBusy } from "../state/documentSendOrder";
import { noteGuestManifestUpdating } from "../state/liveReviewSync";
import type { FeedbackToast } from "../state/types";
import type { ProjectView } from "../types/project";

export const WAITING_FOR_SNAPSHOT =
  "Audio is waiting for a matching project snapshot.";

/** How long a live guest keeps playing while its manifest lags the host artifact. */
export const MISMATCH_GRACE_MS = 10_000;

/** True when the toast carries an action the guest may still need (undo, reopen, gesture). */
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

/** Whether an audible change may announce "Episode updated" without clobbering the guest's own feedback. */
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

/** Flags the guest sync indicator as updating, once per change, for one fetch effect. */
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
