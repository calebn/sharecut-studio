import { useCallback, useEffect, useRef, useState } from "react";
import {
  cancelVideoPrepare,
  fetchVideoPrepare,
  startVideoPrepare,
  type VideoCameraPrepareResponse,
} from "../api";
import { useDawStore } from "../state/dawStore";
import { errorMessage, isAbortError } from "../utils/apiError";

const FIRST_POLL_MS = 1000;
const MAX_POLL_MS = 4000;
/** A playhead this far from where the build started is worth telling the host about. */
const PLAYHEAD_MOVED_SEC = 10;
/** The host makes room near each screen's playhead, and forgets a screen that is silent for
 * more than two of these. */
const STILL_HERE_MS = 60_000;
/** Why the host leaves previews out; it makes them where the playhead goes. */
const OUT_OF_ROOM: readonly string[] = ["video_cache_full", "video_disk_low"];
const PREPARE_FAILED = "Couldn't prepare the video. Try again.";

export type VideoPrepareModel = {
  /** One row per camera file; empty until the host has answered. */
  readonly cameras: readonly VideoCameraPrepareResponse[];
  readonly error: string | null;
  readonly retry: () => void;
  /** Asks the host again, for b-roll that shows other parts of its file by now. */
  readonly askAgain: () => void;
  readonly cancel: () => void;
};

export type UseVideoPrepareOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  /** Changes when the project's camera files do, so a new camera is prepared too. */
  readonly mediaKey: string;
  /** Whether this screen plays 1080p files: they are prepared, and counted, too. */
  readonly fullHd?: boolean;
  readonly getTargetSec: () => number;
  /** Called per camera after each answer, to load what was built. */
  readonly onProgress: (
    row: VideoCameraPrepareResponse,
    signal: AbortSignal,
  ) => Promise<void>;
};

type Run = {
  readonly key: string;
  readonly cameras: readonly VideoCameraPrepareResponse[];
  readonly error: string | null;
};

/** The timeline draws the filmstrips of a build that another surface started. */
function shareBuild(
  projectPath: string,
  previewBuild: readonly VideoCameraPrepareResponse[],
): void {
  const { programSession, patchProgramSession } = useDawStore.getState();
  if (programSession?.hostPath === projectPath) {
    patchProgramSession({ previewBuild });
  }
}

function pause(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(done, ms);
    function done() {
      clearTimeout(timer);
      signal.removeEventListener("abort", done);
      resolve();
    }
    signal.addEventListener("abort", done);
  });
}

/**
 * Asks the host to build the project's missing video previews while a video
 * surface is open, and follows the build. The host keeps building after this
 * unmounts; opening the surface again picks the progress up. Where there is no
 * room for every preview, the host hears of each larger move of the playhead. Once a
 * minute it hears that this screen is still there, so that no other one takes its previews.
 */
export function useVideoPrepare({
  enabled,
  projectPath,
  mediaKey,
  fullHd,
  getTargetSec,
  onProgress,
}: UseVideoPrepareOptions): VideoPrepareModel {
  const key = `${projectPath}\n${mediaKey}`;
  const [run, setRun] = useState<Run | null>(null);
  const [attempt, setAttempt] = useState(0);
  /** The project a press on Try again is still waiting for. */
  const retryKey = useRef<string | null>(null);
  /** Counts the cancels the host confirmed, to drop answers that are older. */
  const cancels = useRef(0);
  const latest = useRef({ getTargetSec, onProgress });
  const cancelling = useRef<AbortController | null>(null);

  useEffect(() => {
    latest.current = { getTargetSec, onProgress };
  }, [getTargetSec, onProgress]);

  useEffect(() => {
    if (!enabled) return undefined;
    const controller = new AbortController();
    const { signal } = controller;

    const follow = async () => {
      let sentSec = latest.current.getTargetSec();
      let sentAt = Date.now();
      let cameras: readonly VideoCameraPrepareResponse[] | null =
        await startVideoPrepare(
          projectPath,
          { playheadSec: sentSec, retry: retryKey.current === key, fullHd },
          signal,
        );
      if (signal.aborted) return;
      retryKey.current = null;
      let waitMs = FIRST_POLL_MS;
      let building = true;
      while (!signal.aborted) {
        if (cameras) {
          setRun({ key, cameras, error: null });
          shareBuild(projectPath, cameras);
          for (const row of cameras) {
            // A manifest that will not load is retried by the next answer.
            await latest.current.onProgress(row, signal).catch(() => undefined);
          }
          building = cameras.some((row) => row.state === "building");
          const outOfRoom = cameras.some((row) =>
            OUT_OF_ROOM.includes(row.error_code ?? ""),
          );
          if (!building && !outOfRoom) return;
          if (!building) waitMs = FIRST_POLL_MS;
        }
        await pause(waitMs, signal);
        if (signal.aborted) return;
        const targetSec = latest.current.getTargetSec();
        const tell: boolean =
          Math.abs(targetSec - sentSec) >= PLAYHEAD_MOVED_SEC ||
          (!document.hidden && Date.now() - sentAt >= STILL_HERE_MS);
        if (!building && !tell) {
          cameras = null; // The host has nothing to do until the playhead moves.
          continue;
        }
        waitMs = Math.min(waitMs * 2, MAX_POLL_MS);
        const cancelsBefore = cancels.current;
        try {
          const answer: readonly VideoCameraPrepareResponse[] = tell
            ? await startVideoPrepare(
                projectPath,
                { playheadSec: targetSec, fullHd },
                signal,
              )
            : await fetchVideoPrepare(projectPath, signal, { fullHd });
          if (tell) {
            sentSec = targetSec;
            sentAt = Date.now();
          }
          cameras = cancels.current === cancelsBefore ? answer : null;
        } catch {
          cameras = null; // The host builds on without us, so keep asking.
        }
      }
    };

    follow().catch((failure: unknown) => {
      if (signal.aborted || isAbortError(failure)) return;
      setRun({
        key,
        cameras: [],
        error: errorMessage(failure, PREPARE_FAILED),
      });
    });
    return () => controller.abort();
  }, [enabled, key, projectPath, attempt, fullHd]);

  useEffect(() => {
    return () => {
      cancelling.current?.abort();
      cancelling.current = null;
    };
  }, [key]);

  const retry = useCallback(() => {
    retryKey.current = key;
    setAttempt((count) => count + 1);
  }, [key]);

  const askAgain = useCallback(() => setAttempt((count) => count + 1), []);

  const cancel = useCallback(() => {
    if (cancelling.current) return;
    const controller = new AbortController();
    cancelling.current = controller;
    cancelVideoPrepare(projectPath, controller.signal, { fullHd })
      .then((cameras) => {
        cancels.current += 1;
        setRun({ key, cameras, error: null });
        shareBuild(projectPath, cameras);
      })
      // Still building, and Cancel is still there to press again.
      .catch(() => undefined)
      .finally(() => {
        if (cancelling.current === controller) cancelling.current = null;
      });
  }, [fullHd, key, projectPath]);

  const current = enabled && run?.key === key ? run : null;
  return {
    cameras: current?.cameras ?? [],
    error: current?.error ?? null,
    retry,
    askAgain,
    cancel,
  };
}
