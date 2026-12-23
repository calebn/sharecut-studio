import { useEffect, useMemo, useRef, useState } from "react";
import { fetchVideoOverlays, type OverlayEntryResponse } from "../api";
import { useDawStore } from "../state/dawStore";
import {
  buildMonitorOverlaysFromResponse,
  EMPTY_MONITOR_OVERLAY_BUNDLE,
  extractMonitorOverlays,
  type MonitorOverlayPreviewBundle,
} from "../video/monitorOverlays";

export type UseVideoMonitorOverlaysOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly project: unknown;
  readonly reloadEpoch?: number;
};

type FetchedOverlayEntries = {
  readonly projectPath: string;
  readonly reloadEpoch: number;
  readonly entries: readonly OverlayEntryResponse[];
};

const EMPTY_FETCHED: readonly OverlayEntryResponse[] = [];

/**
 * Hydrates live Monitor overlays: uses inline `project` overlays with zero
 * network calls when present, otherwise fetches `GET /api/video/overlays` once
 * per `(projectPath, reloadEpoch)` and after every edit, and fails closed silently to an empty bundle.
 */
export function useVideoMonitorOverlays({
  enabled,
  projectPath,
  project,
  reloadEpoch = 0,
}: UseVideoMonitorOverlaysOptions): MonitorOverlayPreviewBundle {
  const cleanPath = projectPath.trim();
  const active =
    enabled &&
    cleanPath !== "" &&
    !cleanPath.startsWith("share:") &&
    !cleanPath.startsWith("record:");

  const inlineBundle = useMemo(
    () =>
      active ? extractMonitorOverlays(project) : EMPTY_MONITOR_OVERLAY_BUNDLE,
    [active, project],
  );
  const hasInlineOverlays = inlineBundle.overlays.length > 0;

  // Overlays only show in the history: the project in the store has none.
  const editHead = useDawStore(
    (s) => s.project?.history?.edit_head_id ?? s.project?.history?.head_id,
  );
  const [fetched, setFetched] = useState<FetchedOverlayEntries | null>(null);
  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestIdRef.current += 1;
      controllerRef.current?.abort();
      controllerRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (!active || hasInlineOverlays) {
      requestIdRef.current += 1;
      controllerRef.current?.abort();
      controllerRef.current = null;
      return;
    }

    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    requestIdRef.current += 1;
    const requestId = requestIdRef.current;

    const isCurrent = () =>
      mountedRef.current &&
      requestIdRef.current === requestId &&
      !controller.signal.aborted;

    Promise.resolve(
      fetchVideoOverlays({
        projectPath: cleanPath,
        signal: controller.signal,
      }),
    )
      .then(
        (response) => {
          if (!isCurrent()) return;
          const entries =
            response?.visible === true && Array.isArray(response.overlays)
              ? response.overlays
              : EMPTY_FETCHED;
          setFetched({ projectPath: cleanPath, reloadEpoch, entries });
        },
        () => {
          if (!isCurrent()) return;
          // After an edit the ones on screen stay: most edits change no overlay.
          setFetched((last) =>
            last?.projectPath === cleanPath && last.reloadEpoch === reloadEpoch
              ? last
              : { projectPath: cleanPath, reloadEpoch, entries: EMPTY_FETCHED },
          );
        },
      )
      .finally(() => {
        if (controllerRef.current === controller) {
          controllerRef.current = null;
        }
      });

    return () => {
      requestIdRef.current += 1;
      controller.abort();
      if (controllerRef.current === controller) {
        controllerRef.current = null;
      }
    };
  }, [active, cleanPath, hasInlineOverlays, editHead, reloadEpoch]);

  return useMemo(() => {
    if (!active) return EMPTY_MONITOR_OVERLAY_BUNDLE;
    if (hasInlineOverlays) return inlineBundle;
    if (
      fetched === null ||
      fetched.projectPath !== cleanPath ||
      fetched.reloadEpoch !== reloadEpoch ||
      fetched.entries.length === 0
    ) {
      return EMPTY_MONITOR_OVERLAY_BUNDLE;
    }
    return buildMonitorOverlaysFromResponse(fetched.entries, project);
  }, [
    active,
    cleanPath,
    fetched,
    hasInlineOverlays,
    inlineBundle,
    project,
    reloadEpoch,
  ]);
}
