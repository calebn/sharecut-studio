import { useEffect, useRef } from "react";
import { fetchVideoStill, type VideoStillResponse } from "../api";
import { useDawStore } from "../state/dawStore";
import { isAbortError } from "../utils/apiError";
import type { FileTime } from "../video/cameraTimeline";

/** Moves closer together than this, like a drag of the playhead, ask once. */
export const STILL_SETTLE_MS = 250;
/** A tile of a bigger grid is too small to show more than its playback file has. */
export const MAX_STILL_TILES = 4;

export type UsePausedStillsOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  /** Asks again when it changes, also at the same moment. */
  readonly reloadKey: unknown;
  /** The file moments on screen at the playhead, the lead camera's first. */
  readonly readFiles: () => readonly FileTime[];
  readonly onStill: (quickFp: string, still: VideoStillResponse) => void;
};

/**
 * Once the playhead rests while paused, asks the host for the original's frame of
 * each camera on screen, one after the other. Until one is in, and where the host
 * has none, the playback file stays on screen, so a failure is not worth a word.
 */
export function usePausedStills({
  enabled,
  projectPath,
  reloadKey,
  readFiles,
  onStill,
}: UsePausedStillsOptions): void {
  const latestRef = useRef({ readFiles, onStill });
  const checkRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    latestRef.current = { readFiles, onStill };
    checkRef.current?.();
  });

  useEffect(() => {
    if (!enabled) return undefined;
    let askedKey = "";
    let timer: number | undefined;
    let controller = new AbortController();

    const load = async (files: readonly FileTime[], signal: AbortSignal) => {
      for (const { quickFp, sec } of files) {
        if (quickFp === null) continue;
        try {
          const still = await fetchVideoStill(projectPath, quickFp, sec, {
            keep: false,
            signal,
          });
          if (signal.aborted) return;
          latestRef.current.onStill(quickFp, still);
        } catch (failure: unknown) {
          if (signal.aborted || isAbortError(failure)) return;
        }
      }
    };
    const stop = () => {
      window.clearTimeout(timer);
      controller.abort();
    };
    const check = () => {
      const files = latestRef.current.readFiles();
      const key = JSON.stringify(files.map((file) => [file.quickFp, file.sec]));
      if (key === askedKey) return;
      askedKey = key;
      stop();
      if (files.length === 0 || files.length > MAX_STILL_TILES) return;
      controller = new AbortController();
      const { signal } = controller;
      timer = window.setTimeout(
        () => void load(files, signal),
        STILL_SETTLE_MS,
      );
    };

    checkRef.current = check;
    check();
    const unsubscribe = useDawStore.subscribe(check);
    return () => {
      checkRef.current = null;
      unsubscribe();
      stop();
    };
  }, [enabled, projectPath, reloadKey]);
}
