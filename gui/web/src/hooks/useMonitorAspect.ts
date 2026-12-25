import { useCallback, useState } from "react";
import { readLocal, writeLocal } from "../utils/storage";
import type { AspectRatio } from "../video/compositorLayout";
import { parseStoredAspectRatio } from "../video/monitorHelpers";

const ASPECT_STORAGE_KEY = "sharecut:videoMonitor:aspectRatio";

/** The shape someone looks at the show in, kept on this device. It changes no crop. */
export function useMonitorAspect(): readonly [
  AspectRatio,
  (next: AspectRatio) => void,
] {
  const [aspect, setAspect] = useState<AspectRatio>(() =>
    parseStoredAspectRatio(readLocal(ASPECT_STORAGE_KEY)),
  );
  const choose = useCallback((next: AspectRatio) => {
    setAspect(next);
    writeLocal(ASPECT_STORAGE_KEY, next);
  }, []);
  return [aspect, choose];
}
