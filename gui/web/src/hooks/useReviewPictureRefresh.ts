import { useEffect, useRef, useSyncExternalStore } from "react";
import { loadReviewVersionStatus } from "../api";
import { isSharingPausedKey, onSharingPausedChange } from "../frozenReview";
import { shareTokenFromKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";

/** Edits come in bursts, and each read brings the whole list of the picture. */
export const PICTURE_SETTLE_MS = 1000;

/** Asks the host again what the link's picture is. */
export function refreshPicture(projectPath: string, signal?: AbortSignal) {
  const token = shareTokenFromKey(projectPath);
  // Offline or revoked, the page keeps what it has and offers Retry.
  if (token) loadReviewVersionStatus(token, signal).catch(() => undefined);
}

/**
 * Reads the picture again once the edits of the show have settled. A guest's document leaves
 * out the cameras and the Program, so any edit counts. *followsEdits* is false for a link whose
 * picture stays as it was published. A paused one reads it when the host resumes.
 */
export function useReviewPictureRefresh(
  projectPath: string,
  followsEdits: boolean,
): void {
  const paused = useSyncExternalStore(
    onSharingPausedChange,
    () => isSharingPausedKey(projectPath),
    () => false,
  );
  const live = followsEdits && !paused;
  const edit = useDawStore(
    ({ project }) =>
      project?.history?.edit_head_id ?? project?.history?.head_id ?? null,
  );
  const readFor = useRef<{ projectPath: string; edit: string } | null>(null);

  useEffect(() => {
    if (!live || edit === null) return undefined;
    if (readFor.current?.projectPath !== projectPath) {
      // The page has just loaded the picture along with the document.
      readFor.current = { projectPath, edit };
      return undefined;
    }
    if (readFor.current.edit === edit) return undefined;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      readFor.current = { projectPath, edit };
      refreshPicture(projectPath, controller.signal);
    }, PICTURE_SETTLE_MS);
    return () => {
      window.clearTimeout(timer);
      // An answer from before this edit must not come in after the next one.
      controller.abort();
    };
  }, [edit, live, projectPath]);
}
