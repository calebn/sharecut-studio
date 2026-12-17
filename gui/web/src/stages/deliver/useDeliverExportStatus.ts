import { useEffect, useRef, useState } from "react";
import { type DeliverExportStatus, readDeliverExportStatus } from "../../api";

export function useDeliverExportStatus(
  projectPath: string | null,
  refreshKey: string,
): DeliverExportStatus | null {
  const [status, setStatus] = useState<DeliverExportStatus | null>(null);
  const lastRefreshKey = useRef(refreshKey);
  useEffect(() => {
    lastRefreshKey.current = refreshKey;
    if (!projectPath) {
      setStatus(null);
      return;
    }
    const controller = new AbortController();
    readDeliverExportStatus(projectPath, controller.signal)
      .then((next) => {
        if (!controller.signal.aborted) setStatus(next);
      })
      .catch(() => {
        if (!controller.signal.aborted) setStatus(null);
      });
    return () => controller.abort();
  }, [projectPath, refreshKey]);
  return status;
}
