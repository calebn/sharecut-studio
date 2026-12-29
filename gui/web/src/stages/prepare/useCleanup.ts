import { useCallback } from "react";
import type { PipelineWorkingSet } from "../../hooks/usePipelineWorkingSet";
import { useDawStore } from "../../state/dawStore";
import { errorMessage } from "../../utils/apiError";
import { toastCopy } from "../../utils/toastCatalog";
import type { CleanupSettings } from "./PrepareView";
import { applyCleanup, cleanupFromConfig } from "./prepareSettings";

/**
 * Cleanup for this project: How tight sets the tighten intensity and Loudness
 * the master target in the project's saved pipeline settings, so the next run
 * (and Tighten and Export) use them. Until those settings load there is no
 * choice to show, so the controls wait rather than show the defaults; a pick
 * changes only its own setting, read fresh when it saves.
 */
export function useCleanup(workingSet: PipelineWorkingSet) {
  const { cfg, loadError, update } = workingSet;
  const cleanup = cfg ? cleanupFromConfig(cfg.config) : null;
  const disabledReason = cfg
    ? undefined
    : loadError
      ? "Open Advanced to try loading saved settings again"
      : "Loading saved settings";
  const onCleanup = useCallback(
    (change: Partial<CleanupSettings>) => {
      void update((current) => ({
        config: applyCleanup(current.config, {
          ...cleanupFromConfig(current.config),
          ...change,
        }),
      })).catch((error: unknown) =>
        useDawStore
          .getState()
          .announceStatus(
            toastCopy("prepare.saveCleanupFailed", errorMessage(error)),
            {
              tone: "error",
            },
          ),
      );
    },
    [update],
  );
  return { cleanup, cleanupDisabledReason: disabledReason, onCleanup };
}
