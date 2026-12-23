import { useEffect, useRef } from "react";
import type { VideoCameraResponse } from "../api";
import { useDaw } from "../state/useDaw";

/** This tab's own edit answers with the new cameras within this time, and needs no reload. */
export const CAMERA_LIST_SETTLE_MS = 500;

type ListedCamera = Pick<
  VideoCameraResponse,
  "label" | "follows_track_id" | "wide"
> & { readonly synced: boolean };

function listKey(rows: readonly (readonly [string, ListedCamera])[]): string {
  return JSON.stringify(
    rows
      .map(([id, camera]) => [
        id,
        camera.label,
        camera.follows_track_id,
        camera.wide,
        camera.synced,
      ])
      .sort(([a], [b]) => (String(a) < String(b) ? -1 : 1)),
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
  const loaded =
    cameras &&
    listKey(
      cameras.map((row) => [
        row.camera_id,
        { ...row, synced: row.media.some((media) => media.synced) },
      ]),
    );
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
