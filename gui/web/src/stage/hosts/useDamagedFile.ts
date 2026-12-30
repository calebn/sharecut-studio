import { useEffect, useState } from "react";
import {
  type DamagedFile,
  loadDamagedFile,
  restoreDamagedFile,
} from "../../api";
import { useDawStore } from "../../state/dawStore";
import { useDaw } from "../../state/useDaw";
import { ApiError, errorMessage } from "../../utils/apiError";
import { relativeTime } from "../../utils/relativeTime";
import { toastCopy } from "../../utils/toastCatalog";

type Offer = {
  sentence: string;
  restoring: boolean;
  /** Why the last press did not work. */
  failed: string;
  restore: () => void;
};

/** The offer to write a damaged project file again from its history; null when there is none. */
export function useDamagedFile(
  damaged: boolean,
  name: string,
  onRestored: () => void,
): Offer | null {
  const path = useDaw((s) => s.projectPath);
  const [found, setFound] = useState<(DamagedFile & { path: string }) | null>(
    null,
  );
  const [restoring, setRestoring] = useState(false);
  const [failed, setFailed] = useState("");

  useEffect(() => {
    if (!damaged || path === "") return;
    const read = new AbortController();
    void loadDamagedFile(path, read.signal).then(
      (file) => {
        if (!read.signal.aborted) setFound({ ...file, path });
      },
      () => undefined,
    );
    return () => read.abort();
  }, [damaged, path]);

  if (!damaged || found?.path !== path || found.restorable_at === null)
    return null;
  const restore = async () => {
    setRestoring(true);
    setFailed("");
    try {
      const { kept_as, needs_sync } = await restoreDamagedFile(path);
      useDawStore
        .getState()
        .announceStatus(
          toastCopy("history.projectFileRestored", kept_as, needs_sync),
        );
      onRestored();
    } catch (error: unknown) {
      if (error instanceof ApiError && error.code === "project_not_damaged") {
        onRestored();
        return;
      }
      setFailed(errorMessage(error, "Could not restore the episode."));
    } finally {
      setRestoring(false);
    }
  };
  return {
    sentence: `ShareCut can't read ${name ? `"${name}"` : "this episode"} because its file is damaged. Its history can bring it back. Last step: ${relativeTime(found.restorable_at, new Date())}.`,
    restoring,
    failed,
    restore: () => void restore(),
  };
}
