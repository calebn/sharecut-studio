import { useEffect, useRef } from "react";
import type { VideoCameraResponse } from "../api";
import { useDaw } from "../state/useDaw";

/** This tab's own edit answers with the new cameras within this time, and needs no reload. */
export const CAMERA_LIST_SETTLE_MS = 500;

type ListedCamera = Pick<
  VideoCameraResponse,
  "label" | "follows_track_id" | "wide"
> & {
  readonly media_ids: readonly string[];
  readonly synced_media_ids: readonly string[];
  /** Where a timecode suggests that files start. A window that shows another place is late. */
  readonly proposed_starts: Readonly<Record<string, number>>;
};

function listKey(rows: readonly (readonly [string, ListedCamera])[]): string {
  return JSON.stringify(
    [...rows]
      .sort(([a], [b]) => (a < b ? -1 : 1))
      .map(([id, camera]) => [
        id,
        camera.label,
        camera.follows_track_id,
        camera.wide,
        camera.media_ids,
        camera.synced_media_ids,
        camera.proposed_starts,
      ]),
  );
}

function proposedStarts(
  media: VideoCameraResponse["media"],
): Record<string, number> {
  return Object.fromEntries(
    media.flatMap(({ media_id, proposed }) =>
      proposed ? [[media_id, proposed.starts_at_sec]] : [],
    ),
  );
}

/** What an edit can change in the list of cameras, so an equal key means an equal list. */
export function cameraListKey(cameras: readonly VideoCameraResponse[]): string {
  return listKey(
    cameras.map((row) => [
      row.camera_id,
      {
        ...row,
        media_ids: row.media.map((media) => media.media_id),
        synced_media_ids: row.media
          .filter((media) => media.synced)
          .map((media) => media.media_id),
        proposed_starts: proposedStarts(row.media),
      },
    ]),
  );
}

/**
 * Reads the cameras again once the project, which every edit of anyone brings up
 * to date, lists others than `cameras`. `cameras` is null while none are loaded.
 */
export function useCameraListRefresh(
  projectPath: string,
  cameras: readonly VideoCameraResponse[] | null,
  refresh: () => Promise<void>,
): void {
  const wanted = useDaw(({ project, projectPath: shownPath }) =>
    project && shownPath === projectPath
      ? listKey((project.video?.cameras ?? []).map((row) => [row.id, row]))
      : null,
  );
  const loaded = cameras && cameraListKey(cameras);
  const refreshRef = useRef(refresh);
  /** Asked once for each list, so one the host answers otherwise is no endless loop. */
  const askedRef = useRef<string | null>(null);
  useEffect(() => {
    refreshRef.current = refresh;
  });

  useEffect(() => {
    if (wanted === null || loaded === null) return undefined;
    if (wanted === loaded) {
      askedRef.current = null;
      return undefined;
    }
    if (askedRef.current === wanted) return undefined;
    const timer = window.setTimeout(() => {
      askedRef.current = wanted;
      void refreshRef.current();
    }, CAMERA_LIST_SETTLE_MS);
    return () => window.clearTimeout(timer);
  }, [loaded, wanted]);
}
