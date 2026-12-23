import { useCallback, useEffect, useRef, useState } from "react";
import { fetchProjectStorage, type StoragePanelResponse } from "../api";
import { isAbortError } from "../utils/apiError";
import {
  followStorageRun,
  storageRunsState,
  subscribeStorageRuns,
  useStorageRuns,
  watchStorage,
} from "./storageRuns";

type Loaded = {
  projectPath: string;
  panel: StoragePanelResponse | null;
  failed: boolean;
};

/**
 * The open sheet's read of the project: on open, after each change and when its
 * job ends. A job already running is followed again, so a reload reattaches.
 * Disabled, it sends nothing.
 */
export function useStoragePanel(enabled: boolean, projectPath: string) {
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const { runs, outcomes } = useStorageRuns();
  const controller = useRef<AbortController | null>(null);

  const reload = useCallback(async (): Promise<void> => {
    if (!enabled) return;
    controller.current?.abort();
    const own = new AbortController();
    controller.current = own;
    try {
      const panel = await fetchProjectStorage(projectPath, own.signal);
      if (own.signal.aborted) return;
      setLoaded({ projectPath, panel, failed: false });
      if (panel.job) {
        followStorageRun(
          projectPath,
          panel.job.id,
          panel.job.kind,
          panel.status.byo_profile ?? "",
        );
      }
    } catch (error) {
      if (own.signal.aborted || isAbortError(error)) return;
      setLoaded({ projectPath, panel: null, failed: true });
    }
  }, [enabled, projectPath]);

  useEffect(() => {
    if (!enabled) return;
    const unwatch = watchStorage(projectPath);
    return () => {
      controller.current?.abort();
      unwatch();
    };
  }, [enabled, projectPath]);

  useEffect(() => {
    void reload();
    // A job that ended changed what there is to read.
    let seen = storageRunsState().finished;
    return subscribeStorageRuns(() => {
      const { finished } = storageRunsState();
      if (finished === seen) return;
      seen = finished;
      void reload();
    });
  }, [reload]);

  const current = loaded?.projectPath === projectPath ? loaded : null;
  return {
    panel: current?.panel ?? null,
    failed: current?.failed ?? false,
    run: runs.get(projectPath) ?? null,
    outcome: outcomes.get(projectPath) ?? null,
    reload,
  };
}
