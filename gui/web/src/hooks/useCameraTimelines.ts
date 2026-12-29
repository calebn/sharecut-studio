import { useEffect, useMemo, useRef, useState } from "react";
import {
  fetchCameraTimelines,
  type ShowPictureRow,
  type ShowTimelines,
} from "../api";
import { useDawStore } from "../state/dawStore";
import type { ProgramView } from "../types/project.generated";
import { errorMessage, isAbortError } from "../utils/apiError";
import {
  type CameraTimelines,
  nextFileAt,
  shownFileAt,
} from "../video/cameraTimeline";
import { type ShownPicture, shownPictureAt } from "../video/shownPicture";

const LOAD_FAILED =
  "Couldn't read where the show uses each camera. Refresh the cameras to try again.";

/** Clip edits closer together than this, like a gain drag, ask once. */
const SETTLE_MS = 150;

type Loaded = {
  readonly projectPath: string;
  readonly show: ShowTimelines | null;
  readonly error: string | null;
};

/** Keeps the camera objects that did not change, so playing previews stay as they are. */
function reuseCameras(
  prev: CameraTimelines | undefined,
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

type SharedRead = {
  readonly projectPath: string;
  readonly clips: unknown;
  readonly video: unknown;
  readonly reading: Promise<ShowTimelines>;
  readonly controller: AbortController;
  waiting: number;
};
let sharedRead: SharedRead | null = null;

/** Everyone who draws the show asks again, and nobody joins a read from before. */
function reloadShow(projectPath: string): void {
  sharedRead = null;
  const { programSession, patchProgramSession } = useDawStore.getState();
  if (programSession?.hostPath === projectPath) {
    patchProgramSession({
      timelineReloads: programSession.timelineReloads + 1,
    });
  }
}

/** The picture and the timeline ask after the same edit, so they share one read. */
function readShow(
  projectPath: string,
  clips: unknown,
  video: unknown,
  signal: AbortSignal,
): Promise<ShowTimelines> {
  let read = sharedRead;
  if (
    !read ||
    read.projectPath !== projectPath ||
    read.clips !== clips ||
    read.video !== video
  ) {
    const controller = new AbortController();
    read = {
      projectPath,
      clips,
      video,
      controller,
      reading: fetchCameraTimelines(projectPath, controller.signal),
      waiting: 0,
    };
    sharedRead = read;
  }
  const mine = read;
  mine.waiting += 1;
  const forget = () => {
    if (sharedRead === mine) sharedRead = null;
  };
  signal.addEventListener("abort", () => {
    mine.waiting -= 1;
    if (mine.waiting > 0) return;
    forget();
    mine.controller.abort();
  });
  return mine.reading.finally(forget);
}

/**
 * Where the edited show reads each camera file and what it has on screen, read again after every edit of
 * the clips or the cameras, and when anyone's `reloadKey` changes. The last answer stays
 * until the next one is in, also when the host cannot give one.
 */
export function useCameraTimelines(
  enabled: boolean,
  projectPath: string,
  reloadKey: unknown,
): {
  readonly timelines: CameraTimelines | null;
  readonly picture: readonly ShowPictureRow[] | null;
  /** All of the last answer. */
  readonly show: ShowTimelines | null;
  readonly error: string | null;
} {
  const clips = useDawStore((s) => s.project?.clips);
  const video = useDawStore((s) => s.project?.video);
  const reloads = useDawStore((s) => s.programSession?.timelineReloads ?? 0);
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const askedPathRef = useRef<string | null>(null);
  const askedKeyRef = useRef(reloadKey);

  useEffect(() => {
    if (!enabled) {
      askedPathRef.current = null;
      return undefined;
    }
    const controller = new AbortController();
    const settle = (
      change: (last: ShowTimelines | null) => Omit<Loaded, "projectPath">,
    ) =>
      setLoaded((prev) => ({
        projectPath,
        ...change(prev?.projectPath === projectPath ? prev.show : null),
      }));
    const ask = () => {
      readShow(projectPath, clips, video, controller.signal).then(
        (next) => {
          if (controller.signal.aborted) return;
          settle((last) => ({
            show: {
              ...next,
              cameras: reuseCameras(last?.cameras, next.cameras),
            },
            error: null,
          }));
        },
        (failure: unknown) => {
          if (controller.signal.aborted || isAbortError(failure)) return;
          settle((last) => ({
            show: last,
            error: errorMessage(failure, LOAD_FAILED),
          }));
        },
      );
    };
    const first = askedPathRef.current !== projectPath;
    askedPathRef.current = projectPath;
    if (!first && askedKeyRef.current !== reloadKey) reloadShow(projectPath);
    askedKeyRef.current = reloadKey;
    const timer = first ? undefined : window.setTimeout(ask, SETTLE_MS);
    if (first) ask();
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [clips, enabled, projectPath, reloadKey, reloads, video]);

  const current =
    enabled && loaded?.projectPath === projectPath ? loaded : null;
  return {
    timelines: current?.show?.cameras ?? null,
    picture: current?.show?.picture ?? null,
    show: current?.show ?? null,
    error: current?.error ?? null,
  };
}

/** The file a camera shows, and the one that the show moves on to after it. */
type ShownFile = {
  readonly now: string | null;
  readonly next: string | null;
};

/**
 * The files of each camera at the playhead, by `camera_id`. Renders only when one of
 * them moves on to another file.
 */
export function useShownFiles(
  timelines: CameraTimelines | null,
  readShowSec: () => number,
): Readonly<Record<string, ShownFile>> {
  const key = useDawStore(() => {
    const showSec = readShowSec();
    return JSON.stringify(
      Object.entries(timelines ?? {}).map(([cameraId, timeline]) => [
        cameraId,
        {
          now: shownFileAt(timeline, showSec),
          next: nextFileAt(timeline, showSec),
        },
      ]),
    );
  });
  return useMemo(() => {
    const rows: readonly [string, ShownFile][] = JSON.parse(key);
    return Object.fromEntries(rows);
  }, [key]);
}

/**
 * What `program` has on screen at the playhead, or null without one. Renders only
 * when that changes, not on each tick.
 */
export function useShownPicture(
  program: Pick<ProgramView, "cameras" | "shots"> | null,
  show: ShowTimelines | null,
  readShowSec: () => number,
): ShownPicture | null {
  const key = useDawStore((s) =>
    JSON.stringify(
      program &&
        shownPictureAt(
          program,
          show,
          s.programSession?.livePin?.pick ?? null,
          readShowSec(),
        ),
    ),
  );
  return useMemo(() => JSON.parse(key), [key]);
}
