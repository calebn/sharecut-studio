import { isShareProjectKey } from "../shareMode";
import type {
  ExportDeliverablesStatusResponse,
  ExportMasterQcStatusResponse,
} from "../types/api.generated";
import { apiFetch, HOST_KEY } from "./http";

export type ExportCurrencyKind = ExportDeliverablesStatusResponse["currency"];

export type ExportMasterQcStatus = ExportMasterQcStatusResponse;

export type DeliverExportStatus = ExportDeliverablesStatusResponse;

export async function readDeliverExportStatus(
  projectPath: string,
  signal?: AbortSignal,
): Promise<DeliverExportStatus | null> {
  if (!projectPath || isShareProjectKey(projectPath)) return null;
  const res = await apiFetch(
    HOST_KEY,
    {
      host: `/api/export/deliverables/status?path=${encodeURIComponent(projectPath)}`,
    },
    { signal },
  );
  return (await res.json()) as DeliverExportStatus;
}
