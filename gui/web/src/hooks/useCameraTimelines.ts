import { useEffect, useMemo, useRef, useState } from "react";
import { fetchCameraTimelines } from "../api";
import { useDawStore } from "../state/dawStore";
import { errorMessage, isAbortError } from "../utils/apiError";
import { type CameraTimelines, shownFileAt } from "../video/cameraTimeline";

const LOAD_FAILED =
  "Couldn't read where the show uses each camera. Refresh the cameras to try again.";

/** Clip edits closer together than this, like a gain drag, ask once. */
const SETTLE_MS = 150;

type Loaded = {
  readonly projectPath: string;
  readonly timelines: CameraTimelines | null;
  readonly error: string | null;
};

/** Keeps the camera objects that did not change, so playing previews stay as they are. */
function reuseCameras(
  prev: CameraTimelines | null,
  next: CameraTimelines,
): CameraTimelines {
  if (!prev) return next;
  let same = Object.keys(prev).length === Object.keys(next).length;
  const merged = Object.fromEntries(
    Object.entries(next).map(([cameraId, row]) => {
      const old = prev[cameraId];
      if (old && JSON.stringify(old) === JSON.stringify(row)) {
        return [cameraId, old];
      }
      same = false;
      return [cameraId, row];
    }),
  );
  return same ? prev : merged;
}

/**
 * Where the edited show reads each camera file, read again after every edit of
 * the clips or the cameras, and when `reloadKey` changes. The last answer stays
 * until the next one is in, also when the host cannot give one.
 */
export function useCameraTimelines(
  enabled: boolean,
  projectPath: string,
  reloadKey: unknown,
): Pick<Loaded, "timelines" | "error"> {
  const clips = useDawStore((s) => s.project?.clips);
  const video = useDawStore((s) => s.project?.video);
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const askedPathRef = useRef<string | null>(null);

  useEffect(() => {
    if (!enabled) {
      askedPathRef.current = null;
      return undefined;
    }
    const controller = new AbortController();
    const settle = (
      change: (last: CameraTimelines | null) => Omit<Loaded, "projectPath">,
    ) =>
      setLoaded((prev) => ({
        projectPath,
        ...change(prev?.projectPath === projectPath ? prev.timelines : null),
      }));
    const ask = () => {
      fetchCameraTimelines(projectPath, controller.signal).then(
        (next) => {
          if (controller.signal.aborted) return;
          settle((last) => ({
            timelines: reuseCameras(last, next),
            error: null,
          }));
        },
        (failure: unknown) => {
          if (controller.signal.aborted || isAbortError(failure)) return;
          settle((last) => ({
            timelines: last,
            error: errorMessage(failure, LOAD_FAILED),
          }));
        },
      );
    };
    const first = askedPathRef.current !== projectPath;
    askedPathRef.current = projectPath;
    const timer = first ? undefined : window.setTimeout(ask, SETTLE_MS);
    if (first) ask();
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [clips, enabled, projectPath, reloadKey, video]);

  const current =
    enabled && loaded?.projectPath === projectPath ? loaded : null;
  return {
    timelines: current?.timelines ?? null,
    error: current?.error ?? null,
  };
}

/**
 * The file each camera shows at the playhead, by `camera_id`. Renders only when
 * one of them moves on to another file.
 */
export function useShownFiles(
  timelines: CameraTimelines | null,
  readShowSec: () => number,
): Readonly<Record<string, string | null>> {
  const key = useDawStore(() =>
    JSON.stringify(
      Object.entries(timelines ?? {}).map(([cameraId, timeline]) => [
        cameraId,
        shownFileAt(timeline, readShowSec()),
      ]),
    ),
  );
  return useMemo(() => {
    const rows: readonly [string, string | null][] = JSON.parse(key);
    return Object.fromEntries(rows);
  }, [key]);
}
