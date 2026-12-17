import { useEffect, useState } from "react";
import { type DeliverExportStatus, readDeliverExportStatus } from "../../api";

export function useDeliverExportStatus(
  projectPath: string | null,
  refreshKey: string,
): DeliverExportStatus | null {
  const [status, setStatus] = useState<DeliverExportStatus | null>(null);
  useEffect(() => {
    if (!projectPath || typeof refreshKey !== "string") {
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
