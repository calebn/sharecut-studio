import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchVideoManifest,
  type VideoCameraPrepareResponse,
  type VideoManifestResponse,
} from "../api";
import { useDawStore } from "../state/dawStore";
import { isAbortError } from "../utils/apiError";
import { type CameraTimelines, fileSecOf } from "../video/cameraTimeline";
import { ownGet } from "../video/localEdits";
import { dropProjectKeys, needsNewManifest } from "../video/monitorHelpers";

export function cameraScopedKey(projectPath: string, cameraId: string): string {
  return `${projectPath}\0${cameraId}`;
}

/** The preview lists read so far, and those that could not be, by project and file. */
export function usePhoneManifestStore() {
  const [byKey, setByKey] = useState<
    Readonly<Record<string, VideoManifestResponse>>
  >({});
  const [failedKeys, setFailedKeys] = useState<Readonly<Record<string, true>>>(
    {},
  );
  const dropManifests = useCallback((projectPath: string) => {
    setByKey((prev) => dropProjectKeys(prev, projectPath));
    setFailedKeys((prev) => dropProjectKeys(prev, projectPath));
  }, []);
  return { byKey, setByKey, failedKeys, setFailedKeys, dropManifests };
}

/**
 * Reads the preview list of each file in `previewFps` into the store. Returns the
 * callback that reads one again once more of its previews are built.
 */
export function usePhoneManifestLoads(
  store: ReturnType<typeof usePhoneManifestStore>,
  projectPath: string,
  previewFps: readonly string[],
  timelines: CameraTimelines | null,
) {
  const { byKey, setByKey, failedKeys, setFailedKeys } = store;
  const manifestLoadsRef = useRef(new Map<string, AbortController>());

  useEffect(() => {
    const manifestLoads = manifestLoadsRef.current;
    return () => {
      for (const controller of manifestLoads.values()) controller.abort();
      manifestLoads.clear();
    };
  }, []);

  useEffect(() => {
    const loads = manifestLoadsRef.current;
    const wanted = new Map(
      previewFps.map((fp) => [cameraScopedKey(projectPath, fp), fp]),
    );
    for (const [key, controller] of loads) {
      if (wanted.has(key)) continue;
      controller.abort();
      loads.delete(key);
    }
    for (const [key, fp] of wanted) {
      if (
        loads.has(key) ||
        Object.hasOwn(byKey, key) ||
        Object.hasOwn(failedKeys, key)
      ) {
        continue;
      }
      const controller = new AbortController();
      const { signal } = controller;
      loads.set(key, controller);
      fetchVideoManifest(projectPath, fp, signal)
        .then(
          (manifest) => {
            if (signal.aborted) return;
            // One that `onPreviewsBuilt` stored meanwhile is newer.
            setByKey((prev) =>
              Object.hasOwn(prev, key) ? prev : { ...prev, [key]: manifest },
            );
          },
          (failure: unknown) => {
            if (signal.aborted || isAbortError(failure)) return;
            setFailedKeys((prev) => ({ ...prev, [key]: true }));
          },
        )
        .finally(() => {
          if (loads.get(key) === controller) loads.delete(key);
        });
    }
  }, [byKey, failedKeys, previewFps, projectPath, setByKey, setFailedKeys]);

  return useCallback(
    async (row: VideoCameraPrepareResponse, signal: AbortSignal) => {
      const fp = row.quick_fp;
      const scopeKey = cameraScopedKey(projectPath, fp);
      const loaded = ownGet(byKey, scopeKey) ?? null;
      // Another camera's list is loaded when the preview first needs it.
      if (loaded === null && !previewFps.includes(fp)) return;
      const targetSec = fileSecOf(
        timelines,
        fp,
        useDawStore.getState().playheadSec,
      );
      if (!needsNewManifest(loaded, row, targetSec)) return;
      const manifest = await fetchVideoManifest(projectPath, fp, signal);
      if (signal.aborted) return;
      setByKey((prev) => ({ ...prev, [scopeKey]: manifest }));
    },
    [byKey, previewFps, projectPath, setByKey, timelines],
  );
}
